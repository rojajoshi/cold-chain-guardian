"""Network Availability API.

GET /network-availability/v1/status?suburb=...&state=...&postcode=...
Response lists: current, past, near_future, far_future. Each item has
start_timestamp ("2026-12-02 10:45:39 Australia/Melbourne"), end_timestamp,
duration (s), root_cause, description, is_planned, technology (4G/5G).

Sandbox test suburbs (VIC):
  Footscray 3011     -> current outage
  Geelong West 3218  -> planned outage (near_future + far_future)
"""
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from telstra.client import call

PATH = "/network-availability/v1/status"

HEALTHY = "healthy"
CURRENT_OUTAGE = "current_outage"
PLANNED_OUTAGE = "planned_outage"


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


def get_status(suburb: str, state: str, postcode: str) -> dict:
    """Raw API response for one suburb."""
    return call("GET", PATH, params={"suburb": suburb, "state": state, "postcode": postcode})


def _parse_time(value: str) -> datetime:
    """'2026-12-02 10:45:39 Australia/Melbourne' -> timezone-aware datetime."""
    date_part, time_part, tz = value.split(" ", 2)
    return datetime.fromisoformat(f"{date_part} {time_part}").replace(tzinfo=ZoneInfo(tz))


def _to_outage(item: dict, window: str) -> Outage:
    return Outage(
        suburb=item.get("suburb", ""),
        postcode=item.get("postcode", ""),
        start=_parse_time(item["start_timestamp"]),
        end=_parse_time(item["end_timestamp"]),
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


def network_state(suburb: str, state: str, postcode: str) -> str:
    """One word for signal fusion: healthy / current_outage / planned_outage.

    planned_outage only counts if a planned window covers *now*; future windows
    are handled by the outage planner, not by fusion.
    """
    status = get_status(suburb, state, postcode)
    now = datetime.now(ZoneInfo("Australia/Melbourne"))
    for outage in current_outages(status):
        if outage.is_planned:
            return PLANNED_OUTAGE
        return CURRENT_OUTAGE
    for outage in planned_outages(status):
        if outage.start <= now <= outage.end:
            return PLANNED_OUTAGE
    return HEALTHY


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
