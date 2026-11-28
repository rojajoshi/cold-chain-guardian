"""Checks upcoming route suburbs against planned outages and raises pre-cool warnings.

For every truck, each suburb in its eta_by_suburb is checked against the
planned outages from Network Availability (near_future + far_future). If the
truck's ETA in a suburb falls inside an outage window, that is a gap: the
truck will be out of contact there, and silence then is expected.

plan(trucks, sim_now) -> (warnings, gaps)
apply_expected_gaps(trucks, sim_now) -> trucks with planned_outage_flagged set (for fusion)

Run: python -m core.outage_planner [--demo-align]
     reads data/fleet_state.json, writes data/expected_gaps.json, prints warnings.
"""
import json
import logging
import math
import os
import tempfile
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from core.files import replace_retrying
from core.risk_model import worst_case_minutes_left
from telstra import network_availability as na

log = logging.getLogger(__name__)

DATA = Path(__file__).resolve().parent.parent / "data"
GAPS_PATH = DATA / "expected_gaps.json"

PRECOOL_C = 1.0  # safe time assumes ops pre-cool the load by this much first
DEMO_LEAD_MIN = 5  # demo: the planned window opens this long before the first truck arrives
ACTION_PRECOOL = "Pre-cool now + confirm driver has backup contact"
ACTION_REROUTE = "Pre-cool and suggest a different route or delivery order"
ACTION_PLAN_AHEAD = "Plan ahead"


def load_routes(path: Path = DATA / "routes.json") -> dict:
    """route_id -> {suburb: circle}, so each ETA suburb has its state and postcode."""
    return {r["route_id"]: {c["suburb"]: c for c in r["circles"]}
            for r in json.loads(Path(path).read_text())}


def _planned(suburb: str, state: str, postcode: str) -> list[na.Outage]:
    """Planned outages for one suburb. A failed lookup means no known gaps (logged)."""
    try:
        return na.planned_outages(na.get_status(suburb, state, postcode))
    except Exception as e:  # noqa: BLE001 - planner must keep going for other suburbs
        log.warning("Planned outage lookup failed for %s %s %s: %s", suburb, state, postcode, e)
        return []


def _recorded_planned(suburb: str, postcode: str) -> list[na.Outage]:
    """Demo mode: planned outages from data/recorded/ only, never a live call."""
    path = na.recorded_path(suburb, postcode)
    if not path.exists():
        log.warning("DEMO: no recorded response for %s %s, assuming no planned outages", suburb, postcode)
        return []
    return na.planned_outages(json.loads(path.read_text()))


def align_to_sim_clock(outages: list[na.Outage], first_eta: datetime) -> list[na.Outage]:
    """Demo only: move the first near_future window so it opens DEMO_LEAD_MIN before
    first_eta (rounded down to the minute, to line up with the sim's ticks).
    Duration, technology and root cause stay as recorded. Other windows are untouched.
    """
    near = [o for o in outages if o.window == "near_future"]
    if not near:
        return outages
    first = min(near, key=lambda o: o.start)
    start = (first_eta - timedelta(minutes=DEMO_LEAD_MIN)).replace(second=0, microsecond=0)
    moved = replace(first, start=start, end=start + timedelta(seconds=first.duration_s))
    log.warning("DEMO: shifted planned outage window to sim clock (%s %s: %s -> %s)",
                first.suburb or "", first.postcode, f"{first.start:%d %b %H:%M}", f"{start:%d %b %H:%M}")
    return sorted([moved if o is first else o for o in outages], key=lambda o: o.start)


def _gap(truck: dict, outage: na.Outage, eta: datetime) -> dict:
    return {
        "truck_id": truck["truck_id"],
        "suburb": outage.suburb or "",
        "postcode": outage.postcode,
        "eta": eta.isoformat(timespec="seconds"),
        "start": outage.start.isoformat(timespec="seconds"),
        "end": outage.end.isoformat(timespec="seconds"),
        "duration_min": round(outage.duration_s / 60),
        "technology": outage.technology,
        "root_cause": outage.root_cause,
        "window": outage.window,
    }


def find_gaps(truck: dict, outages_by_suburb: dict) -> list[dict]:
    """Gaps for one truck: suburbs whose ETA falls inside a planned outage window.

    outages_by_suburb: suburb -> list[na.Outage].
    """
    gaps = []
    for suburb, eta_s in (truck.get("eta_by_suburb") or {}).items():
        eta = datetime.fromisoformat(eta_s)
        for o in outages_by_suburb.get(suburb, []):
            if o.start <= eta <= o.end:
                gap = _gap(truck, o, eta)
                gap["suburb"] = suburb  # the route's spelling, which fusion matches on
                gaps.append(gap)
    return gaps


def safe_minutes(truck: dict) -> float:
    """Worst-case minutes before the load passes t_max if the fridge fails,
    assuming it was pre-cooled by PRECOOL_C (never below t_min). inf if it can't spoil."""
    t_start = max(truck["last_temp_c"] - PRECOOL_C, truck["t_min_c"])
    return worst_case_minutes_left(t_start, truck["t_out_c"], truck["t_max_c"], truck["k"],
                                   truck.get("minutes_since_last_reading", 0))


def choose_action(window: str, outage_min: float, safe_min: float) -> str:
    """far_future -> plan ahead; near_future -> pre-cool, plus reroute if the load can't last."""
    if window == "far_future":
        return ACTION_PLAN_AHEAD
    return ACTION_PRECOOL if outage_min < safe_min else ACTION_REROUTE


def warning(truck: dict, gap: dict, sim_now: datetime) -> dict:
    """C6 warning for one gap (sample_incidents.json keys first, then the details behind them).

    The truck enters the outage at max(ETA, window start) and is out of contact
    from then until the window ends.
    """
    enters = max(datetime.fromisoformat(gap["eta"]), datetime.fromisoformat(gap["start"]))
    end = datetime.fromisoformat(gap["end"])
    out_min = (end - enters).total_seconds() / 60
    safe = safe_minutes(truck)
    return {
        "truck_id": gap["truck_id"],
        "suburb": gap["suburb"],
        "postcode": gap["postcode"],
        "minutes_until_outage": max(0, round((enters - sim_now).total_seconds() / 60)),
        "outage_minutes": round(out_min),
        "action": choose_action(gap["window"], out_min, safe),
        "safe_minutes": None if safe == math.inf else max(0, round(safe)),
        "window": gap["window"],
        "technology": gap["technology"],
        "root_cause": gap["root_cause"],
        "start": gap["start"],
        "end": gap["end"],
        "load": truck.get("load"),
    }


def plan(trucks: list[dict], sim_now: datetime, demo_align: bool = False,
         routes: dict | None = None) -> tuple[list[dict], list[dict]]:
    """(warnings, gaps) for the fleet at sim_now (timezone-aware).

    One Network Availability lookup per suburb per run.
    demo_align: sandbox windows sit on real dates and change on every call, so
    demo runs read data/recorded/ instead (fully offline) and move each suburb's
    first near_future window onto the sim clock, anchored to the earliest truck
    ETA there. Normal runs never shift anything.
    """
    if sim_now.tzinfo is None:
        raise ValueError("sim_now must be timezone-aware")
    routes = load_routes() if routes is None else routes

    outages: dict = {}
    first_eta: dict = {}
    for t in trucks:
        circles = routes.get(t.get("route_id"), {})
        for suburb, eta_s in (t.get("eta_by_suburb") or {}).items():
            if suburb not in circles:
                continue
            eta = datetime.fromisoformat(eta_s)
            first_eta[suburb] = min(eta, first_eta.get(suburb, eta))
            if suburb not in outages:
                c = circles[suburb]
                outages[suburb] = (_recorded_planned(suburb, c["postcode"]) if demo_align
                                   else _planned(suburb, c["state"], c["postcode"]))
    if demo_align:
        outages = {s: align_to_sim_clock(o, first_eta[s]) for s, o in outages.items()}

    warnings, gaps = [], []
    for t in trucks:
        for g in find_gaps(t, outages):
            gaps.append(g)
            warnings.append(warning(t, g, sim_now))
    warnings.sort(key=lambda w: w["minutes_until_outage"])
    return warnings, gaps


# ---------------------------------------------------------------- expected gaps file

def write_gaps(gaps: list[dict], sim_now: datetime, demo_aligned: bool = False,
               path: Path = GAPS_PATH) -> None:
    """Atomic write (temp file + os.replace) so fusion never reads half a file."""
    doc = {"generated_at": sim_now.isoformat(timespec="seconds"),
           "demo_aligned": demo_aligned, "gaps": gaps}
    fd, tmp = tempfile.mkstemp(dir=Path(path).parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(doc, f, indent=2)
        replace_retrying(tmp, path)  # retried while a reader has it open
    except BaseException:
        os.unlink(tmp)
        raise


def apply_expected_gaps(trucks: list[dict], sim_now: datetime, gaps_path: Path = GAPS_PATH) -> list[dict]:
    """Copies of trucks, with planned_outage_flagged=True on each truck that is in a
    gap's suburb while sim_now is inside that gap. Inputs are not changed.

    No gaps file (planner not run yet) -> trucks come back unflagged.
    """
    if sim_now.tzinfo is None:
        raise ValueError("sim_now must be timezone-aware")
    path = Path(gaps_path)
    gaps = json.loads(path.read_text())["gaps"] if path.exists() else []
    out = []
    for t in trucks:
        t = dict(t)
        for g in gaps:
            if (g["truck_id"] == t.get("truck_id")
                    and g["suburb"].lower() == str(t.get("suburb", "")).lower()
                    and g["postcode"] == t.get("postcode")
                    and datetime.fromisoformat(g["start"]) <= sim_now <= datetime.fromisoformat(g["end"])):
                t["planned_outage_flagged"] = True
                break
        out.append(t)
    return out


# ---------------------------------------------------------------- CLI

def sim_time(trucks: list[dict]) -> datetime | None:
    """Simulation clock from the trucks' "timestamp" (all trucks share one tick)."""
    for t in trucks:
        if t.get("timestamp"):
            when = datetime.fromisoformat(t["timestamp"])
            if when.tzinfo is not None:
                return when
    return None


def format_warning(w: dict) -> str:
    safe = "no limit" if w["safe_minutes"] is None else f"{w['safe_minutes']} min"
    return (f"{w['truck_id']} ({w['load']}) enters a planned outage in {w['suburb']} in "
            f"{w['minutes_until_outage']} min, out of contact ~{w['outage_minutes']} min "
            f"({w['root_cause']}, {w['technology']}, {w['window']}). "
            f"Worst-case safe time after pre-cool: {safe}.\n    Action: {w['action']}")


def main(argv: list[str] | None = None):
    import argparse  # noqa: PLC0415

    p = argparse.ArgumentParser(description="Planned outage pre-cool planner: writes data/expected_gaps.json")
    p.add_argument("--demo-align", action="store_true",
                   help="demo only: use data/recorded/ and move the planned window onto the sim clock")
    p.add_argument("--fleet", default=str(DATA / "fleet_state.json"))
    p.add_argument("--out", default=str(GAPS_PATH))
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    fleet = Path(a.fleet)
    if not fleet.exists():
        raise SystemExit(f"No {fleet} yet: run the simulator first (python -m simulator.fleet_sim).")
    trucks = json.loads(fleet.read_text())
    sim_now = sim_time(trucks)
    if sim_now is None:
        raise SystemExit(f"{fleet} has no timezone-aware timestamp")

    warnings, gaps = plan(trucks, sim_now, demo_align=a.demo_align)
    write_gaps(gaps, sim_now, demo_aligned=a.demo_align, path=Path(a.out))
    print(f"Planning at simulation time {sim_now:%Y-%m-%d %H:%M %Z}"
          + ("  [DEMO: windows aligned to sim clock]" if a.demo_align else ""))
    for w in warnings:
        print("  " + format_warning(w))
    if not warnings:
        print("  No trucks are heading into a planned outage.")
    flagged = [t["truck_id"] for t in apply_expected_gaps(trucks, sim_now, a.out)
               if t.get("planned_outage_flagged")]
    print(f"Wrote {len(gaps)} gaps to {a.out}. Inside a gap right now: {', '.join(flagged) or 'none'}")


if __name__ == "__main__":
    main()
