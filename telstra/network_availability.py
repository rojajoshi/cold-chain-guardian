"""Network Availability API (contract C4).

GET /network-availability/v1/status?suburb=...&state=...&postcode=...
Response: correlation-id, status, timestamp, and the lists current, past,
near_future, far_future. Each item has state, suburb, postcode,
start_timestamp, end_timestamp, duration (s), root_cause, description,
is_planned, technology. is_planned is true even for some current items, so
only the list an item is in tells current from planned.

Sandbox test suburbs (VIC):
  Footscray 3011     -> current outage
  Geelong West 3218  -> planned outage (near_future)
Outage windows move with the real date; they aren't fixed.

Record-and-replay: if the live call fails and data/recorded/na_<suburb>_<postcode>.json
exists, get_status() returns that recorded response instead (and logs it).
"""
import json
import logging
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

import requests

from telstra import client

log = logging.getLogger(__name__)

CACHE_SECONDS = 60
RECORDED_DIR = Path(__file__).resolve().parent.parent / "data" / "recorded"
_cache: dict = {}  # (suburb, state, postcode) -> (fetched_at, data)


def recorded_path(suburb: str, postcode: str) -> Path:
    """data/recorded/na_<suburb>_<postcode>.json, e.g. na_geelong_west_3218.json."""
    return RECORDED_DIR / f"na_{suburb.lower().replace(' ', '_')}_{postcode}.json"


def _fetch_live(suburb: str, state: str, postcode: str) -> dict:
    if not client.BASE_URL:
        raise RuntimeError("TELSTRA_BASE_URL is not set")
    # The API rejects "+" for spaces ("geelong+west"), so encode them as %20.
    query = urlencode({"suburb": suburb.lower(), "state": state.upper(), "postcode": postcode},
                      quote_via=quote)
    r = requests.get(
        f"{client.BASE_URL}/network-availability/v1/status",
        params=query,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {client.get_token()}",
            "Accept-Charset": "utf-8",
            "Correlation-Id": str(uuid.uuid4()),
            "Content-Language": "en-au",
        },
        timeout=10,
    )
    r.raise_for_status()
    return r.json()


def get_status(suburb: str, state: str, postcode: str) -> dict:
    """Raw Network Availability response, cached for CACHE_SECONDS per suburb.

    If the live call fails (no token, timeout, 4xx/5xx) and a recorded response
    exists, returns the recorded one. Otherwise raises.
    """
    key = (suburb.lower(), state.upper(), postcode)
    if key in _cache and time.time() - _cache[key][0] < CACHE_SECONDS:
        return _cache[key][1]
    try:
        data = _fetch_live(suburb, state, postcode)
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
    """"2026-11-17 10:47:05 Australia/Adelaide" -> timezone-aware datetime."""
    stamp, tz = s.rsplit(" ", 1)
    return datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZoneInfo(tz))


def network_state(suburb: str, state: str, postcode: str, sim_now: datetime | None = None) -> str:
    """"current_outage" | "planned_outage" | "healthy" | "unknown".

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
            return "current_outage"
        for item in d["near_future"] or []:
            if sim_now is None:
                return "planned_outage"
            if parse_ts(item["start_timestamp"]) <= sim_now <= parse_ts(item["end_timestamp"]):
                return "planned_outage"
        return "healthy"
    except Exception:
        return "unknown"
