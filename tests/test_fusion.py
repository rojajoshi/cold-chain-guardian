from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from core import fusion
from core.fusion import diagnose, fuse_fleet, fuse_truck, phone_signal
from core.risk_model import RISK_TABLE
from telstra.client import TelstraError

ROUTES = {"R1": [{"lat": -37.81, "lng": 144.96, "radius_m": 2000}]}


def make_truck(**overrides) -> dict:
    truck = {
        "truck_id": "T07", "route_id": "R1", "circle_index": 0,
        "driver_phone": "+61412345678", "tracker_status": "dark",
        "suburb": "Werribee", "state": "VIC", "postcode": "3030",
    }
    truck.update(overrides)
    return truck


@pytest.fixture
def fake_apis(monkeypatch):
    """Replace both Telstra calls. Set .network / .phone to control the results."""
    class Fake:
        network = "healthy"
        phone = "TRUE"
        network_calls = 0

    def network_state(suburb, state, postcode, sim_now=None):
        Fake.network_calls += 1
        Fake.sim_now = sim_now
        return Fake.network

    def verify_circle(phone, circle):
        if isinstance(Fake.phone, Exception):
            raise Fake.phone
        return Fake.phone

    monkeypatch.setattr(fusion.na, "network_state", network_state)
    monkeypatch.setattr(fusion.lv, "verify_circle", verify_circle)
    return Fake


# ---- the README decision table, one test per row

@pytest.mark.parametrize("phone, network, cause", [
    ("on_route", "healthy", "tracker_fault"),            # row 1
    ("on_route", "current_outage", "patchy_coverage"),   # row 2
    ("off_route", "healthy", "off_route"),               # row 3
    ("off_route", "current_outage", "off_route"),        # row 3, any network
    ("off_route", "planned_outage", "off_route"),        # off route beats expected gap
    ("unreachable", "healthy", "suspicious"),            # row 4
    ("unreachable", "current_outage", "no_coverage"),    # row 5
    ("unreachable", "planned_outage", "expected_gap"),   # row 6
    ("on_route", "planned_outage", "expected_gap"),      # row 6
])
def test_decision_table(phone, network, cause):
    assert diagnose("dark", phone, network) == cause


def test_online_tracker_has_no_cause():
    assert diagnose("online", "unreachable", "healthy") is None


def test_every_cause_is_known_to_risk_model():
    causes = {diagnose("dark", p, n)
              for p in ("on_route", "off_route", "unreachable")
              for n in ("healthy", "current_outage", "planned_outage")}
    assert causes <= set(RISK_TABLE)


# ---- PARTIAL handling

def test_one_partial_is_on_route_two_in_a_row_is_off_route():
    signal, streak = phone_signal("PARTIAL", 0)
    assert (signal, streak) == ("on_route", 1)
    signal, streak = phone_signal("PARTIAL", streak)
    assert (signal, streak) == ("off_route", 2)


def test_partial_streak_resets_on_clear_result():
    assert phone_signal("TRUE", 1) == ("on_route", 0)


def test_unknown_result_is_an_error():
    with pytest.raises(ValueError):
        phone_signal("MAYBE")


def test_partial_streak_carries_across_cycles(fake_apis):
    fake_apis.phone = "PARTIAL"
    streaks = {}
    first = fuse_truck(make_truck(), ROUTES, streaks)
    second = fuse_truck(make_truck(), ROUTES, streaks)
    assert first["cause"] == "tracker_fault"
    assert second["cause"] == "off_route"


# ---- fuse_truck with (fake) API calls

def test_fuse_truck_adds_cause_and_signals(fake_apis):
    fake_apis.network, fake_apis.phone = "healthy", "UNREACHABLE"
    out = fuse_truck(make_truck(load="Seafood"), ROUTES)
    assert out["cause"] == "suspicious"
    assert out["signals"] == {"tracker": "dark", "driver_phone": "unreachable", "network": "healthy"}
    assert out["load"] == "Seafood"   # C1 fields are kept


def test_online_truck_skips_api_calls(fake_apis):
    out = fuse_truck(make_truck(tracker_status="online"), ROUTES)
    assert out["cause"] is None
    assert fake_apis.network_calls == 0


def test_planner_flag_means_expected_gap(fake_apis):
    fake_apis.phone = "UNREACHABLE"
    out = fuse_truck(make_truck(planned_outage_flagged=True), ROUTES)
    assert out["cause"] == "expected_gap"
    assert fake_apis.network_calls == 0


def test_network_lookup_cached_per_suburb(fake_apis):
    trucks = [make_truck(truck_id="A"), make_truck(truck_id="B"),
              make_truck(truck_id="C", suburb="Footscray", postcode="3011")]
    fuse_fleet(trucks, ROUTES)
    assert fake_apis.network_calls == 2


def test_api_failure_errs_towards_higher_priority(fake_apis):
    fake_apis.network = "unknown"          # what network_state returns on any failure
    fake_apis.phone = TelstraError(404, "not found")
    out = fuse_truck(make_truck(), ROUTES)
    assert out["cause"] == "suspicious"
    assert len(out["fusion_warnings"]) == 2


def test_expired_token_stops_the_run(fake_apis):
    fake_apis.phone = TelstraError(401, "expired")
    with pytest.raises(TelstraError):
        fuse_truck(make_truck(), ROUTES)


def test_sim_time_is_passed_to_network_check(fake_apis):
    sim_now = datetime(2026, 12, 2, 11, 0, tzinfo=ZoneInfo("Australia/Melbourne"))
    fuse_truck(make_truck(), ROUTES, now=sim_now)
    assert fake_apis.sim_now == sim_now


# ---- main(): no silent fallback to fake data

def test_missing_fleet_state_stops_without_demo(monkeypatch, tmp_path):
    monkeypatch.setattr(fusion, "DATA", tmp_path)
    with pytest.raises(SystemExit, match="run the simulator first"):
        fusion.load_trucks(demo=False)


def test_demo_flag_uses_fake_fleet_and_says_so(capsys):
    trucks = fusion.load_trucks(demo=True)
    assert {t["truck_id"] for t in trucks} >= {"T03", "T09"}
    assert all("cause" not in t for t in trucks)
    assert "DEMO MODE" in capsys.readouterr().err


def test_fleet_state_is_used_when_present(monkeypatch, tmp_path):
    (tmp_path / "fleet_state.json").write_text('[{"truck_id": "S1"}]')
    monkeypatch.setattr(fusion, "DATA", tmp_path)
    assert fusion.load_trucks() == [{"truck_id": "S1"}]


# ---- simulation time

def test_sim_time_comes_from_the_trucks_timestamp():
    trucks = [{"truck_id": "A", "timestamp": "2026-12-02T11:00:00+11:00"}]
    assert fusion.sim_time(trucks) == datetime(2026, 12, 2, 11, 0,
                                               tzinfo=ZoneInfo("Australia/Melbourne"))


@pytest.mark.parametrize("trucks", [[], [{"truck_id": "A"}], [{"timestamp": "2026-12-02T11:00:00"}]])
def test_no_usable_timestamp_means_real_time(trucks):
    assert fusion.sim_time(trucks) is None


# ---- main(): planner gaps are applied before fusing (normal runs only)

@pytest.fixture
def quiet_main(monkeypatch, tmp_path):
    """Run fusion.main() without the APIs or writing files; record what reaches fuse_fleet."""
    seen = {}
    (tmp_path / "fleet_state.json").write_text(
        '[{"truck_id": "T03", "timestamp": "2026-11-27T10:22:00+11:00"}]')
    monkeypatch.setattr(fusion, "DATA", tmp_path)
    monkeypatch.setattr(fusion, "load_routes", lambda: {})
    monkeypatch.setattr(fusion, "write_fused", lambda fused: None)

    def apply(trucks, sim_now):
        seen["applied_at"] = sim_now
        return [dict(t, planned_outage_flagged=True) for t in trucks]

    def fuse(trucks, routes, now=None):
        seen["trucks"] = trucks
        return [dict(t, cause="expected_gap", signals={}) for t in trucks]

    monkeypatch.setattr(fusion, "apply_expected_gaps", apply)
    monkeypatch.setattr(fusion, "fuse_fleet", fuse)
    return seen


def test_main_applies_expected_gaps_at_sim_time(quiet_main):
    fusion.main([])
    assert quiet_main["applied_at"] == datetime(2026, 11, 27, 10, 22,
                                                tzinfo=ZoneInfo("Australia/Melbourne"))
    assert quiet_main["trucks"][0]["planned_outage_flagged"] is True


def test_demo_run_skips_the_planner(quiet_main):
    fusion.main(["--demo"])
    assert "applied_at" not in quiet_main
    assert not any(t.get("planned_outage_flagged") for t in quiet_main["trucks"])
