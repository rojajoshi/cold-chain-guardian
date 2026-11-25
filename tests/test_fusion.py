import pytest

from core.fusion import diagnose, phone_signal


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
