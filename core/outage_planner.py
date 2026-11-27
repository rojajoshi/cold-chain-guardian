"""Checks upcoming route suburbs against planned outages and raises pre-cool warnings.

For every truck, each suburb in its eta_by_suburb is checked against the
planned outages from Network Availability (near_future + far_future). If the
truck's ETA in a suburb falls inside an outage window, that is a gap: the
truck will be out of contact there, and silence then is expected.

plan(trucks, sim_now) -> (warnings, gaps)
"""
import json
import logging
import math
from datetime import datetime
from pathlib import Path

from core.risk_model import worst_case_minutes_left
from telstra import network_availability as na

log = logging.getLogger(__name__)

DATA = Path(__file__).resolve().parent.parent / "data"

PRECOOL_C = 1.0  # safe time assumes ops pre-cool the load by this much first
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
    """
    if sim_now.tzinfo is None:
        raise ValueError("sim_now must be timezone-aware")
    routes = load_routes() if routes is None else routes

    outages: dict = {}
    for t in trucks:
        circles = routes.get(t.get("route_id"), {})
        for suburb in t.get("eta_by_suburb") or {}:
            if suburb not in outages and suburb in circles:
                c = circles[suburb]
                outages[suburb] = _planned(suburb, c["state"], c["postcode"])

    warnings, gaps = [], []
    for t in trucks:
        for g in find_gaps(t, outages):
            gaps.append(g)
            warnings.append(warning(t, g, sim_now))
    warnings.sort(key=lambda w: w["minutes_until_outage"])
    return warnings, gaps
