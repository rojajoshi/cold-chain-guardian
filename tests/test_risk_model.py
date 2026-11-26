import math

import pytest

from core.risk_model import (
    CAUSE_ACTIONS,
    TIER0_ACTION,
    default_action,
    score_truck,
    urgency,
    worst_case_minutes_left,
)


def make_truck(**overrides) -> dict:
    """A minimal C2 object: vaccine load, warm day, tracker dark 12 min."""
    truck = {
        "truck_id": "T07",
        "lat": -37.865, "lng": 144.83,
        "load": "Vaccines", "load_value_aud": 42000,
        "t_min_c": 2, "t_max_c": 8,
        "t_out_c": 24, "k": 0.002,
        "last_temp_c": 4.0,
        "minutes_since_last_reading": 12,
        "cause": "off_route",
        "signals": {"tracker": "dark", "driver_phone": "off_route", "network": "healthy"},
    }
    truck.update(overrides)
    return truck


def test_cold_day_infinite_time_and_no_spoilage_risk():
    left = worst_case_minutes_left(4.0, 6, 8, 0.002, 12)
    assert left == math.inf
    assert urgency(left) == 0.0

    scored = score_truck(make_truck(t_out_c=6, cause="tracker_fault"))
    assert scored["worst_case_minutes_left"] is None
    assert scored["spoilage_risk_aud"] == 0


def test_already_unsafe_is_tier_0():
    scored = score_truck(make_truck(last_temp_c=9))
    assert scored["tier"] == 0
    assert scored["worst_case_minutes_left"] == 0
    assert scored["default_action"] == TIER0_ACTION


def test_suspicious_cold_day_is_tier_1_and_ranks_above_bigger_tier_2():
    suspicious = score_truck(make_truck(truck_id="T09", t_out_c=6, cause="suspicious",
                                        load_value_aud=15000))
    assert suspicious["tier"] == 1
    assert suspicious["spoilage_risk_aud"] == 0
    assert suspicious["score"] == suspicious["security_risk_aud"] == 7500

    off_route = score_truck(make_truck(truck_id="T07", cause="off_route"))
    assert off_route["tier"] == 2
    assert off_route["score"] > suspicious["score"]

    # Ranker sort rule: tier first, then score descending.
    ranked = sorted([off_route, suspicious], key=lambda t: (t["tier"], -t["score"]))
    assert ranked[0]["truck_id"] == "T09"


def test_minutes_since_past_t_unsafe_is_tier_0():
    left = worst_case_minutes_left(4.0, 24, 8, 0.002, 200)
    assert left <= 0

    scored = score_truck(make_truck(minutes_since_last_reading=200))
    assert scored["tier"] == 0
    assert scored["worst_case_minutes_left"] == 0
    assert urgency(left) == 1.0


def test_vaccine_example_about_100_minutes_left():
    left = worst_case_minutes_left(4.0, 24, 8, 0.002, 12)
    assert left == pytest.approx(99.6, abs=0.5)
    assert score_truck(make_truck())["worst_case_minutes_left"] == pytest.approx(99.6, abs=0.1)


@pytest.mark.parametrize("k", [0, -0.001])
def test_non_positive_k_raises(k):
    with pytest.raises(ValueError):
        worst_case_minutes_left(4.0, 24, 8, k, 12)


def test_default_action_tier_0_wins_over_cause():
    assert default_action("suspicious", 0) == TIER0_ACTION
    assert default_action("suspicious", 50) == CAUSE_ACTIONS["suspicious"]
