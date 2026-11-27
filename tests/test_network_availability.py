"""Network Availability wrapper tests.

Offline tests replace client.call (or requests.request, to check what the
client sends), so they never call the API.
Live tests call the real sandbox and only run when asked:
  $env:RUN_LIVE_TESTS = "1"; python -m pytest tests/test_network_availability.py -k live
"""
import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
import requests

from telstra import client
from telstra import network_availability as na
from telstra.client import TelstraError

ADELAIDE = ZoneInfo("Australia/Adelaide")

OUTAGE_ITEM = {
    "state": "VIC", "suburb": "geelong west", "postcode": "3218",
    "start_timestamp": "2026-11-17 10:47:05 Australia/Adelaide",
    "end_timestamp": "2026-11-17 13:09:05 Australia/Adelaide",
    "duration": 8520,
    "root_cause": "Planned Maintenance",
    "is_planned": True,
    "technology": "5G",
}
FOOTSCRAY = {"current": [{**OUTAGE_ITEM, "suburb": "footscray", "postcode": "3011",
                          "root_cause": "Telstra Network (Hardware/Software/Config)",
                          "is_planned": True}],  # live Footscray current outage has is_planned true
             "past": [], "near_future": [], "far_future": []}
GEELONG_WEST = {"current": [], "past": [], "near_future": [OUTAGE_ITEM],
                "far_future": [{**OUTAGE_ITEM,
                                "start_timestamp": "2027-01-06 03:19:56 Australia/Melbourne",
                                "end_timestamp": "2027-01-06 07:15:38 Australia/Melbourne"}]}
HEALTHY = {"current": [], "past": [], "near_future": [], "far_future": []}


@pytest.fixture(autouse=True)
def offline(monkeypatch, request, tmp_path):
    """Clear the cache, and for offline tests fake client.call and point
    recordings at an empty temp folder."""
    na._cache.clear()
    # Empty recordings folder for every test, so a live test can't pass on recorded data.
    monkeypatch.setattr(na, "RECORDED_DIR", tmp_path)
    if request.node.name.startswith("test_live_"):
        return None
    calls = []

    def respond_with(data=None, error=None):
        def fake_call(method, path, params=None, body=None):
            calls.append((method, path, params))
            if error is not None:
                raise error
            return data
        monkeypatch.setattr(client, "call", fake_call)

    return respond_with, calls


def test_current_item_is_current_outage_even_if_is_planned(offline):
    respond_with, _ = offline
    respond_with(FOOTSCRAY)
    assert FOOTSCRAY["current"][0]["is_planned"] is True
    assert na.network_state("Footscray", "VIC", "3011") == "current_outage"


def test_near_future_without_sim_now_is_planned_outage(offline):
    respond_with, _ = offline
    respond_with(GEELONG_WEST)
    assert na.network_state("Geelong West", "VIC", "3218") == "planned_outage"


def test_near_future_inside_window_is_planned_outage(offline):
    respond_with, _ = offline
    respond_with(GEELONG_WEST)
    sim_now = datetime(2026, 11, 17, 11, 30, tzinfo=ADELAIDE)
    assert na.network_state("Geelong West", "VIC", "3218", sim_now=sim_now) == "planned_outage"


def test_near_future_outside_window_is_healthy(offline):
    respond_with, _ = offline
    respond_with(GEELONG_WEST)
    sim_now = datetime(2026, 11, 20, 10, 15, tzinfo=ADELAIDE)
    assert na.network_state("Geelong West", "VIC", "3218", sim_now=sim_now) == "healthy"


def test_only_far_future_is_healthy(offline):
    respond_with, _ = offline
    respond_with({**HEALTHY, "far_future": GEELONG_WEST["far_future"]})
    assert na.network_state("Geelong West", "VIC", "3218") == "healthy"


def test_window_check_works_across_time_zones(offline):
    respond_with, _ = offline
    respond_with(GEELONG_WEST)
    # 11:30 Adelaide = 12:00 Melbourne (both on daylight time in November)
    sim_now = datetime(2026, 11, 17, 12, 0, tzinfo=ZoneInfo("Australia/Melbourne"))
    assert na.network_state("Geelong West", "VIC", "3218", sim_now=sim_now) == "planned_outage"


def test_empty_lists_are_healthy(offline):
    respond_with, _ = offline
    respond_with(HEALTHY)
    assert na.network_state("Werribee", "VIC", "3030") == "healthy"


@pytest.mark.parametrize("error", [
    TelstraError(401, "Token rejected or expired."),
    TelstraError(500, {"errors": []}),
    requests.Timeout("timed out"),
    RuntimeError("TELSTRA_TOKEN is empty."),
])
def test_call_errors_are_unknown(offline, error):
    respond_with, _ = offline
    respond_with(error=error)
    assert na.network_state("Footscray", "VIC", "3011") == "unknown"


def test_bad_timestamp_is_unknown(offline):
    respond_with, _ = offline
    respond_with({"current": [], "near_future": [{**OUTAGE_ITEM, "start_timestamp": "soon"}]})
    sim_now = datetime(2026, 11, 17, 11, 30, tzinfo=ADELAIDE)
    assert na.network_state("Geelong West", "VIC", "3218", sim_now=sim_now) == "unknown"


@pytest.mark.parametrize("data", [{"current": []}, {"near_future": []}, {"errors": []}])
def test_missing_lists_are_unknown(offline, data):
    respond_with, _ = offline
    respond_with(data)
    assert na.network_state("Footscray", "VIC", "3011") == "unknown"


def test_naive_sim_now_raises(offline):
    respond_with, _ = offline
    respond_with(GEELONG_WEST)
    with pytest.raises(ValueError):
        na.network_state("Geelong West", "VIC", "3218", sim_now=datetime(2026, 11, 17, 11, 30))


def test_get_status_calls_client_and_caches(offline):
    respond_with, calls = offline
    respond_with(FOOTSCRAY)

    first = na.get_status("Footscray", "vic", "3011")
    second = na.get_status("FOOTSCRAY", "VIC", "3011")

    assert first == second == FOOTSCRAY
    assert calls == [("GET", "/network-availability/v1/status",
                      {"suburb": "footscray", "state": "VIC", "postcode": "3011"})]


def test_space_in_suburb_is_sent_as_percent_20(offline, monkeypatch, tmp_path):
    # Goes through the real client.call; only the HTTP layer is faked.
    # The API returns 400 for "geelong+west".
    monkeypatch.undo()  # put the real client.call back
    monkeypatch.setattr(na, "RECORDED_DIR", tmp_path)
    monkeypatch.setenv("TELSTRA_TOKEN", "test-token")
    sent = {}

    class Resp:
        status_code, ok = 200, True

        def json(self):
            return GEELONG_WEST

    def fake_request(method, url, **kwargs):
        sent["url"] = url
        return Resp()
    monkeypatch.setattr(client.requests, "request", fake_request)

    na.get_status("Geelong West", "VIC", "3218")
    assert sent["url"].endswith("/network-availability/v1/status"
                                "?suburb=geelong%20west&state=VIC&postcode=3218")


def test_recorded_path_name():
    assert na.recorded_path("Geelong West", "3218").name == "na_geelong_west_3218.json"


def test_failed_call_falls_back_to_recording(offline, tmp_path, caplog):
    respond_with, _ = offline
    respond_with(error=TelstraError(503, "down"))
    (tmp_path / "na_geelong_west_3218.json").write_text(json.dumps(GEELONG_WEST))

    with caplog.at_level("WARNING"):
        assert na.get_status("Geelong West", "VIC", "3218") == GEELONG_WEST
    assert "using recorded response na_geelong_west_3218.json" in caplog.text
    assert na.network_state("Geelong West", "VIC", "3218") == "planned_outage"


def test_successful_call_ignores_recording(offline, tmp_path):
    respond_with, _ = offline
    respond_with(HEALTHY)
    (tmp_path / "na_footscray_3011.json").write_text(json.dumps(FOOTSCRAY))
    assert na.get_status("Footscray", "VIC", "3011") == HEALTHY


def test_failed_call_without_recording_raises(offline):
    respond_with, _ = offline
    respond_with(error=TelstraError(503, "down"))
    with pytest.raises(TelstraError):
        na.get_status("Werribee", "VIC", "3030")


def test_errors_are_not_cached(offline):
    respond_with, calls = offline
    respond_with(error=TelstraError(500, "boom"))
    with pytest.raises(TelstraError):
        na.get_status("Footscray", "VIC", "3011")
    respond_with(FOOTSCRAY)
    assert na.get_status("Footscray", "VIC", "3011") == FOOTSCRAY
    assert len(calls) == 2


def test_parse_ts():
    assert na.parse_ts("2026-11-17 10:47:05 Australia/Adelaide") == \
        datetime(2026, 11, 17, 10, 47, 5, tzinfo=ADELAIDE)


def test_current_and_planned_outages_helpers():
    current = na.current_outages(FOOTSCRAY)
    assert [(o.window, o.suburb, o.duration_s) for o in current] == [("current", "footscray", 8520)]

    planned = na.planned_outages(GEELONG_WEST)
    assert [o.window for o in planned] == ["near_future", "far_future"]  # soonest first
    assert planned[0].root_cause == "Planned Maintenance" and planned[0].technology == "5G"
    assert planned[0].start == datetime(2026, 11, 17, 10, 47, 5, tzinfo=ADELAIDE)


# ---- live sandbox tests: opt-in only ----

live = pytest.mark.skipif(
    not (os.getenv("RUN_LIVE_TESTS") == "1" and os.getenv("TELSTRA_TOKEN")),
    reason="live sandbox test: set RUN_LIVE_TESTS=1 and TELSTRA_TOKEN in .env",
)


@live
def test_live_footscray_current_outage():
    assert na.network_state("Footscray", "VIC", "3011") == "current_outage"


@live
def test_live_geelong_west_planned_outage():
    assert na.network_state("Geelong West", "VIC", "3218") == "planned_outage"


@live
def test_live_werribee_records_state():
    state = na.network_state("Werribee", "VIC", "3030")
    print(f"Werribee VIC 3030 -> {state}")
    assert state in {"healthy", "current_outage", "planned_outage"}
