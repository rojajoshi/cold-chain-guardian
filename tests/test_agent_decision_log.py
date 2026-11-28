import json
from datetime import datetime

import pytest

from agent import decision_log as dl
from agent import detective as d
from agent import tools
from core.ranker import TZ
from tests.test_agent_detective import DEPOTS, GOOD_REPLY, ROUTES, T07, mock_telstra, write_incident

C7_KEYS = ["timestamp", "truck_id", "cause", "action", "explanation", "needs_approval", "approved"]


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    d.clear_cache()
    mock_telstra(monkeypatch)
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    monkeypatch.setattr(tools, "DATA", tmp_path)
    (tmp_path / "depots.json").write_text(json.dumps(DEPOTS))
    (tmp_path / "routes.json").write_text(json.dumps(ROUTES))
    write_incident(tmp_path, T07)
    monkeypatch.setattr(d, "_sleep", lambda s: None)
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.delenv("LLM_FALLBACK_MODEL", raising=False)
    monkeypatch.setattr(d, "_generate", lambda model, system, prompt, fns, **kw: GOOD_REPLY)
    return tmp_path


def test_entry_has_the_c7_fields():
    r = {"truck_id": "T07", "cause": "off_route", "recommended_action": "Call the driver now",
         "explanation": "T07 is off route.", "mode": "llm"}
    e = dl.entry(r, T07, now=datetime(2026, 11, 27, 10, 30, tzinfo=TZ))
    assert list(e) == C7_KEYS
    assert e == {"timestamp": "2026-11-27T10:30:00+11:00", "truck_id": "T07", "cause": "off_route",
                 "action": "Call the driver now", "explanation": "T07 is off route.",
                 "needs_approval": True, "approved": None}


@pytest.mark.parametrize("cause, tier, expected", [
    ("off_route", 2, True), ("suspicious", 1, True), ("tracker_fault", 0, True),  # reroute, security, quarantine
    ("tracker_fault", 1, False), ("patchy_coverage", 2, False), ("no_coverage", 2, False),
    ("expected_gap", 3, False)])
def test_needs_approval(cause, tier, expected):
    assert dl.needs_approval({"cause": cause, "tier": tier}) is expected


def test_new_investigation_is_logged_once_kept_ones_are_not(data):
    d.investigate("T07")
    d.investigate("T07")  # same cause, tier, band: kept, not logged again
    (line,) = (data / "decision_log.jsonl").read_text().splitlines()
    e = json.loads(line)
    assert list(e) == C7_KEYS and e["truck_id"] == "T07" and e["approved"] is None
    assert e["action"] == json.loads(GOOD_REPLY)["recommended_action"]
    assert datetime.fromisoformat(e["timestamp"]).utcoffset() is not None


def test_cause_change_logs_a_new_decision(data):
    d.investigate("T07")
    write_incident(data, {**T07, "cause": "tracker_fault", "tier": 1,
                          "default_action": "Call driver to check tracker and fridge display"})
    d.investigate("T07")
    log = dl.read()
    assert [e["cause"] for e in log] == ["off_route", "tracker_fault"]
    assert [e["needs_approval"] for e in log] == [True, False]


def test_offline_retry_that_changes_nothing_is_not_logged_again(data, monkeypatch):
    def down(*a):
        raise RuntimeError("Gemini down")
    monkeypatch.setattr(d, "_generate", down)
    first = d.investigate("T07")
    monkeypatch.setattr(d.time, "monotonic", lambda: 10**9)  # past OFFLINE_RETRY_S: LLM tried again
    d.investigate("T07")
    (e,) = dl.read()
    assert first["mode"] == "offline" and e["explanation"].startswith("Offline mode")
    assert e["action"] == T07["default_action"]


def test_trucks_with_nothing_to_investigate_are_not_logged(data):
    d.investigate("T99")
    write_incident(data, {**T07, "cause": None})
    d.investigate("T07")
    assert dl.read() == []


def test_log_write_failure_does_not_break_investigate(monkeypatch):
    def full(record):
        raise OSError("disk full")
    monkeypatch.setattr(dl, "append", full)
    assert d.investigate("T07")["mode"] == "llm"


# ---- approvals ----

def test_record_approval_appends_a_c7_copy_of_the_latest_decision(data):
    d.investigate("T07")
    (decision,) = dl.read()
    rec = dl.record_approval("T07", True, now=datetime(2026, 11, 27, 10, 35, tzinfo=TZ))
    first, second = dl.read()
    assert first == decision  # the original line is never rewritten
    assert list(second) == C7_KEYS and second == rec
    assert second == {**decision, "approved": True, "timestamp": "2026-11-27T10:35:00+11:00"}
    assert dl.latest_decisions()["T07"]["approved"] is True


def test_reject_then_new_decision_resets_to_pending(data):
    d.investigate("T07")
    dl.record_approval("T07", False)
    assert dl.latest_decisions()["T07"]["approved"] is False
    write_incident(data, {**T07, "cause": "suspicious", "tier": 1})
    d.investigate("T07")  # a new decision is pending again
    latest = dl.latest_decisions()["T07"]
    assert latest["cause"] == "suspicious" and latest["approved"] is None


def test_approval_only_touches_that_truck(data):
    d.investigate("T07")
    dl.append({**dl.read()[0], "truck_id": "T03"})
    dl.record_approval("T03", True)
    latest = dl.latest_decisions()
    assert latest["T03"]["approved"] is True and latest["T07"]["approved"] is None


def test_approval_without_a_decision_is_an_error(data):
    with pytest.raises(ValueError, match="T07"):
        dl.record_approval("T07", True)
    assert dl.read() == []


def test_investigate_stamps_the_decision_with_now(data):
    d.investigate("T07", now=datetime(2026, 11, 27, 10, 15, tzinfo=TZ))
    assert dl.read()[0]["timestamp"] == "2026-11-27T10:15:00+11:00"
