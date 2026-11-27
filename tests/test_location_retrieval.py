"""Location Retrieval wrapper tests.

Offline tests replace client.call, so they never call the API.
The live test calls the real sandbox and only runs when asked:
  $env:RUN_LIVE_TESTS = "1"; python -m pytest tests/test_location_retrieval.py -k live
"""
import json
import os

import pytest
import requests

from telstra import client
from telstra import location_retrieval as lr
from telstra.client import TelstraError

PHONE = "+61412345678"

CIRCLE = {  # live sandbox response
    "lastLocationTime": "2026-11-27T08:18:00.911Z",
    "area": {"areaType": "CIRCLE", "center": {"latitude": -37.8136, "longitude": 144.9631},
             "radius": 800},
    "sandbox": "Response from sandbox mock server.",
}
POLYGON = {  # square, 0.01 degrees either side of Melbourne CBD
    "lastLocationTime": "2026-11-27T08:20:00Z",
    "area": {"areaType": "POLYGON", "boundary": [
        {"latitude": -37.8036, "longitude": 144.9531},
        {"latitude": -37.8036, "longitude": 144.9731},
        {"latitude": -37.8236, "longitude": 144.9731},
        {"latitude": -37.8236, "longitude": 144.9531},
    ]},
}
UNKNOWN = {"status": "unknown", "lat": None, "lng": None, "radius_m": None,
           "last_location_time": None}


@pytest.fixture(autouse=True)
def offline(monkeypatch, request, tmp_path):
    """Clear the cache and use an empty recordings folder for every test (so a
    live test can't pass on recorded data); for offline tests also fake client.call."""
    lr._cache.clear()
    monkeypatch.setattr(lr, "RECORDED_DIR", tmp_path)
    if request.node.name.startswith("test_live_"):
        return None
    calls = []

    def respond_with(data=None, error=None):
        def fake_call(method, path, params=None, body=None):
            calls.append((method, path, body))
            if error is not None:
                raise error
            return data
        monkeypatch.setattr(client, "call", fake_call)

    return respond_with, calls


def test_circle(offline):
    respond_with, calls = offline
    respond_with(CIRCLE)
    assert lr.retrieve_location(PHONE) == {
        "status": "ok", "lat": -37.8136, "lng": 144.9631, "radius_m": 800,
        "last_location_time": "2026-11-27T08:18:00.911Z",
    }
    assert calls == [("POST", "/location-retrieval/retrieve", {"device": {"phoneNumber": PHONE}})]


def test_polygon_uses_centroid_and_covering_radius(offline):
    respond_with, _ = offline
    respond_with(POLYGON)
    result = lr.retrieve_location(PHONE)
    assert result["status"] == "ok"
    assert result["lat"] == pytest.approx(-37.8136)
    assert result["lng"] == pytest.approx(144.9631)
    # centre to corner: ~1112 m north-south, ~880 m east-west -> ~1418 m
    assert result["radius_m"] == pytest.approx(1418, abs=20)
    assert result["last_location_time"] == "2026-11-27T08:20:00Z"


@pytest.mark.parametrize("error", [
    TelstraError(422, {"code": "LOCATION_RETRIEVAL.UNABLE_TO_LOCATE"}),
    TelstraError(401, "Token rejected or expired."),
    TelstraError(500, {"errors": []}),
    requests.Timeout("timed out"),
    RuntimeError("TELSTRA_TOKEN is empty."),
])
def test_call_errors_are_unknown(offline, error):
    respond_with, _ = offline
    respond_with(error=error)
    assert lr.retrieve_location(PHONE) == UNKNOWN


@pytest.mark.parametrize("data", [
    {},
    {"area": {"areaType": "SQUARE"}},
    {"area": {"areaType": "CIRCLE", "center": {"latitude": -37.8}}},
    {"area": {"areaType": "POLYGON", "boundary": [{"latitude": -37.8, "longitude": 144.9}]}},
])
def test_bad_responses_are_unknown(offline, data):
    respond_with, _ = offline
    respond_with(data)
    assert lr.retrieve_location(PHONE) == UNKNOWN


@pytest.mark.parametrize("phone", ["0412345678", "61412345678", "+61 412 345 678", "", None])
def test_bad_phone_format_raises(offline, phone):
    respond_with, calls = offline
    respond_with(CIRCLE)
    with pytest.raises(ValueError):
        lr.retrieve_location(phone)
    assert calls == []


def test_successful_call_is_cached(offline):
    respond_with, calls = offline
    respond_with(CIRCLE)
    first = lr.retrieve_location(PHONE)
    second = lr.retrieve_location(PHONE)
    assert first == second
    assert len(calls) == 1


def test_errors_are_not_cached(offline):
    respond_with, calls = offline
    respond_with(error=TelstraError(500, "boom"))
    assert lr.retrieve_location(PHONE) == UNKNOWN
    respond_with(CIRCLE)
    assert lr.retrieve_location(PHONE)["status"] == "ok"
    assert len(calls) == 2


def test_recorded_path_uses_last_4_digits():
    assert lr.recorded_path(PHONE).name == "lr_5678.json"


def test_failed_call_falls_back_to_recording(offline, tmp_path, caplog):
    respond_with, _ = offline
    respond_with(error=TelstraError(503, "down"))
    (tmp_path / "lr_5678.json").write_text(json.dumps(CIRCLE))

    with caplog.at_level("WARNING"):
        result = lr.retrieve_location(PHONE)
    assert result["status"] == "ok" and result["radius_m"] == 800
    assert "using recorded response lr_5678.json" in caplog.text
    assert PHONE not in caplog.text  # only the last 4 digits are logged


def test_successful_call_ignores_recording(offline, tmp_path):
    respond_with, _ = offline
    respond_with(POLYGON)
    (tmp_path / "lr_5678.json").write_text(json.dumps(CIRCLE))
    assert lr.retrieve_location(PHONE)["radius_m"] != 800


def test_failed_call_without_recording_is_unknown(offline):
    respond_with, _ = offline
    respond_with(error=TelstraError(503, "down"))
    assert lr.retrieve_location(PHONE) == UNKNOWN


# ---- live sandbox test: opt-in only ----

@pytest.mark.skipif(
    not (os.getenv("RUN_LIVE_TESTS") == "1" and os.getenv("TELSTRA_TOKEN")),
    reason="live sandbox test: set RUN_LIVE_TESTS=1 and TELSTRA_TOKEN in .env",
)
def test_live_sandbox_returns_melbourne_cbd():
    result = lr.retrieve_location(PHONE)
    print(f"live: {result}")
    assert result["status"] == "ok"
    assert result["lat"] == pytest.approx(-37.8136, abs=0.01)
    assert result["lng"] == pytest.approx(144.9631, abs=0.01)
    assert result["radius_m"] == 800
