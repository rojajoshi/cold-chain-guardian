"""Location Retrieval API (Beta, CAMARA 0.5.0). Used on the driver phone.

POST /location-retrieval/retrieve
Body: {"device": {"phoneNumber": "+61..."}}
Response (confirmed live):
  {"lastLocationTime": "2026-11-27T08:18:00.911Z",
   "area": {"areaType": "CIRCLE", "center": {"latitude": -37.8136, "longitude": 144.9631},
            "radius": 800},
   "sandbox": "Response from sandbox mock server."}
CAMARA can also return {"areaType": "POLYGON", "boundary": [{"latitude", "longitude"}, ...]}.

Sandbox: always Melbourne CBD, 800 m circle, whatever number is sent. So the
dashboard can show the API working, but real distances come from the simulator.

Record-and-replay: if the live call fails and data/recorded/lr_<last 4 digits>.json
exists, the recorded response is used instead (and logged).
"""
import json
import logging
import math
import re
import time
from pathlib import Path

from telstra import client

log = logging.getLogger(__name__)

PATH = "/location-retrieval/retrieve"
OK = "ok"
UNKNOWN = "unknown"

CACHE_SECONDS = 60
RECORDED_DIR = Path(__file__).resolve().parent.parent / "data" / "recorded"
_cache: dict = {}  # phone -> (fetched_at, raw response)

E164 = re.compile(r"^\+[1-9]\d{6,14}$")
EARTH_RADIUS_M = 6_371_000


def recorded_path(phone_number: str) -> Path:
    """data/recorded/lr_<last 4 digits>.json, e.g. lr_5678.json."""
    return RECORDED_DIR / f"lr_{phone_number[-4:]}.json"


def get_location_raw(phone_number: str) -> dict:
    """Raw API response, cached for CACHE_SECONDS per number.

    If the live call fails and a recorded response exists, returns the
    recorded one. Otherwise raises.
    """
    if phone_number in _cache and time.time() - _cache[phone_number][0] < CACHE_SECONDS:
        return _cache[phone_number][1]
    try:
        data = client.call("POST", PATH, body={"device": {"phoneNumber": phone_number}})
    except Exception as e:
        path = recorded_path(phone_number)
        if not path.exists():
            raise
        log.warning("Location Retrieval live call failed for ...%s (%s); using recorded response %s",
                    phone_number[-4:], e, path.name)
        data = json.loads(path.read_text())
    _cache[phone_number] = (time.time(), data)
    return data


def _haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


def _area_to_circle(area: dict) -> tuple[float, float, float]:
    """(lat, lng, radius_m) for a CIRCLE, or for a POLYGON the vertex centroid
    and the distance to its furthest vertex (an approximate covering circle)."""
    area_type = area["areaType"]
    if area_type == "CIRCLE":
        c = area["center"]
        return float(c["latitude"]), float(c["longitude"]), float(area["radius"])
    if area_type == "POLYGON":
        points = [(float(p["latitude"]), float(p["longitude"])) for p in area["boundary"]]
        if len(points) < 3:
            raise ValueError("polygon needs at least 3 points")
        lat = sum(p[0] for p in points) / len(points)
        lng = sum(p[1] for p in points) / len(points)
        radius = max(_haversine_m(lat, lng, plat, plng) for plat, plng in points)
        return lat, lng, radius
    raise ValueError(f"unsupported areaType {area_type!r}")


def retrieve_location(phone_number: str) -> dict:
    """Approximate area of the driver's phone, for the dashboard's area circle.

    {"status": "ok", "lat", "lng", "radius_m", "last_location_time"} on success,
    {"status": "unknown", "lat": None, ...} on any error. Never raises, except
    ValueError for a phone number that isn't E.164 (e.g. "+61412345678").
    """
    if not isinstance(phone_number, str) or not E164.match(phone_number):
        raise ValueError(f"phone number must be E.164, e.g. +61412345678: {phone_number!r}")
    try:
        d = get_location_raw(phone_number)
        lat, lng, radius = _area_to_circle(d["area"])
        return {"status": OK, "lat": lat, "lng": lng, "radius_m": round(radius),
                "last_location_time": d.get("lastLocationTime")}
    except Exception:
        return {"status": UNKNOWN, "lat": None, "lng": None, "radius_m": None,
                "last_location_time": None}
