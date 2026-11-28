import json

import pytest

from agent import decision_log as dl
from agent import savings, tools

TRUCKS = [{"truck_id": "T03", "load": "Insulin", "load_value_aud": 30000},
          {"truck_id": "T04", "load": "Vaccines", "load_value_aud": 42000},
          {"truck_id": "T07", "load": "Vaccines", "load_value_aud": 42000},
          {"truck_id": "T09", "load": "Seafood", "load_value_aud": 15000}]
WARNING_T03 = {"truck_id": "T03", "suburb": "Geelong West", "postcode": "3218", "minutes_until_outage": 17,
               "outage_minutes": 134, "action": "Pre-cool now + confirm driver has backup contact"}
T07 = {"truck_id": "T07", "tier": 2, "cause": "off_route", "load_value_aud": 42000}
T04_UNSAFE = {"truck_id": "T04", "tier": 0, "cause": "tracker_fault", "load_value_aud": 42000}


def decision(truck_id, approved):
    return {"timestamp": "2026-11-27T10:30:00+11:00", "truck_id": truck_id, "cause": "off_route",
            "action": "Reroute", "explanation": "x", "needs_approval": True, "approved": approved}


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "DATA", tmp_path)
    (tmp_path / "trucks.json").write_text(json.dumps(TRUCKS))
    return tmp_path


def test_precool_warning_protects_the_load_even_before_it_is_an_incident():
    assert savings.dollars_saved([], [WARNING_T03], decisions={}) == 30000  # value from trucks.json


def test_only_approved_actions_count():
    assert savings.dollars_saved([T07], [], decisions={"T07": decision("T07", None)}) == 0
    assert savings.dollars_saved([T07], [], decisions={"T07": decision("T07", False)}) == 0
    assert savings.dollars_saved([T07], [], decisions={"T07": decision("T07", True)}) == 42000


def test_each_truck_counted_once_and_unsafe_loads_never():
    decisions = {"T03": decision("T03", True), "T04": decision("T04", True)}
    incidents = [{"truck_id": "T03", "tier": 3, "cause": "expected_gap", "load_value_aud": 30000}, T04_UNSAFE]
    assert savings.dollars_saved(incidents, [WARNING_T03], decisions=decisions) == 30000


def test_incident_load_value_wins_over_trucks_file():
    assert savings.dollars_saved([{**T07, "load_value_aud": 50000}], [],
                                 decisions={"T07": decision("T07", True)}) == 50000


def test_unknown_load_value_counts_zero_not_a_crash(data):
    (data / "trucks.json").unlink()
    assert savings.dollars_saved([], [WARNING_T03], decisions={}) == 0


def test_reads_approvals_from_the_decision_log():
    dl.append(decision("T07", None))
    assert savings.dollars_saved([T07], [WARNING_T03]) == 30000
    dl.record_approval("T07", True)
    total = savings.dollars_saved([T07], [WARNING_T03])
    assert total == 72000 and isinstance(total, int)


def test_expected_gap_stays_counted_after_its_warning_is_gone():
    in_outage = {"truck_id": "T03", "tier": 3, "cause": "expected_gap", "load_value_aud": 30000}
    assert savings.dollars_saved([in_outage], [], decisions={}) == 30000


def test_warning_counts_only_once_the_load_is_precooled():
    assert savings.dollars_saved([], [WARNING_T03], decisions={}, precooled=set()) == 0
    assert savings.dollars_saved([], [WARNING_T03], decisions={}, precooled={"T03"}) == 30000


def test_warned_truck_that_became_a_problem_incident_is_not_counted():
    warning_t07 = {**WARNING_T03, "truck_id": "T07"}
    assert savings.dollars_saved([T07], [warning_t07], decisions={}) == 0  # off route, not saved
    assert savings.dollars_saved([T07], [warning_t07], decisions={"T07": decision("T07", True)}) == 42000


def test_precooled_truck_inside_its_outage_stays_counted_while_online():
    # T03's warning is gone (it has entered the outage) but its tracker is still online
    assert savings.dollars_saved([], [], decisions={}, precooled={"T03"}, in_outage={"T03"}) == 30000
    assert savings.dollars_saved([], [], decisions={}, precooled=set(), in_outage={"T03"}) == 0  # not pre-cooled
