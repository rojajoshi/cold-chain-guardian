"""Signal fusion: tracker + driver phone + network -> most likely cause.

Causes (see the Decision Logic table in README.md):
  tracker_fault, patchy_coverage, off_route, suspicious, no_coverage, expected_gap
Online trucks get cause None.
"""
from telstra import location_verification as lv
from telstra import network_availability as na

# Causes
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
