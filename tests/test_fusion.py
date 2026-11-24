import pytest

from core.fusion import diagnose


# ---- the README decision table, one test per row

@pytest.mark.parametrize("phone, network, cause", [
    ("on_route", "healthy", "tracker_fault"),            # row 1
    ("on_route", "current_outage", "patchy_coverage"),   # row 2
    ("off_route", "healthy", "off_route"),               # row 3
    ("off_route", "current_outage", "off_route"),        # row 3, any network
    ("unreachable", "healthy", "suspicious"),            # row 4
    ("unreachable", "current_outage", "no_coverage"),    # row 5
    ("unreachable", "planned_outage", "expected_gap"),   # row 6
    ("on_route", "planned_outage", "expected_gap"),      # row 6
])
def test_decision_table(phone, network, cause):
    assert diagnose("dark", phone, network) == cause


def test_online_tracker_has_no_cause():
    assert diagnose("online", "unreachable", "healthy") is None
