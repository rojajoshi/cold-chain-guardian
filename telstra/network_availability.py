"""Network Availability API (contract C4).

GET /network-availability/v1/status?suburb=...&state=...&postcode=...
Response: correlation-id, status, timestamp, and the lists current, past,
near_future, far_future. Each item has state, suburb, postcode,
start_timestamp ("2026-12-02 10:45:39 Australia/Melbourne"), end_timestamp,
duration (s), root_cause, description, is_planned, technology (4G/5G).
is_planned is true even for some current items (live Footscray), so only the
list an item is in tells current from planned.

Sandbox test suburbs (VIC):
  Footscray 3011     -> current outage
  Geelong West 3218  -> planned outage (near_future + far_future)
Outage windows move with the real date and change on every call.

Record-and-replay: if the live call fails and data/recorded/na_<suburb>_<postcode>.json
exists, get_status() returns that recorded response instead (and logs it).
"""
import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from telstra import client

log = logging.getLogger(__name__)

PATH = "/network-availability/v1/status"

HEALTHY = "healthy"
CURRENT_OUTAGE = "current_outage"
PLANNED_OUTAGE = "planned_outage"
UNKNOWN = "unknown"

CACHE_SECONDS = 60
RECORDED_DIR = Path(__file__).resolve().parent.parent / "data" / "recorded"
_cache: dict = {}  # (suburb, state, postcode) -> (fetched_at, data)


@dataclass
class Outage:
    suburb: str
    postcode: str
    start: datetime
    end: datetime
    duration_s: int
    root_cause: str
    technology: str
    is_planned: bool
    window: str  # "current", "near_future" or "far_future"


def recorded_path(suburb: str, postcode: str) -> Path:
    """data/recorded/na_<suburb>_<postcode>.json, e.g. na_geelong_west_3218.json."""
    return RECORDED_DIR / f"na_{suburb.lower().replace(' ', '_')}_{postcode}.json"


def get_status(suburb: str, state: str, postcode: str) -> dict:
    """Raw API response for one suburb, cached for CACHE_SECONDS per suburb.

    Uses client.call() (which handles the token, headers and %20 encoding).
    If the live call fails (no token, timeout, TelstraError) and a recorded
    response exists, returns the recorded one. Otherwise raises.
    """
    key = (suburb.lower(), state.upper(), postcode)
    if key in _cache and time.time() - _cache[key][0] < CACHE_SECONDS:
        return _cache[key][1]
    try:
        data = client.call("GET", PATH, params={"suburb": suburb.lower(), "state": state.upper(),
                                                "postcode": postcode})
    except Exception as e:
        path = recorded_path(suburb, postcode)
        if not path.exists():
            raise
        log.warning("Network Availability live call failed for %s %s %s (%s); using recorded response %s",
                    suburb, state, postcode, e, path.name)
        data = json.loads(path.read_text())
    _cache[key] = (time.time(), data)
    return data


def parse_ts(s: str) -> datetime:
    """'2026-12-02 10:45:39 Australia/Melbourne' -> timezone-aware datetime."""
    stamp, tz = s.rsplit(" ", 1)
    return datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZoneInfo(tz))


def _to_outage(item: dict, window: str) -> Outage:
    return Outage(
        suburb=item.get("suburb", ""),
        postcode=item.get("postcode", ""),
        start=parse_ts(item["start_timestamp"]),
        end=parse_ts(item["end_timestamp"]),
        duration_s=int(item.get("duration", 0)),
        root_cause=item.get("root_cause", ""),
        technology=item.get("technology", ""),
        is_planned=bool(item.get("is_planned", False)),
        window=window,
    )


def current_outages(status: dict) -> list[Outage]:
    return [_to_outage(i, "current") for i in status.get("current", [])]


def planned_outages(status: dict) -> list[Outage]:
    """Upcoming outages, soonest first (near_future = act now, far_future = plan ahead)."""
    items = [_to_outage(i, "near_future") for i in status.get("near_future", [])]
    items += [_to_outage(i, "far_future") for i in status.get("far_future", [])]
    return sorted(items, key=lambda o: o.start)


def network_state(suburb: str, state: str, postcode: str, sim_now: datetime | None = None) -> str:
    """"current_outage" | "planned_outage" | "healthy" | "unknown".

    Decided by which list an item is in, never by is_planned:
    - anything in current -> current_outage
    - else a near_future item -> planned_outage. With sim_now, only if
      start <= sim_now <= end; without it, any near_future item counts.
    - else -> healthy
    - any error (API, token, bad timestamp, current/near_future missing) -> unknown
    """
    if sim_now is not None and sim_now.tzinfo is None:
        raise ValueError("sim_now must be timezone-aware")
    try:
        d = get_status(suburb, state, postcode)
        if "current" not in d or "near_future" not in d:
            raise KeyError("response has no current/near_future lists")
        if d["current"]:
            return CURRENT_OUTAGE
        for item in d["near_future"] or []:
            if sim_now is None:
                return PLANNED_OUTAGE
            if parse_ts(item["start_timestamp"]) <= sim_now <= parse_ts(item["end_timestamp"]):
                return PLANNED_OUTAGE
        return HEALTHY
    except Exception:
        return UNKNOWN


if __name__ == "__main__":
    tests = [
        ("Footscray", "VIC", "3011"),
        ("Geelong West", "VIC", "3218"),
        ("Melbourne", "VIC", "3000"),
    ]
    for suburb, state, postcode in tests:
        status = get_status(suburb, state, postcode)
        print(f"{suburb} {postcode}: {network_state(suburb, state, postcode)}")
        for o in current_outages(status) + planned_outages(status):
            hours = o.duration_s / 3600
            print(f"  {o.window}: {o.start:%d %b %H:%M} -> {o.end:%H:%M} ({hours:.1f} h), "
                  f"{o.root_cause}, {o.technology}")
