import json

import pytest

from agent import decision_log, tools
from dashboard import changes


def test_first_values_are_not_a_change():
    prev, last = {}, {}
    assert changes.tile_deltas({"trucks dark": 3, "loads protected": 30000}, prev, last) == {}


def test_a_change_stays_until_that_tile_changes_again():
    prev, last = {}, {}
    changes.tile_deltas({"trucks dark": 3, "loads protected": 30000}, prev, last)
    changes.tile_deltas({"trucks dark": 4, "loads protected": 72000}, prev, last)
    assert last == {"trucks dark": 1, "loads protected": 42000}
    for _ in range(3):  # refreshes with nothing new keep the last change
        changes.tile_deltas({"trucks dark": 4, "loads protected": 72000}, prev, last)
    assert last == {"trucks dark": 1, "loads protected": 42000}
    changes.tile_deltas({"trucks dark": 2, "loads protected": 72000}, prev, last)
    assert last == {"trucks dark": -2, "loads protected": 42000}


def test_delta_text_and_colour():
    assert changes.delta_text(42000, is_money=True) == "+$42k"
    assert changes.delta_text(-500, is_money=True) == "-$500"
    assert changes.delta_text(1, is_money=False) == "+1"
    assert changes.delta_text(-2, is_money=False) == "-2"
    assert changes.delta_text(0, is_money=False) == ""
    assert changes.delta_is_good(42000, up_is_good=True)      # more protected: green
    assert not changes.delta_is_good(1, up_is_good=False)     # one more truck dark: red
    assert changes.delta_is_good(-1, up_is_good=False)        # one fewer dark: green


# ---- approvals ----


# made-up trucks: ids, causes and values chosen only for this test
INCIDENTS = [
    {"truck_id": "X1", "tier": 2, "cause": "off_route", "load_value_aud": 42000},
    {"truck_id": "X2", "tier": 1, "cause": "suspicious", "load_value_aud": 15500},
    {"truck_id": "X3", "tier": 0, "cause": "tracker_fault", "load_value_aud": 9000},
]
ACTIONS = {"X1": "Call driver now, prepare reroute to nearest depot",
           "X2": "Escalate to ops + security",
           "X3": "Check load, quarantine if over limit"}


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "DATA", tmp_path)
    (tmp_path / "trucks.json").write_text(json.dumps([]))
    for i in INCIDENTS:
        decision_log.append({"timestamp": "2026-11-27T10:20:00+11:00", "truck_id": i["truck_id"],
                             "cause": i["cause"], "action": ACTIONS[i["truck_id"]], "explanation": "x",
                             "needs_approval": True, "approved": None})
    return {"incidents": INCIDENTS, "planned_outage_warnings": []}


def test_each_approval_toast_names_its_own_truck_and_dollar_difference(data):
    first = changes.record("X1", True, data)
    second = changes.record("X2", True, data)
    assert first == "✅ X1 Call driver now approved: +$42k protected"
    assert second == "✅ X2 Escalate to ops + security approved: +$16k protected"
    assert decision_log.latest_decisions()["X1"]["approved"] is True


def test_no_dollar_part_when_nothing_more_is_protected(data):
    # an unsafe (tier 0) load is never counted, so approving it protects nothing new
    assert changes.record("X3", True, data) == "✅ X3 Check load approved"


def test_reject_toast(data):
    assert changes.record("X2", False, data) == "X2 Escalate to ops + security rejected"
    assert decision_log.latest_decisions()["X2"]["approved"] is False


def test_no_current_decision_raises(data):
    with pytest.raises(ValueError):
        changes.record("NOPE", True, data)
