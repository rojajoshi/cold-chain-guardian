"""Fleet simulator: writes C1 truck state to data/fleet_state.json every tick.

Trucks move along their route's circle chain (data/routes.json) on a simulated
clock. data/scenario.json drives the demo with timed events per truck.
No Telstra calls here: fusion looks up the network for each truck's suburb.

What the tracker reports (C1):
  tracker_status "online" -> position, suburb, last_temp_c and ETAs update every tick,
                             minutes_since_last_reading = 0
  tracker_status "dark"   -> those fields stay at the last reading (the real truck
                             keeps moving and warming inside the sim, hidden) and
                             minutes_since_last_reading counts up

Driver phone: the sim scripts Location Verification by swapping the number
(the sandbox result depends only on the number):
  on_route    -> the truck's normal number    (TRUE)
  off_route   -> +61400002001                 (FALSE)
  partial     -> +61400002002                 (PARTIAL)
  unreachable -> +61400004224                 (422 UNABLE_TO_LOCATE)

Temperature: fridge OK -> setpoint +/- 0.3 C noise, from the truck's own random
stream (seeded by seed + truck id), so adding or removing trucks never changes
another truck's readings. Setpoint = min(4.0 C, middle of
t_min..t_max), so a 0-4 C seafood load sits at 2 C, not on its limit. A precool
drops it 1 C (vaccines 4 -> 3 C), never below t_min + 0.5 C.
Fridge failed -> Newton warming each tick, T = T_out - (T_out - T) * exp(-k * dt),
the same model as core/risk_model.worst_case_minutes_left.

Scenario events: tracker_dark, tracker_online, phone (with "state"),
fridge_fail, fridge_ok, precool, note.

Run: python -m simulator.fleet_sim --ticks 30 --speed 0
  --speed = real seconds per tick (0 = as fast as possible)
"""
import argparse
import json
import math
import os
import random
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from core.files import replace_retrying

DATA = Path(__file__).resolve().parent.parent / "data"
TZ = ZoneInfo("Australia/Melbourne")

PHONE_STATES = ("on_route", "off_route", "partial", "unreachable")
TEST_NUMBERS = {"off_route": "+61400002001", "partial": "+61400002002", "unreachable": "+61400004224"}
DEFAULT_ON_ROUTE_NUMBER = "+61412345678"
EVENTS = {"tracker_dark", "tracker_online", "phone", "fridge_fail", "fridge_ok", "precool", "note"}

DEFAULT_SPEED_KMH = 80.0
DEFAULT_T_OUT_C = 24.0
DEFAULT_K = 0.002
SETPOINT_C = 4.0     # default fridge setpoint, lowered for loads with a tighter range
PRECOOL_DROP_C = 1.0
MIN_MARGIN_C = 0.5   # precool never goes closer than this to t_min


def default_setpoint(t_min_c: float, t_max_c: float) -> float:
    return min(SETPOINT_C, (t_min_c + t_max_c) / 2)
NOISE_C = 0.3


class SimClock:
    """Simulated time. Each tick advances step_minutes; seconds_per_tick is the
    real-time pause between ticks for the demo (0 = no pause)."""

    def __init__(self, start: datetime, step_minutes: int = 1, seconds_per_tick: float = 0.0):
        if start.tzinfo is None:
            raise ValueError("start must be timezone-aware")
        if step_minutes < 1:
            raise ValueError("step_minutes must be >= 1")
        self.start = start
        self.now = start
        self.step_minutes = step_minutes
        self.seconds_per_tick = seconds_per_tick
        self.ticks = 0

    @property
    def minute(self) -> int:
        """Simulated minutes since start."""
        return int((self.now - self.start).total_seconds() // 60)

    def tick(self) -> datetime:
        self.now += timedelta(minutes=self.step_minutes)
        self.ticks += 1
        return self.now


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(a))


class Route:
    """A chain of circles; position is measured in km along the chain."""

    def __init__(self, route: dict):
        self.route_id = route["route_id"]
        self.circles = route["circles"]
        self.cum_km = [0.0]
        for a, b in zip(self.circles, self.circles[1:]):
            self.cum_km.append(self.cum_km[-1] + haversine_km(a["lat"], a["lng"], b["lat"], b["lng"]))
        self.total_km = self.cum_km[-1]

    def position(self, km: float) -> tuple[float, float, int]:
        """(lat, lng, index of the nearest circle along the route) at km along the route."""
        km = min(max(km, 0.0), self.total_km)
        for i in range(len(self.circles) - 1):
            seg = self.cum_km[i + 1] - self.cum_km[i]
            if km <= self.cum_km[i + 1] and seg > 0:
                frac = (km - self.cum_km[i]) / seg
                a, b = self.circles[i], self.circles[i + 1]
                lat = a["lat"] + (b["lat"] - a["lat"]) * frac
                lng = a["lng"] + (b["lng"] - a["lng"]) * frac
                return lat, lng, i if frac < 0.5 else i + 1
        last = self.circles[-1]
        return last["lat"], last["lng"], len(self.circles) - 1

    def etas(self, km: float, now: datetime, speed_kmh: float) -> dict:
        """ETA (ISO string) for every circle not reached yet."""
        if speed_kmh <= 0:
            return {}
        return {c["suburb"]: (now + timedelta(hours=(ck - km) / speed_kmh)).isoformat(timespec="seconds")
                for c, ck in zip(self.circles, self.cum_km) if ck > km}


@dataclass
class Truck:
    info: dict                # the truck's entry from trucks.json
    route: Route
    km: float = 0.0
    speed_kmh: float = DEFAULT_SPEED_KMH
    t_out_c: float = DEFAULT_T_OUT_C
    k: float = DEFAULT_K
    setpoint_c: float = SETPOINT_C
    true_temp_c: float = SETPOINT_C
    fridge_ok: bool = True
    tracker_dark: bool = False
    phone_state: str = "on_route"
    report: dict = field(default_factory=dict)  # what the tracker last sent
    report_time: datetime | None = None

    @property
    def truck_id(self) -> str:
        return self.info["truck_id"]

    @property
    def on_route_number(self) -> str:
        """trucks.json bakes some demo results into the number, so use a normal one."""
        n = self.info["driver_phone"]
        return DEFAULT_ON_ROUTE_NUMBER if n in TEST_NUMBERS.values() else n

    @property
    def driver_phone(self) -> str:
        return self.on_route_number if self.phone_state == "on_route" else TEST_NUMBERS[self.phone_state]

    def move(self, minutes: float):
        self.km = min(self.km + self.speed_kmh * minutes / 60, self.route.total_km)

    def update_temp(self, minutes: float, rng: random.Random):
        if self.fridge_ok:
            self.true_temp_c = self.setpoint_c + rng.uniform(-NOISE_C, NOISE_C)
        else:
            self.true_temp_c = self.t_out_c - (self.t_out_c - self.true_temp_c) * math.exp(-self.k * minutes)

    def take_reading(self, now: datetime):
        lat, lng, idx = self.route.position(self.km)
        circle = self.route.circles[idx]
        speed = self.speed_kmh if self.km < self.route.total_km else 0
        self.report = {
            "circle_index": idx, "lat": round(lat, 5), "lng": round(lng, 5),
            "suburb": circle["suburb"], "state": circle["state"], "postcode": circle["postcode"],
            "last_temp_c": round(self.true_temp_c, 1),
            "eta_by_suburb": self.route.etas(self.km, now, speed),
        }
        self.report_time = now

    def apply(self, event: dict):
        kind = event["event"]
        if kind == "tracker_dark":
            self.tracker_dark = True
        elif kind == "tracker_online":
            self.tracker_dark = False
        elif kind == "phone":
            self.phone_state = event["state"]
        elif kind == "fridge_fail":
            self.fridge_ok = False
        elif kind == "fridge_ok":
            self.fridge_ok = True
        elif kind == "precool":
            self.setpoint_c = max(self.setpoint_c - PRECOOL_DROP_C, self.info["t_min_c"] + MIN_MARGIN_C)

    def c1(self, now: datetime) -> dict:
        i = self.info
        return {
            "timestamp": now.isoformat(timespec="seconds"),
            "truck_id": i["truck_id"], "route_id": i["route_id"],
            "circle_index": self.report["circle_index"],
            "lat": self.report["lat"], "lng": self.report["lng"],
            "suburb": self.report["suburb"], "state": self.report["state"],
            "postcode": self.report["postcode"],
            "tracker_msisdn": i["tracker_msisdn"],
            "tracker_status": "dark" if self.tracker_dark else "online",
            "driver_phone": self.driver_phone,
            "last_temp_c": self.report["last_temp_c"],
            "minutes_since_last_reading": int((now - self.report_time).total_seconds() // 60),
            "load": i["load"], "load_value_aud": i["load_value_aud"],
            "t_min_c": i["t_min_c"], "t_max_c": i["t_max_c"],
            "t_out_c": self.t_out_c, "k": self.k,
            "eta_by_suburb": self.report["eta_by_suburb"],
        }


def validate_events(events: list[dict], truck_ids: set[str]):
    for e in events:
        if e.get("event") not in EVENTS:
            raise ValueError(f"unknown event {e.get('event')!r}: {e}")
        if e.get("truck_id") not in truck_ids:
            raise ValueError(f"unknown truck {e.get('truck_id')!r}: {e}")
        if not isinstance(e.get("minute"), int) or e["minute"] < 0:
            raise ValueError(f"minute must be a whole number >= 0: {e}")
        if e["event"] == "phone" and e.get("state") not in PHONE_STATES:
            raise ValueError(f"phone state must be one of {PHONE_STATES}: {e}")


class Fleet:
    def __init__(self, trucks: list[dict], routes: list[dict], scenario: dict,
                 clock: SimClock, seed: int = 0):
        self.clock = clock
        routes_by_id = {r["route_id"]: Route(r) for r in routes}
        settings = scenario.get("trucks", {})
        self.trucks = []
        for info in trucks:
            s = settings.get(info["truck_id"], {})
            truck = Truck(info=info, route=routes_by_id[info["route_id"]],
                          km=float(s.get("start_km", 0.0)),
                          speed_kmh=float(s.get("speed_kmh", DEFAULT_SPEED_KMH)),
                          t_out_c=float(s.get("t_out_c", DEFAULT_T_OUT_C)),
                          k=float(s.get("k", DEFAULT_K)))
            if truck.k <= 0:
                raise ValueError(f"{truck.truck_id}: k must be > 0")
            truck.setpoint_c = float(s.get("setpoint_c", default_setpoint(info["t_min_c"], info["t_max_c"])))
            if not info["t_min_c"] < truck.setpoint_c < info["t_max_c"]:
                raise ValueError(f"{truck.truck_id}: setpoint must be between t_min_c and t_max_c")
            truck.true_temp_c = truck.setpoint_c
            self.trucks.append(truck)
        # one noise stream per truck: its readings don't depend on the rest of the fleet
        self.rngs = {t.truck_id: random.Random(f"{seed}:{t.truck_id}") for t in self.trucks}
        self.events = sorted(scenario.get("events", []), key=lambda e: e["minute"])
        validate_events(self.events, {t.truck_id for t in self.trucks})
        self._by_id = {t.truck_id: t for t in self.trucks}
        self.fired: list[dict] = []
        # minute 0: fire any start events, then everyone's first reading
        self._fire(-1, 0)
        for t in self.trucks:
            if not t.tracker_dark:
                t.take_reading(clock.now)
            elif t.report_time is None:  # dark from the start: report where it is, once
                t.take_reading(clock.now)

    def _fire(self, after_minute: int, up_to_minute: int):
        for e in self.events:
            if after_minute < e["minute"] <= up_to_minute:
                self._by_id[e["truck_id"]].apply(e)
                self.fired.append(e)

    def tick(self) -> list[dict]:
        before = self.clock.minute
        self.clock.tick()
        dt = self.clock.step_minutes
        for t in self.trucks:
            t.move(dt)
        self._fire(before, self.clock.minute)
        for t in self.trucks:
            t.update_temp(dt, self.rngs[t.truck_id])
            if not t.tracker_dark:
                t.take_reading(self.clock.now)
        return self.state()

    def state(self) -> list[dict]:
        return [t.c1(self.clock.now) for t in self.trucks]


def write_fleet_state(state: list[dict], path: Path | str = DATA / "fleet_state.json"):
    """Write C1 for every truck. Temp file then os.replace, so readers never see a half-written file."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(state, f, indent=2)
        replace_retrying(tmp, path)  # retried while a reader (the dashboard) has it open
    except BaseException:
        os.unlink(tmp)
        raise


def summary(clock: SimClock, state: list[dict]) -> str:
    parts = []
    for s in state:
        status = "DARK" if s["tracker_status"] == "dark" else "ok"
        parts.append(f"{s['truck_id']} {status} {s['suburb'][:12]} {s['last_temp_c']:.1f}C")
    return f"min {clock.minute:>3} {clock.now:%H:%M} | " + " | ".join(parts)


def load_fleet(scenario_path: Path, start: datetime | None = None, step: int = 1,
               seconds_per_tick: float = 0.0, seed: int = 0) -> Fleet:
    trucks = json.loads((DATA / "trucks.json").read_text())
    routes = json.loads((DATA / "routes.json").read_text())
    scenario = json.loads(Path(scenario_path).read_text())
    start = start or datetime.fromisoformat(scenario["start_time"])
    return Fleet(trucks, routes, scenario, SimClock(start.astimezone(TZ), step, seconds_per_tick), seed)


def main(argv: list[str] | None = None):
    p = argparse.ArgumentParser(description="Simulated fleet: writes C1 to data/fleet_state.json every tick")
    p.add_argument("--ticks", type=int, default=30)
    p.add_argument("--speed", type=float, default=0.5, help="real seconds per tick (0 = as fast as possible)")
    p.add_argument("--step", type=int, default=1, help="simulated minutes per tick")
    p.add_argument("--start", help="start time, ISO with offset (default: scenario start_time)")
    p.add_argument("--scenario", default=str(DATA / "scenario.json"))
    p.add_argument("--out", default=str(DATA / "fleet_state.json"))
    p.add_argument("--seed", type=int, default=0)
    a = p.parse_args(argv)

    start = datetime.fromisoformat(a.start) if a.start else None
    fleet = load_fleet(Path(a.scenario), start, a.step, a.speed, a.seed)
    write_fleet_state(fleet.state(), a.out)
    print(summary(fleet.clock, fleet.state()))
    for _ in range(a.ticks):
        if fleet.clock.seconds_per_tick:
            time.sleep(fleet.clock.seconds_per_tick)
        n_fired = len(fleet.fired)
        state = fleet.tick()
        write_fleet_state(state, a.out)
        print(summary(fleet.clock, state))
        for e in fleet.fired[n_fired:]:
            detail = f" {e['state']}" if e["event"] == "phone" else ""
            print(f"    event: {e['truck_id']} {e['event']}{detail}" + (f"  ({e['note']})" if e.get("note") else ""))


if __name__ == "__main__":
    main()
