import json
import random
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from core.risk_model import worst_case_minutes_left
from simulator import fleet_sim as fs

MELB = ZoneInfo("Australia/Melbourne")
START = datetime(2026, 11, 27, 10, 0, tzinfo=MELB)

C1_FIELDS = {
    "timestamp", "truck_id", "route_id", "circle_index", "lat", "lng",
    "suburb", "state", "postcode", "tracker_msisdn", "tracker_status", "driver_phone",
    "last_temp_c", "minutes_since_last_reading", "load", "load_value_aud",
    "t_min_c", "t_max_c", "t_out_c", "k", "eta_by_suburb",
}

ROUTE = {"route_id": "R_TEST", "name": "test", "circles": [
    {"lat": -37.8136, "lng": 144.9631, "radius_m": 2000, "suburb": "Melbourne", "state": "VIC", "postcode": "3000"},
    {"lat": -37.8650, "lng": 144.8300, "radius_m": 2000, "suburb": "Altona North", "state": "VIC", "postcode": "3025"},
]}
TRUCK = {"truck_id": "T04", "load": "Vaccines", "load_value_aud": 42000, "t_min_c": 2, "t_max_c": 8,
         "tracker_msisdn": "61412345604", "driver_phone": "+61412345678", "route_id": "R_TEST"}


def make_fleet(events=(), settings=None, step=1):
    scenario = {"trucks": {"T04": settings or {}}, "events": list(events)}
    return fs.Fleet([TRUCK], [ROUTE], scenario, fs.SimClock(START, step))


def run_to(fleet, minute):
    state = fleet.state()
    while fleet.clock.minute < minute:
        state = fleet.tick()
    return state[0]


# ---- clock ----

def test_clock_advances_one_minute_per_tick():
    clock = fs.SimClock(START)
    for _ in range(3):
        clock.tick()
    assert clock.now == datetime(2026, 11, 27, 10, 3, tzinfo=MELB)
    assert clock.minute == 3 and clock.ticks == 3


def test_clock_step_minutes():
    clock = fs.SimClock(START, step_minutes=5)
    clock.tick()
    clock.tick()
    assert clock.minute == 10


def test_clock_needs_timezone_and_positive_step():
    with pytest.raises(ValueError):
        fs.SimClock(datetime(2026, 11, 27, 10, 0))
    with pytest.raises(ValueError):
        fs.SimClock(START, step_minutes=0)


# ---- temperature ----

def test_newton_warming_matches_risk_model():
    # Fridge fails at 4 C on a 24 C day: minutes until 8 C should match the risk model.
    truck = fs.Truck(info=TRUCK, route=fs.Route(ROUTE), t_out_c=24, k=0.002,
                     true_temp_c=4.0, fridge_ok=False)
    rng = random.Random(0)
    minutes = 0
    while truck.true_temp_c < 8:
        truck.update_temp(1, rng)
        minutes += 1
    expected = worst_case_minutes_left(4.0, 24, 8, 0.002, 0)  # ~111.6 min
    assert minutes == pytest.approx(expected, abs=1)


def test_working_fridge_stays_near_setpoint_and_precool_lowers_it():
    fleet = make_fleet([{"minute": 5, "truck_id": "T04", "event": "precool"}])
    temps = [run_to(fleet, m)["last_temp_c"] for m in range(1, 5)]
    assert all(3.7 <= t <= 4.3 for t in temps)
    assert 2.7 <= run_to(fleet, 6)["last_temp_c"] <= 3.3


def test_working_fridge_never_reaches_t_max_for_tight_loads():
    # Seafood 0-4 C: setpoint 2 C, so noise can't push a working fridge onto its limit.
    seafood = {**TRUCK, "truck_id": "T09", "load": "Seafood", "t_min_c": 0, "t_max_c": 4}
    fleet = fs.Fleet([seafood], [ROUTE], {"events": []}, fs.SimClock(START))
    temps = [fleet.tick()[0]["last_temp_c"] for _ in range(50)]
    assert fleet.trucks[0].setpoint_c == 2.0
    assert max(temps) < 4


def test_precool_never_goes_below_t_min_margin():
    seafood = {**TRUCK, "truck_id": "T09", "t_min_c": 0, "t_max_c": 4}
    fleet = fs.Fleet([seafood], [ROUTE],
                     {"events": [{"minute": 1, "truck_id": "T09", "event": "precool"},
                                 {"minute": 2, "truck_id": "T09", "event": "precool"}]},
                     fs.SimClock(START))
    run_to(fleet, 2)
    assert fleet.trucks[0].setpoint_c == 0.5  # 2 -> 1, then held at t_min + 0.5 instead of 0


def test_tracker_dark_fires_at_its_minute_and_freezes_reading():
    fleet = make_fleet([
        {"minute": 10, "truck_id": "T04", "event": "tracker_dark"},
        {"minute": 10, "truck_id": "T04", "event": "fridge_fail"},
    ])
    at_9 = run_to(fleet, 9)
    assert at_9["tracker_status"] == "online" and at_9["minutes_since_last_reading"] == 0

    at_10 = run_to(fleet, 10)
    assert at_10["tracker_status"] == "dark"
    assert at_10["minutes_since_last_reading"] == 1

    at_20 = run_to(fleet, 20)
    assert at_20["minutes_since_last_reading"] == 11
    # last reading stays put while the hidden truck keeps moving and warming
    for f in ("lat", "lng", "suburb", "last_temp_c", "eta_by_suburb"):
        assert at_20[f] == at_9[f]
    assert fleet.trucks[0].true_temp_c > at_9["last_temp_c"]


def test_phone_events_swap_to_sandbox_test_numbers():
    fleet = make_fleet([
        {"minute": 3, "truck_id": "T04", "event": "phone", "state": "off_route"},
        {"minute": 5, "truck_id": "T04", "event": "phone", "state": "partial"},
        {"minute": 7, "truck_id": "T04", "event": "phone", "state": "unreachable"},
        {"minute": 9, "truck_id": "T04", "event": "phone", "state": "on_route"},
    ])
    phones = {m: run_to(fleet, m)["driver_phone"] for m in (2, 3, 5, 7, 9)}
    assert phones == {2: "+61412345678", 3: "+61400002001", 5: "+61400002002",
                      7: "+61400004224", 9: "+61412345678"}


def test_events_fire_with_bigger_steps():
    fleet = make_fleet([{"minute": 7, "truck_id": "T04", "event": "tracker_dark"}], step=5)
    assert run_to(fleet, 5)["tracker_status"] == "online"
    assert run_to(fleet, 10)["tracker_status"] == "dark"


def test_tracker_online_resumes_readings():
    fleet = make_fleet([
        {"minute": 2, "truck_id": "T04", "event": "tracker_dark"},
        {"minute": 6, "truck_id": "T04", "event": "tracker_online"},
    ])
    assert run_to(fleet, 5)["minutes_since_last_reading"] == 4
    back = run_to(fleet, 6)
    assert back["tracker_status"] == "online" and back["minutes_since_last_reading"] == 0


@pytest.mark.parametrize("event", [
    {"minute": 1, "truck_id": "T04", "event": "explode"},
    {"minute": 1, "truck_id": "T99", "event": "tracker_dark"},
    {"minute": -1, "truck_id": "T04", "event": "tracker_dark"},
    {"minute": 1, "truck_id": "T04", "event": "phone", "state": "dark"},
])
def test_bad_events_are_rejected(event):
    with pytest.raises(ValueError):
        make_fleet([event])


# ---- movement + C1 output ----

def test_truck_moves_and_etas_count_down():
    fleet = make_fleet()
    start = run_to(fleet, 0)
    later = run_to(fleet, 5)
    assert (later["lat"], later["lng"]) != (start["lat"], start["lng"])
    assert set(later["eta_by_suburb"]) == {"Altona North"}
    eta = datetime.fromisoformat(later["eta_by_suburb"]["Altona North"])
    assert eta > fleet.clock.now


def test_truck_stops_at_end_of_route():
    fleet = make_fleet()
    end = run_to(fleet, 60)  # ~13 km at 80 km/h takes ~10 min
    assert end["suburb"] == "Altona North" and end["circle_index"] == 1
    assert end["eta_by_suburb"] == {}
    assert (end["lat"], end["lng"]) == (-37.865, 144.83)


def test_output_matches_c1_fields():
    s = run_to(make_fleet(), 3)
    assert set(s) == C1_FIELDS
    assert s["tracker_status"] in {"online", "dark"}
    assert datetime.fromisoformat(s["timestamp"]).tzinfo is not None
    assert s["suburb"] and s["state"] == "VIC" and s["postcode"]
    assert s["t_out_c"] == 24 and s["k"] == 0.002


def test_each_truck_has_its_own_noise_stream():
    """Adding a truck must not change another truck's readings (same seed)."""
    def temps(trucks):
        fleet = fs.Fleet(trucks, [ROUTE], {"trucks": {}, "events": []}, fs.SimClock(START), seed=0)
        return [next(s["last_temp_c"] for s in fleet.tick() if s["truck_id"] == "T04") for _ in range(10)]

    other = {**TRUCK, "truck_id": "T99", "tracker_msisdn": "61412345699"}
    alone, with_other = temps([TRUCK]), temps([other, TRUCK])
    assert alone == with_other
    assert len(set(alone)) > 1  # still noisy


def test_write_fleet_state_is_valid_json(tmp_path):
    path = tmp_path / "fleet_state.json"
    fs.write_fleet_state(make_fleet().state(), path)
    data = json.loads(path.read_text())
    assert isinstance(data, list) and set(data[0]) == C1_FIELDS
    assert list(tmp_path.iterdir()) == [path]  # no temp file left behind


HEALTHY = {"T01", "T02", "T06", "T08", "T10"}  # trucks with no scenario events


def test_demo_scenario_ends_with_the_five_demo_states(tmp_path, capsys):
    out = tmp_path / "fleet_state.json"
    fs.main(["--ticks", "30", "--speed", "0", "--out", str(out)])
    fleet = {s["truck_id"]: s for s in json.loads(out.read_text())}
    assert len(fleet) == 10
    state = {t: s for t, s in fleet.items() if t not in HEALTHY}
    assert all(fleet[t]["tracker_status"] == "online" for t in HEALTHY)  # no events: never dark

    assert all(s["tracker_status"] == "dark" for s in state.values())
    expected = {  # truck: (suburb, phone) -> the cause fusion should find
        "T03": ("Geelong West", "+61400004224"),  # unreachable, planned outage -> expected_gap
        "T04": ("Altona North", "+61412345678"),  # on route, healthy -> tracker_fault
        "T05": ("Footscray", "+61400004224"),     # unreachable, outage -> no_coverage
        "T07": ("Altona North", "+61400002001"),  # off route -> off_route
        "T09": ("Werribee", "+61400004224"),      # unreachable, healthy -> suspicious
    }
    assert {t: (s["suburb"], s["driver_phone"]) for t, s in state.items()} == expected
    assert "min  30" in capsys.readouterr().out
