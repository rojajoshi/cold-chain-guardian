"""Telstra APIs and the incident list exposed as agent tools.

Plain Python functions the LLM can call. Each returns a small JSON-able dict
and never raises: on failure it returns {"error": "..."}. Driver phone numbers
never leave this module in full (only the last 4 digits), so they are not
sent to the LLM.

Truck data comes from the engine's files, newest stage first:
data/incidents.json (risk fields) -> data/fused_state.json -> data/fleet_state.json.
"""
import functools
import json
import math
from pathlib import Path

from telstra import location_retrieval as lr
from telstra import location_verification as lv
from telstra import network_availability as na

DATA = Path(__file__).resolve().parent.parent / "data"

ROAD_FACTOR = 1.3     # road distance is roughly 1.3x the straight line
AVG_SPEED_KMH = 60    # rough average speed to a depot
EARTH_RADIUS_KM = 6371.0

INCIDENT_FIELDS = ("rank", "truck_id", "tier", "cause", "score", "worst_case_minutes_left",
                   "default_action", "suburb", "load", "load_value_aud",
                   "minutes_since_last_reading", "last_temp_c", "signals", "rank_reason")
TRUCK_FIELDS = INCIDENT_FIELDS + (
    "route_id", "state", "postcode", "lat", "lng", "tracker_status", "t_min_c", "t_max_c",
    "t_out_c", "p_fail", "p_loss", "spoilage_risk_aud", "security_risk_aud", "eta_by_suburb",
    "planned_outage_flagged")


def tool(fn):
    """Turn any exception into {"error": ...} so a tool never breaks the agent."""
    @functools.wraps(fn)
    def safe(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as e:  # noqa: BLE001 - tools must never raise
            return {"error": f"{type(e).__name__}: {e}"}
    return safe


def _read(name: str):
    path = DATA / name
    return json.loads(path.read_text()) if path.exists() else None


def _trucks_by_id(name: str) -> dict:
    data = _read(name)
    if isinstance(data, dict):  # incidents.json
        data = data.get("incidents", [])
    return {t["truck_id"]: t for t in data or []}


def _find_truck(truck_id: str) -> dict:
    """Newest view of one truck: incidents.json (with its rank_reason), then
    fused_state.json, then fleet_state.json."""
    incidents = list(_trucks_by_id("incidents.json").values())
    for i in incidents:
        if i["truck_id"] == truck_id:
            return dict(i, rank_reason=rank_reason(i, incidents))
    for name in ("fused_state.json", "fleet_state.json"):
        t = _trucks_by_id(name).get(truck_id)
        if t:
            return t
    raise KeyError(f"no truck {truck_id!r} in incidents, fused or fleet state")


def _pick(d: dict, fields) -> dict:
    return {f: d[f] for f in fields if f in d}


TIER_NAMES = {0: "already unsafe", 1: "suspicious", 2: "other"}


def _ordinal(n: int) -> str:
    return {1: "", 2: "2nd ", 3: "3rd "}.get(n, f"{n}th ")


def rank_reason(incident: dict, incidents: list[dict]) -> str | None:
    """Why this incident has its rank, from the ranker's rule (tier first, then score), e.g.
    "T09 is #1: tier 1 (suspicious) ranks above all tier 2 trucks" or
    "T07 is #2: highest score among tier 2"."""
    t, rank = incident.get("tier"), incident.get("rank")
    if t is None or rank is None:
        return None
    same = sorted((i for i in incidents if i.get("tier") == t), key=lambda i: i.get("rank", 0))
    worse = sorted({i.get("tier") for i in incidents if i.get("tier") is not None and i["tier"] > t})
    head = f"{incident['truck_id']} is #{rank}: "
    if len(same) > 1:
        pos = [i["truck_id"] for i in same].index(incident["truck_id"]) + 1
        return head + f"{_ordinal(pos)}highest score among tier {t}"
    reason = f"tier {t} ({TIER_NAMES.get(t, 'other')})"
    if worse:
        reason += " ranks above all tier " + " and ".join(str(w) for w in worse) + " trucks"
    return head + reason


def _incidents_with_reasons(incidents: list[dict]) -> list[dict]:
    return [dict(i, rank_reason=rank_reason(i, incidents)) for i in incidents]


def _phone_tail(phone: str | None) -> str | None:
    return f"...{phone[-4:]}" if phone else None


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def _outage_summary(o: na.Outage) -> dict:
    return {"window": o.window, "start": o.start.isoformat(timespec="minutes"),
            "end": o.end.isoformat(timespec="minutes"), "duration_min": round(o.duration_s / 60),
            "technology": o.technology, "root_cause": o.root_cause}


# ---------------------------------------------------------------- tools

@tool
def get_incidents() -> dict:
    """Ranked incident list (highest priority first) from data/incidents.json."""
    data = _read("incidents.json")
    if data is None:
        return {"error": "no data/incidents.json yet (run the ranker)"}
    incidents = _incidents_with_reasons(data.get("incidents", []))
    return {"generated_at": data.get("generated_at"),
            "incidents": [_pick(i, INCIDENT_FIELDS) for i in incidents]}


@tool
def get_truck(truck_id: str) -> dict:
    """Fused signals and risk fields for one truck (cause, signals, temps, time left, load)."""
    return _pick(_find_truck(truck_id), TRUCK_FIELDS)


@tool
def check_network(suburb: str, state: str, postcode: str) -> dict:
    """Telstra Network Availability for a suburb: network state plus current and planned outages.

    planner_gaps are the planner's expected gaps for that suburb (in a demo
    these are the windows aligned to the simulation clock).
    """
    status = na.get_status(suburb, state, postcode)
    gaps = (_read("expected_gaps.json") or {}).get("gaps", [])
    return {
        "suburb": suburb, "postcode": postcode,
        "network": na.network_state(suburb, state, postcode),
        "current_outages": [_outage_summary(o) for o in na.current_outages(status)],
        "planned_outages": [_outage_summary(o) for o in na.planned_outages(status)],
        "planner_gaps": [_pick(g, ("truck_id", "start", "end", "duration_min", "technology", "root_cause"))
                         for g in gaps if g.get("suburb", "").lower() == suburb.lower()],
    }


@tool
def verify_driver(truck_id: str) -> dict:
    """Telstra Location Verification: is the driver's phone inside the truck's current route circle?

    result: TRUE (on route), FALSE (off route), PARTIAL (edge) or UNREACHABLE.
    """
    t = _find_truck(truck_id)
    routes = {r["route_id"]: r["circles"] for r in _read("routes.json")}
    circle = routes[t["route_id"]][t.get("circle_index", 0)]
    return {"truck_id": truck_id, "phone": _phone_tail(t.get("driver_phone")),
            "circle_suburb": circle.get("suburb"), "radius_m": circle.get("radius_m", 2000),
            "result": lv.verify_circle(t["driver_phone"], circle)}


@tool
def locate_phone(truck_id: str) -> dict:
    """Telstra Location Retrieval: approximate area (circle) of the driver's phone."""
    t = _find_truck(truck_id)
    return {"truck_id": truck_id, "phone": _phone_tail(t.get("driver_phone")),
            **lr.retrieve_location(t["driver_phone"])}


@tool
def get_precool_warnings() -> dict:
    """Planned outage pre-cool warnings from the planner (in data/incidents.json)."""
    data = _read("incidents.json")
    if data is None:
        return {"error": "no data/incidents.json yet (run the ranker)"}
    return {"warnings": data.get("planned_outage_warnings", [])}


@tool
def nearest_depot(truck_id: str) -> dict:
    """Closest depot to the truck's last known position (straight line), with a rough drive time."""
    t = _find_truck(truck_id)
    depots = _read("depots.json") or []
    if not depots:
        return {"error": "no depots in data/depots.json"}
    best = min(depots, key=lambda d: haversine_km(t["lat"], t["lng"], d["lat"], d["lng"]))
    km = haversine_km(t["lat"], t["lng"], best["lat"], best["lng"])
    return {"truck_id": truck_id, "depot_id": best["depot_id"], "name": best["name"],
            "distance_km": round(km, 1),
            "drive_minutes": round(km * ROAD_FACTOR / AVG_SPEED_KMH * 60),
            "basis": f"straight line x {ROAD_FACTOR} road factor at {AVG_SPEED_KMH} km/h"}


TOOLS = [get_incidents, get_truck, check_network, verify_driver, locate_phone,
         get_precool_warnings, nearest_depot]
