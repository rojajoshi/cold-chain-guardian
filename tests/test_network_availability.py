"""Network Availability wrapper tests.

Offline tests replace requests.get, so they never call the API.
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

ADELAIDE = ZoneInfo("Australia/Adelaide")

OUTAGE_ITEM = {
    "start_timestamp": "2026-11-17 10:47:05 Australia/Adelaide",
    "end_timestamp": "2026-11-17 13:09:05 Australia/Adelaide",
    "duration": 8520,
    "root_cause": "Planned Maintenance",
    "is_planned": True,
    "technology": "4G",
}
FOOTSCRAY = {"current": [{**OUTAGE_ITEM, "root_cause": "Unplanned Outage", "is_planned": False}],
             "past": [], "near_future": [], "far_future": []}
GEELONG_WEST = {"current": [], "past": [], "near_future": [OUTAGE_ITEM], "far_future": []}
HEALTHY = {"current": [], "past": [], "near_future": [], "far_future": []}


class FakeResponse:
    def __init__(self, data, status=200):
        self._data, self.status_code = data, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} error")

    def json(self):
        return self._data


@pytest.fixture(autouse=True)
def offline(monkeypatch, request, tmp_path):
    """Clear the cache, and for offline tests fake the token, base URL and API,
    and point recordings at an empty temp folder."""
    na._cache.clear()
    if request.node.name.startswith("test_live_"):
        return None
    calls = []
    monkeypatch.setattr(na, "RECORDED_DIR", tmp_path)
    monkeypatch.setattr(client, "BASE_URL", "https://na.test")
    monkeypatch.setattr(client, "get_token", lambda: "test-token")

    def respond_with(data, status=200):
        def fake_get(url, **kwargs):
            calls.append((url, kwargs))
            return FakeResponse(data, status)
        monkeypatch.setattr(na.requests, "get", fake_get)

    return respond_with, calls


def test_current_item_is_current_outage(offline):
    respond_with, _ = offline
    respond_with(FOOTSCRAY)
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


@pytest.mark.parametrize("status", [401, 500])
def test_http_error_is_unknown(offline, status):
    respond_with, _ = offline
    respond_with({}, status)
    assert na.network_state("Footscray", "VIC", "3011") == "unknown"


def test_timeout_is_unknown(offline, monkeypatch):
    def timeout(*args, **kwargs):
        raise requests.Timeout("timed out")
    monkeypatch.setattr(na.requests, "get", timeout)
    assert na.network_state("Footscray", "VIC", "3011") == "unknown"


def test_missing_token_is_unknown(offline, monkeypatch):
    def no_token():
        raise NotImplementedError("Add client credentials flow")
    monkeypatch.setattr(client, "get_token", no_token)
    assert na.network_state("Footscray", "VIC", "3011") == "unknown"


def test_bad_timestamp_is_unknown(offline):
    respond_with, _ = offline
    respond_with({"current": [], "near_future": [{**OUTAGE_ITEM, "start_timestamp": "soon"}]})
    sim_now = datetime(2026, 11, 17, 11, 30, tzinfo=ADELAIDE)
    assert na.network_state("Geelong West", "VIC", "3218", sim_now=sim_now) == "unknown"


def test_naive_sim_now_raises(offline):
    respond_with, _ = offline
    respond_with(GEELONG_WEST)
    with pytest.raises(ValueError):
        na.network_state("Geelong West", "VIC", "3218", sim_now=datetime(2026, 11, 17, 11, 30))


def test_get_status_sends_query_and_caches(offline):
    respond_with, calls = offline
    respond_with(FOOTSCRAY)

    first = na.get_status("Footscray", "vic", "3011")
    second = na.get_status("FOOTSCRAY", "VIC", "3011")

    assert first == second == FOOTSCRAY
    assert len(calls) == 1
    url, kwargs = calls[0]
    assert url == "https://na.test/network-availability/v1/status"
    assert kwargs["params"] == "suburb=footscray&state=VIC&postcode=3011"
    assert kwargs["headers"]["Authorization"] == "Bearer test-token"


def test_space_in_suburb_is_sent_as_percent_20(offline):
    # The API returns 400 for "geelong+west".
    respond_with, calls = offline
    respond_with(GEELONG_WEST)
    na.get_status("Geelong West", "VIC", "3218")
    assert calls[0][1]["params"] == "suburb=geelong%20west&state=VIC&postcode=3218"


@pytest.mark.parametrize("data", [{"current": []}, {"near_future": []}, {"errors": []}])
def test_missing_lists_are_unknown(offline, data):
    respond_with, _ = offline
    respond_with(data)
    assert na.network_state("Footscray", "VIC", "3011") == "unknown"


def test_recorded_path_name():
    assert na.recorded_path("Geelong West", "3218").name == "na_geelong_west_3218.json"


def test_failed_call_falls_back_to_recording(offline, tmp_path, caplog):
    respond_with, _ = offline
    respond_with({}, 503)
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
    respond_with({}, 503)
    with pytest.raises(requests.HTTPError):
        na.get_status("Werribee", "VIC", "3030")


def test_errors_are_not_cached(offline):
    respond_with, calls = offline
    respond_with({}, 500)
    with pytest.raises(requests.HTTPError):
        na.get_status("Footscray", "VIC", "3011")
    respond_with(FOOTSCRAY)
    assert na.get_status("Footscray", "VIC", "3011") == FOOTSCRAY
    assert len(calls) == 2


def test_parse_ts():
    assert na.parse_ts("2026-11-17 10:47:05 Australia/Adelaide") == \
        datetime(2026, 11, 17, 10, 47, 5, tzinfo=ADELAIDE)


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
