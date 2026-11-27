from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from core import outage_planner as op
from core.risk_model import worst_case_minutes_left
from telstra import network_availability as na

MELB = ZoneInfo("Australia/Melbourne")
NOW = datetime(2026, 11, 27, 10, 0, tzinfo=MELB)

ROUTES = {"R_GEELONG": {
    "Werribee": {"suburb": "Werribee", "state": "VIC", "postcode": "3030"},
    "Geelong West": {"suburb": "Geelong West", "state": "VIC", "postcode": "3218"},
}}


def ts(dt: datetime) -> str:
    """API timestamp format: '2026-11-27 10:30:00 Australia/Melbourne'."""
    return f"{dt:%Y-%m-%d %H:%M:%S} Australia/Melbourne"


def outage(start: datetime, minutes: int, tech="5G", cause="Planned Maintenance") -> dict:
    return {"state": "VIC", "suburb": "geelong west", "postcode": "3218",
            "start_timestamp": ts(start), "end_timestamp": ts(start + timedelta(minutes=minutes)),
            "duration": minutes * 60, "root_cause": cause, "description": "", "is_planned": True,
            "technology": tech}


def status(near=(), far=()) -> dict:
    return {"status": "ok", "current": [], "past": [], "near_future": list(near), "far_future": list(far)}


def truck(eta_min: int = 30, truck_id="T03", **extra) -> dict:
    t = {"truck_id": truck_id, "route_id": "R_GEELONG", "suburb": "Werribee", "state": "VIC",
         "postcode": "3030", "last_temp_c": 3.0, "t_min_c": 2, "t_max_c": 8, "t_out_c": 24,
         "k": 0.002, "tracker_status": "online",
         "eta_by_suburb": {"Geelong West": (NOW + timedelta(minutes=eta_min)).isoformat()}}
    t.update(extra)
    return t


@pytest.fixture
def na_returns(monkeypatch):
    """Mock get_status: suburb -> status dict (anything else is healthy)."""
    calls = []

    def setup(by_suburb: dict):
        def fake(suburb, state, postcode):
            calls.append(suburb)
            return by_suburb.get(suburb, status())
        monkeypatch.setattr(na, "get_status", fake)
        return calls
    return setup


# ---- gaps ----

def test_eta_inside_window_is_a_gap(na_returns):
    na_returns({"Geelong West": status(near=[outage(NOW + timedelta(minutes=20), 134)])})
    _, gaps = op.plan([truck(eta_min=30)], NOW, routes=ROUTES)
    assert len(gaps) == 1
    g = gaps[0]
    assert (g["truck_id"], g["suburb"], g["postcode"], g["window"]) == ("T03", "Geelong West", "3218", "near_future")
    assert g["duration_min"] == 134 and g["technology"] == "5G" and g["root_cause"] == "Planned Maintenance"
    assert datetime.fromisoformat(g["start"]) == NOW + timedelta(minutes=20)
    assert datetime.fromisoformat(g["end"]) == NOW + timedelta(minutes=154)


@pytest.mark.parametrize("eta_min", [10, 200])  # before the window opens, after it closes
def test_eta_outside_window_is_not_a_gap(na_returns, eta_min):
    na_returns({"Geelong West": status(near=[outage(NOW + timedelta(minutes=20), 134)])})
    assert op.plan([truck(eta_min=eta_min)], NOW, routes=ROUTES)[1] == []


def test_far_future_window_is_labelled(na_returns):
    na_returns({"Geelong West": status(far=[outage(NOW + timedelta(minutes=20), 300, tech="4G")])})
    (g,) = op.plan([truck(eta_min=30)], NOW, routes=ROUTES)[1]
    assert g["window"] == "far_future" and g["technology"] == "4G" and g["duration_min"] == 300


def test_one_lookup_per_suburb(na_returns):
    calls = na_returns({})
    op.plan([truck(truck_id="T03"), truck(truck_id="T09")], NOW, routes=ROUTES)
    assert calls == ["Geelong West"]


def test_failed_lookup_means_no_gap(monkeypatch):
    def boom(*a):
        raise RuntimeError("no token")
    monkeypatch.setattr(na, "get_status", boom)
    assert op.plan([truck()], NOW, routes=ROUTES) == ([], [])


def test_sim_now_needs_timezone():
    with pytest.raises(ValueError):
        op.plan([], datetime(2026, 11, 27, 10, 0), routes=ROUTES)


# ---- warnings ----

GW_134 = {"Geelong West": status(near=[outage(NOW + timedelta(minutes=20), 134)])}


def test_warning_matches_c6_and_counts_from_entry(na_returns):
    na_returns(GW_134)
    (w,), _ = op.plan([truck(eta_min=30)], NOW, routes=ROUTES)
    # C6 keys from data/sample_incidents.json come first
    assert list(w)[:6] == ["truck_id", "suburb", "postcode", "minutes_until_outage", "outage_minutes", "action"]
    assert w["minutes_until_outage"] == 30   # enters at its ETA
    assert w["outage_minutes"] == 124        # from entry to the end of the window, not the full 134
    assert (w["technology"], w["root_cause"], w["window"]) == ("5G", "Planned Maintenance", "near_future")


def test_safe_time_assumes_one_degree_precool():
    # 3.0 C pre-cooled to 2.0 C (= t_min): same as the risk model from 2.0 C
    expected = worst_case_minutes_left(2.0, 24, 8, 0.002, 0)  # ~159 min
    assert op.safe_minutes(truck(last_temp_c=3.0)) == pytest.approx(expected)
    # never pre-cooled below t_min
    assert op.safe_minutes(truck(last_temp_c=2.5)) == pytest.approx(expected)


def test_short_outage_pre_cool_and_confirm_contact(na_returns):
    na_returns(GW_134)  # 124 min out of contact < ~159 min safe
    (w,), _ = op.plan([truck(eta_min=30)], NOW, routes=ROUTES)
    assert w["safe_minutes"] == 159
    assert w["action"] == "Pre-cool now + confirm driver has backup contact"


def test_long_outage_suggests_route_or_order_change(na_returns):
    na_returns({"Geelong West": status(near=[outage(NOW + timedelta(minutes=20), 300)])})
    (w,), _ = op.plan([truck(eta_min=30)], NOW, routes=ROUTES)  # 290 min > ~159 min safe
    assert w["action"] == "Pre-cool and suggest a different route or delivery order"


def test_far_future_is_plan_ahead(na_returns):
    na_returns({"Geelong West": status(far=[outage(NOW + timedelta(minutes=20), 134)])})
    (w,), _ = op.plan([truck(eta_min=30)], NOW, routes=ROUTES)
    assert w["action"] == "Plan ahead"


def test_load_that_cannot_spoil_has_no_safe_limit(na_returns):
    na_returns(GW_134)
    (w,), _ = op.plan([truck(eta_min=30, t_out_c=6)], NOW, routes=ROUTES)  # cooler outside than t_max
    assert w["safe_minutes"] is None
    assert w["action"] == "Pre-cool now + confirm driver has backup contact"


def test_warnings_soonest_first(na_returns):
    na_returns(GW_134)
    warnings, _ = op.plan([truck(eta_min=60, truck_id="T09"), truck(eta_min=30, truck_id="T03")],
                          NOW, routes=ROUTES)
    assert [w["truck_id"] for w in warnings] == ["T03", "T09"]
