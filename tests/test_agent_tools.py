import json

import pytest

from agent import tools
from telstra import location_retrieval as lr
from telstra import location_verification as lv
from telstra import network_availability as na
from telstra.client import TelstraError

T07 = {"rank": 2, "truck_id": "T07", "tier": 2, "cause": "off_route", "score": 25200,
       "worst_case_minutes_left": 74.9, "default_action": "Call driver now, prepare reroute to nearest depot",
       "suburb": "Altona North", "state": "VIC", "postcode": "3025", "lat": -37.865, "lng": 144.83,
       "route_id": "R_GEELONG", "circle_index": 1, "driver_phone": "+61400002001",
       "load": "Vaccines", "load_value_aud": 42000, "minutes_since_last_reading": 15,
       "last_temp_c": 4.1, "t_min_c": 2, "t_max_c": 8, "t_out_c": 24, "k": 0.003,
       "tracker_status": "dark", "p_fail": 0.3, "p_loss": 0.3,
       "signals": {"tracker": "dark", "driver_phone": "off_route", "network": "healthy"}}
T01_ONLINE = {"truck_id": "T01", "suburb": "Geelong West", "state": "VIC", "postcode": "3218",
              "lat": -38.145, "lng": 144.34, "route_id": "R_GEELONG", "circle_index": 3,
              "driver_phone": "+61412345678", "tracker_status": "online"}
ROUTES = [{"route_id": "R_GEELONG", "circles": [
    {"lat": -37.8136, "lng": 144.9631, "radius_m": 2000, "suburb": "Melbourne"},
    {"lat": -37.865, "lng": 144.83, "radius_m": 2000, "suburb": "Altona North"},
    {"lat": -37.9, "lng": 144.66, "radius_m": 2000, "suburb": "Werribee"},
    {"lat": -38.145, "lng": 144.34, "radius_m": 2000, "suburb": "Geelong West"}]}]
DEPOTS = [{"depot_id": "D_LAVERTON", "name": "Laverton North cold store", "lat": -37.83, "lng": 144.79},
          {"depot_id": "D_GEELONG", "name": "Geelong cold store", "lat": -38.13, "lng": 144.35}]
WARNING = {"truck_id": "T03", "suburb": "Geelong West", "postcode": "3218", "minutes_until_outage": 22,
           "outage_minutes": 129, "action": "Pre-cool now + confirm driver has backup contact"}
GAP = {"truck_id": "T03", "suburb": "Geelong West", "postcode": "3218", "start": "2026-11-27T10:22:00+11:00",
       "end": "2026-11-27T12:35:53+11:00", "duration_min": 134, "technology": "5G",
       "root_cause": "Planned Maintenance", "window": "near_future"}


@pytest.fixture
def data(tmp_path, monkeypatch):
    def put(name, obj):
        (tmp_path / name).write_text(json.dumps(obj))
    put("incidents.json", {"generated_at": "2026-11-27T10:30:00+11:00", "incidents": [T07],
                           "planned_outage_warnings": [WARNING], "dollars_saved_aud": 0})
    put("fused_state.json", [T07, T01_ONLINE])
    put("routes.json", ROUTES)
    put("depots.json", DEPOTS)
    put("expected_gaps.json", {"gaps": [GAP]})
    monkeypatch.setattr(tools, "DATA", tmp_path)
    return tmp_path


# ---- incidents + trucks ----

def test_get_incidents_is_small_and_ranked(data):
    out = tools.get_incidents()
    (i,) = out["incidents"]
    assert i["truck_id"] == "T07" and i["rank"] == 2 and i["cause"] == "off_route"
    assert "driver_phone" not in i and "lat" not in i  # small, and no phone numbers


def test_get_incidents_without_file_is_an_error(data):
    (data / "incidents.json").unlink()
    assert "error" in tools.get_incidents()


def test_get_truck_prefers_incidents_then_fused(data):
    t07 = tools.get_truck("T07")
    assert t07["worst_case_minutes_left"] == 74.9 and t07["signals"]["driver_phone"] == "off_route"
    assert "driver_phone" not in t07
    assert tools.get_truck("T01")["tracker_status"] == "online"  # only in fused_state.json


def test_unknown_truck_is_an_error_not_a_crash(data):
    assert "error" in tools.get_truck("T99")
    assert "error" in tools.nearest_depot("T99")


def test_get_precool_warnings(data):
    assert tools.get_precool_warnings() == {"warnings": [WARNING]}


# ---- Telstra tools (mocked) ----

def test_check_network_summarises_outages_and_planner_gaps(data, monkeypatch):
    status = {"current": [], "near_future": [{
        "suburb": "geelong west", "postcode": "3218", "start_timestamp": "2026-12-02 05:57:38 Australia/Melbourne",
        "end_timestamp": "2026-12-02 08:11:31 Australia/Melbourne", "duration": 8033,
        "root_cause": "Planned Maintenance", "technology": "5G", "is_planned": True}], "far_future": []}
    monkeypatch.setattr(na, "get_status", lambda *a: status)
    out = tools.check_network("Geelong West", "VIC", "3218")
    assert out["network"] == "planned_outage" and out["current_outages"] == []
    (p,) = out["planned_outages"]
    assert (p["window"], p["duration_min"], p["technology"]) == ("near_future", 134, "5G")
    assert out["planner_gaps"][0]["start"] == GAP["start"]


def test_check_network_failure_is_an_error(data, monkeypatch):
    def down(*a):
        raise TelstraError(503, "unavailable")
    monkeypatch.setattr(na, "get_status", down)
    assert "error" in tools.check_network("Footscray", "VIC", "3011")


def test_verify_driver_uses_current_route_circle(data, monkeypatch):
    seen = {}

    def fake(phone, circle):
        seen.update(phone=phone, circle=circle)
        return lv.OFF_ROUTE
    monkeypatch.setattr(lv, "verify_circle", fake)
    out = tools.verify_driver("T07")
    assert out == {"truck_id": "T07", "phone": "...2001", "circle_suburb": "Altona North",
                   "radius_m": 2000, "result": "FALSE"}
    assert seen["phone"] == "+61400002001" and seen["circle"]["suburb"] == "Altona North"


def test_verify_driver_error_is_returned(data, monkeypatch):
    def forbidden(*a):
        raise TelstraError(403, "not allowed")
    monkeypatch.setattr(lv, "verify_circle", forbidden)
    assert "403" in tools.verify_driver("T07")["error"]


def test_locate_phone_masks_number(data, monkeypatch):
    monkeypatch.setattr(lr, "retrieve_location", lambda phone: {
        "status": "ok", "lat": -37.86, "lng": 144.83, "radius_m": 800, "last_location_time": None})
    out = tools.locate_phone("T07")
    assert out["phone"] == "...2001" and out["radius_m"] == 800
    assert "+61400002001" not in json.dumps(out)


# ---- nearest depot ----

def test_haversine_one_degree_of_latitude():
    assert tools.haversine_km(-37.0, 144.0, -38.0, 144.0) == pytest.approx(111.19, abs=0.01)
    assert tools.haversine_km(-37.8, 144.8, -37.8, 144.8) == 0


def test_nearest_depot_picks_closest_with_drive_time(data):
    out = tools.nearest_depot("T07")  # Altona North
    km = tools.haversine_km(-37.865, 144.83, -37.83, 144.79)  # ~5.2 km to Laverton
    assert out["depot_id"] == "D_LAVERTON"
    assert out["distance_km"] == round(km, 1)
    assert out["drive_minutes"] == round(km * 1.3 / 60 * 60)
    assert tools.nearest_depot("T01")["depot_id"] == "D_GEELONG"  # Geelong West


def test_every_tool_has_a_docstring_for_the_llm():
    assert all(t.__doc__ and t.__name__ != "safe" for t in tools.TOOLS)


# ---- rank_reason ----

def _inc(truck_id, rank, tier):
    return {"truck_id": truck_id, "rank": rank, "tier": tier}


def test_rank_reason_follows_tier_then_score():
    fleet = [_inc("T09", 1, 1), _inc("T07", 2, 2), _inc("T04", 3, 2), _inc("T05", 4, 2)]
    reasons = [tools.rank_reason(i, fleet) for i in fleet]
    assert reasons == ["T09 is #1: tier 1 (suspicious) ranks above all tier 2 trucks",
                       "T07 is #2: highest score among tier 2",
                       "T04 is #3: 2nd highest score among tier 2",
                       "T05 is #4: 3rd highest score among tier 2"]


def test_rank_reason_for_unsafe_and_lone_trucks():
    fleet = [_inc("T04", 1, 0), _inc("T09", 2, 1), _inc("T07", 3, 2)]
    assert tools.rank_reason(fleet[0], fleet) == "T04 is #1: tier 0 (already unsafe) ranks above all tier 1 and 2 trucks"
    assert tools.rank_reason(fleet[2], fleet) == "T07 is #3: tier 2 (other)"
    assert tools.rank_reason({"truck_id": "T01"}, fleet) is None  # online: no rank


def test_incidents_and_truck_carry_rank_reason(data):
    assert tools.get_incidents()["incidents"][0]["rank_reason"] == "T07 is #2: tier 2 (other)"
    assert tools.get_truck("T07")["rank_reason"] == "T07 is #2: tier 2 (other)"
    assert "rank_reason" not in tools.get_truck("T01")  # not an incident
