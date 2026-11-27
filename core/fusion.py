"""Signal fusion: tracker + driver phone + network -> most likely cause.

Input:  C1 truck state (truck fields + position + suburb + temps + tracker_status).
Output: C2 = the same dict plus "cause" and "signals", which core.ranker reads.

Causes (see the Decision Logic table in README.md):
  tracker_fault, patchy_coverage, off_route, suspicious, no_coverage, expected_gap
Online trucks get cause None and are skipped by the ranker.

Run: python -m core.fusion          reads data/fleet_state.json (from the simulator)
     python -m core.fusion --demo   uses the fake fleet in scripts/fake_fused.py instead
Both call the Telstra sandbox and write data/fused_state.json.
"""
import argparse
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from core.outage_planner import apply_expected_gaps
from telstra import location_verification as lv
from telstra import network_availability as na
from telstra.client import TelstraError

DATA = Path(__file__).resolve().parent.parent / "data"
TZ = ZoneInfo("Australia/Melbourne")

# Causes (must match core.risk_model.RISK_TABLE)
TRACKER_FAULT = "tracker_fault"
PATCHY_COVERAGE = "patchy_coverage"
OFF_ROUTE = "off_route"
SUSPICIOUS = "suspicious"
NO_COVERAGE = "no_coverage"
EXPECTED_GAP = "expected_gap"

# Signal values
DARK, ONLINE = "dark", "online"
PHONE_ON_ROUTE, PHONE_OFF_ROUTE, PHONE_UNREACHABLE = "on_route", "off_route", "unreachable"
HEALTHY, CURRENT_OUTAGE, PLANNED_OUTAGE = na.HEALTHY, na.CURRENT_OUTAGE, na.PLANNED_OUTAGE

PARTIALS_BEFORE_OFF_ROUTE = 2


# ---------------------------------------------------------------- pure rules

def phone_signal(lv_result: str, partial_streak: int = 0) -> tuple[str, int]:
    """Map a Location Verification result to a phone signal.

    PARTIAL counts as on route, but two PARTIALs in a row count as off route.
    Returns (signal, new_partial_streak).
    """
    if lv_result == lv.ON_ROUTE:
        return PHONE_ON_ROUTE, 0
    if lv_result == lv.OFF_ROUTE:
        return PHONE_OFF_ROUTE, 0
    if lv_result == lv.UNREACHABLE:
        return PHONE_UNREACHABLE, 0
    if lv_result == lv.EDGE:
        streak = partial_streak + 1
        return (PHONE_OFF_ROUTE if streak >= PARTIALS_BEFORE_OFF_ROUTE else PHONE_ON_ROUTE), streak
    raise ValueError(f"Unknown Location Verification result: {lv_result!r}")


def diagnose(tracker: str, phone: str, network: str) -> str | None:
    """Most likely cause for a truck. None if the tracker is still online."""
    if tracker != DARK:
        return None
    if phone == PHONE_OFF_ROUTE:
        return OFF_ROUTE                      # row 3: any network
    if network == PLANNED_OUTAGE:
        return EXPECTED_GAP                   # row 6: already flagged, pre-cooled
    if phone == PHONE_ON_ROUTE:
        return TRACKER_FAULT if network == HEALTHY else PATCHY_COVERAGE   # rows 1, 2
    if phone == PHONE_UNREACHABLE:
        return SUSPICIOUS if network == HEALTHY else NO_COVERAGE          # rows 4, 5
    raise ValueError(f"Unknown phone signal: {phone!r}")


# ---------------------------------------------------------------- API calls

def _network_signal(truck: dict, cache: dict, warnings: list, now: datetime) -> str:
    """Network state at the truck's suburb. Planner-flagged gaps count as planned outages.

    network_state() never raises: on any failure it returns "unknown" (after
    trying a recorded response). We then assume HEALTHY, which pushes the truck
    towards a higher-priority cause, so a failure never hides a real problem.
    We pass `now` so only a planned window that is open right now counts.
    """
    if truck.get("planned_outage_flagged"):
        return PLANNED_OUTAGE
    key = (truck["suburb"], truck["state"], truck["postcode"])
    if key not in cache:
        cache[key] = na.network_state(*key, sim_now=now)
    if cache[key] == na.UNKNOWN:
        warnings.append("network check failed, assumed healthy")
        return HEALTHY
    return cache[key]


def _phone_check(truck: dict, circle: dict, warnings: list) -> str:
    """Location Verification result for the driver phone. Failures count as UNREACHABLE."""
    try:
        return lv.verify_circle(truck["driver_phone"], circle)
    except TelstraError as err:
        if err.status == 401:
            raise
        warnings.append(f"phone check failed ({err.status}), assumed unreachable")
        return lv.UNREACHABLE


def fuse_truck(truck: dict, routes: dict, partial_streaks: dict | None = None,
               network_cache: dict | None = None, now: datetime | None = None) -> dict:
    """Turn one C1 truck into a C2 object (adds cause + signals).

    routes: route_id -> list of circles (from data/routes.json).
    partial_streaks: truck_id -> PARTIAL count, kept between cycles by the caller.
    now: simulation time (timezone-aware); defaults to the real time.
    Expired token: on the sandbox both checks fall back to recorded / known
    answers (with a logged warning). Anywhere else a 401 on the phone check is
    raised so the run stops instead of guessing.
    """
    partial_streaks = {} if partial_streaks is None else partial_streaks
    network_cache = {} if network_cache is None else network_cache
    now = now or datetime.now(TZ)
    tracker = truck.get("tracker_status", ONLINE)
    fused = dict(truck)

    if tracker != DARK:
        partial_streaks.pop(truck["truck_id"], None)
        fused.update(cause=None, signals={"tracker": tracker})
        return fused

    warnings: list[str] = []
    network = _network_signal(truck, network_cache, warnings, now)
    circle = routes[truck["route_id"]][truck.get("circle_index", 0)]
    result = _phone_check(truck, circle, warnings)
    phone, partial_streaks[truck["truck_id"]] = phone_signal(
        result, partial_streaks.get(truck["truck_id"], 0))

    fused.update(cause=diagnose(tracker, phone, network),
                 signals={"tracker": tracker, "driver_phone": phone, "network": network})
    if warnings:
        fused["fusion_warnings"] = warnings
    return fused


def fuse_fleet(trucks: list[dict], routes: dict, partial_streaks: dict | None = None,
               now: datetime | None = None) -> list[dict]:
    """Fuse every truck. One network lookup per suburb per run."""
    cache: dict = {}
    now = now or datetime.now(TZ)
    return [fuse_truck(t, routes, partial_streaks, cache, now) for t in trucks]


def load_routes(path: Path = DATA / "routes.json") -> dict:
    return {r["route_id"]: r["circles"] for r in json.loads(path.read_text())}


def write_fused(fused: list[dict], path: Path = DATA / "fused_state.json") -> None:
    """Atomic write (temp file + os.replace) so the ranker never reads half a file."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(fused, f, indent=2)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def _demo_trucks() -> list[dict]:
    """C1 trucks for --demo runs, built from the fake fleet in scripts/fake_fused.py.

    Strips its made-up cause/signals so fusion has to work them out from the
    real sandbox. Only imported with --demo, so normal runs never depend on
    the fake-data helper.
    """
    from scripts.fake_fused import build_fused  # noqa: PLC0415 (demo only)

    trucks = []
    for t in build_fused():
        trucks.append({k: v for k, v in t.items() if k not in ("cause", "signals")})
    return trucks


def load_trucks(demo: bool = False) -> list[dict]:
    """Simulator state, or the fake fleet with --demo. Never falls back silently."""
    if demo:
        print("DEMO MODE: using the fake fleet from scripts/fake_fused.py, not the simulator",
              file=sys.stderr)
        return _demo_trucks()
    fleet_file = DATA / "fleet_state.json"
    if not fleet_file.exists():
        raise SystemExit(f"No {fleet_file} yet: run the simulator first "
                         "(python -m simulator.fleet_sim), or use --demo for the fake fleet.")
    return json.loads(fleet_file.read_text())


def sim_time(trucks: list[dict]) -> datetime | None:
    """Simulation clock from the trucks' "timestamp" (all trucks share one tick).

    None if there is no usable timestamp, so fuse_fleet falls back to real time.
    """
    for t in trucks:
        stamp = t.get("timestamp")
        if stamp:
            when = datetime.fromisoformat(stamp)
            if when.tzinfo is not None:
                return when
    return None


def main(argv: list[str] | None = None):
    p = argparse.ArgumentParser(description="Fuse tracker + driver phone + network into causes")
    p.add_argument("--demo", action="store_true",
                   help="use the fake fleet from scripts/fake_fused.py instead of data/fleet_state.json")
    args = p.parse_args(argv)

    trucks = load_trucks(args.demo)
    now = sim_time(trucks)
    print(f"Fusing at {'simulation' if now else 'real'} time "
          f"{(now or datetime.now(TZ)):%Y-%m-%d %H:%M %Z}")
    if not args.demo:
        # Flag trucks that are inside a planned outage the planner warned about
        # (data/expected_gaps.json), so fusion reads their silence as expected_gap.
        trucks = apply_expected_gaps(trucks, now or datetime.now(TZ))
    fused = fuse_fleet(trucks, load_routes(), now=now)
    write_fused(fused)
    for t in fused:
        s = t["signals"]
        note = f"  ! {'; '.join(t['fusion_warnings'])}" if t.get("fusion_warnings") else ""
        print(f"{t['truck_id']}: {str(t['cause']):<16} phone={s.get('driver_phone', '-'):<11} "
              f"network={s.get('network', '-')}{note}")
    print(f"Wrote {len(fused)} trucks to {DATA / 'fused_state.json'}")


if __name__ == "__main__":
    main()
