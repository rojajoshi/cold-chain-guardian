"""End-to-end demo loop, fully offline: Telstra and the LLM are mocked, outputs go to tmp."""
import json

import pytest

from agent import decision_log, detective, tools
from scripts import run_demo
from telstra import location_verification as lv
from telstra import network_availability as na

# What the sandbox answers in the scenario (see data/scenario.json)
PHONES = {"+61400002001": lv.OFF_ROUTE, "+61400004224": lv.UNREACHABLE}
OUTAGES = {"Footscray": na.CURRENT_OUTAGE}
EXPECTED = {"T04": "tracker_fault", "T05": "no_coverage", "T07": "off_route",
            "T09": "suspicious", "T03": "expected_gap"}


@pytest.fixture
def demo(tmp_path, monkeypatch):
    monkeypatch.setattr(na, "network_state", lambda suburb, *a, **k: OUTAGES.get(suburb, na.HEALTHY))
    monkeypatch.setattr(lv, "verify_circle", lambda phone, circle: PHONES.get(phone, lv.ON_ROUTE))

    def no_live(*a, **k):
        raise AssertionError("no live Network Availability call in demo planning")
    monkeypatch.setattr(na, "get_status", no_live)

    def no_llm(*a, **k):
        raise AssertionError("--no-llm must never call the LLM")
    monkeypatch.setattr(detective, "_generate", no_llm)
    monkeypatch.setattr(tools, "DATA", tmp_path)
    return run_demo.Demo(data=tmp_path, use_llm=False)


def test_whole_scenario_runs_offline(demo, tmp_path):
    ticks = [demo.tick() for _ in range(25)]
    last = ticks[-1]
    assert {i["truck_id"]: i["cause"] for i in last["incidents"]} == EXPECTED

    doc = json.loads((tmp_path / "incidents.json").read_text())
    assert set(doc) == {"generated_at", "incidents", "planned_outage_warnings", "dollars_saved_aud"}
    assert [i["rank"] for i in doc["incidents"]] == [1, 2, 3, 4, 5]
    # pre-cooled: T03 30k, T08 12k, T06 18k, T01 55k; nothing approved yet
    assert doc["dollars_saved_aud"] == 115000

    for name in ("fleet_state.json", "fused_state.json", "expected_gaps.json"):
        assert (tmp_path / name).exists()
    log = decision_log.read()
    assert log and all(e["explanation"].startswith("Offline mode") for e in log)
    assert all(r["mode"] == "offline" for t in ticks for r in t["investigations"])


def test_warnings_count_down_then_drop_when_the_truck_enters_the_outage(demo):
    ticks = [demo.tick() for _ in range(25)]
    t03 = [next((w["minutes_until_outage"] for w in t["warnings"] if w["truck_id"] == "T03"), None)
           for t in ticks]
    seen = [m for m in t03 if m is not None]
    assert seen == sorted(seen, reverse=True) and seen[0] > seen[-1]
    assert t03[-1] is None  # inside the outage: an expected_gap incident now, not a warning
    assert all(w["action"] for t in ticks for w in t["warnings"])


def test_top3_kept_investigations_are_not_relogged(demo):
    for _ in range(19):
        demo.tick()
    n = len(decision_log.read())
    demo.tick()
    demo.tick()  # minutes 20-21: same top 3, causes and time bands
    assert len(decision_log.read()) == n


def test_savings_follow_the_precool_not_the_warning(demo):
    saved = [demo.tick()["dollars_saved"] for _ in range(25)]
    assert saved[:3] == [0] * 3  # warned, not pre-cooled yet
    # each load counts from its precool (T08 min 4, T03 5, T06 7, T01 10); dark warned
    # trucks (T04, T07, T09) never count, and a pre-cooled truck that enters its outage
    # (T08, T06 stay online there) keeps counting
    assert saved[3:10] == [12000, 42000, 42000, 60000, 60000, 60000, 115000]
    assert set(saved[9:]) == {115000}


def test_format_tick_mentions_simulated_savings(demo):
    s = None
    for _ in range(16):
        s = demo.tick()
    text = run_demo.format_tick(s)
    assert "(simulated)" in text and "top: #1" in text


def test_only_online_trucks_get_precool_warnings(demo):
    for _ in range(25):
        s = demo.tick()
        dark = {i["truck_id"] for i in s["incidents"]}
        assert not dark & {w["truck_id"] for w in s["warnings"]}
    # by minute 25 every demo truck on the Geelong route is dark; only healthy T01
    # (online, not at Geelong West yet) is still warned
    assert [w["truck_id"] for w in s["warnings"]] == ["T01"]
    assert not {"T03", "T04", "T07", "T09"} & {w["truck_id"] for w in s["warnings"]}


def test_current_warnings_skips_dark_and_flagged_trucks():
    from datetime import datetime
    from core.ranker import TZ
    now = datetime(2026, 11, 27, 10, 5, tzinfo=TZ)
    gap = {"truck_id": "T01", "suburb": "Geelong West", "postcode": "3218", "eta": "2026-11-27T10:30:00+11:00",
           "start": "2026-11-27T10:22:00+11:00", "end": "2026-11-27T12:35:00+11:00", "duration_min": 133,
           "technology": "5G", "root_cause": "Planned Maintenance", "window": "near_future"}
    truck = {"truck_id": "T01", "tracker_status": "online", "last_temp_c": 4.0, "t_min_c": 2, "t_max_c": 8,
             "t_out_c": 24, "k": 0.002, "minutes_since_last_reading": 0, "load": "Vaccines"}
    assert [w["truck_id"] for w in run_demo.current_warnings([truck], [gap], now)] == ["T01"]
    assert run_demo.current_warnings([{**truck, "tracker_status": "dark"}], [gap], now) == []
    assert run_demo.current_warnings([{**truck, "planned_outage_flagged": True}], [gap], now) == []


def test_incidents_are_stamped_with_the_sim_clock(demo, tmp_path):
    s = None
    for _ in range(12):
        s = demo.tick()
    doc = json.loads((tmp_path / "incidents.json").read_text())
    assert doc["generated_at"] == s["now"].isoformat(timespec="seconds") == "2026-11-27T10:12:00+11:00"


def test_each_run_starts_a_fresh_decision_log(demo, tmp_path):
    for _ in range(12):
        demo.tick()
    first_run = decision_log.read()
    assert first_run
    second = run_demo.Demo(data=tmp_path, use_llm=False)
    assert second.prev_log == tmp_path / run_demo.PREV_LOG
    assert decision_log.read() == []
    prev = [json.loads(line) for line in second.prev_log.read_text().splitlines()]
    assert prev == first_run


def test_no_previous_log_is_fine(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "DATA", tmp_path)
    assert run_demo.start_fresh_log(tmp_path) is None


def test_decisions_are_stamped_with_the_sim_clock(demo):
    for _ in range(12):
        demo.tick()
    stamps = [e["timestamp"] for e in decision_log.read()]
    assert stamps == ["2026-11-27T10:10:00+11:00", "2026-11-27T10:12:00+11:00"]  # T04, then T05


def test_main_warms_up_ollama_unless_no_llm(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(detective, "ollama_model", lambda: "qwen2.5:3b")
    monkeypatch.setenv("OLLAMA_FOR_INVESTIGATE", "true")
    monkeypatch.setattr(detective, "warm_up_ollama", lambda: calls.append("warm") or 1.5)

    class Stop(Exception):
        pass

    def stop(**k):
        raise Stop
    monkeypatch.setattr(run_demo, "Demo", stop)
    with pytest.raises(Stop):
        run_demo.main(["--ticks", "0", "--no-llm"])
    assert calls == []
    with pytest.raises(Stop):
        run_demo.main(["--ticks", "0"])
    assert calls == ["warm"]


def test_no_warm_up_when_investigations_skip_ollama(monkeypatch):
    calls = []
    monkeypatch.setattr(detective, "ollama_model", lambda: "qwen2.5:3b")
    monkeypatch.setenv("OLLAMA_FOR_INVESTIGATE", "false")
    monkeypatch.setattr(detective, "warm_up_ollama", lambda: calls.append("warm") or 1.5)

    class Stop(Exception):
        pass

    def stop(**k):
        raise Stop
    monkeypatch.setattr(run_demo, "Demo", stop)
    with pytest.raises(Stop):
        run_demo.main(["--ticks", "0"])
    assert calls == []


def test_format_tick_names_the_model_that_answered():
    from datetime import datetime
    from core.ranker import TZ
    inv = {"truck_id": "T07", "cached": False, "mode": "llm", "model": "groq:openai/gpt-oss-120b",
           "confidence": "high", "explanation": "Off route.", "recommended_action": "Call the driver"}
    s = {"minute": 15, "now": datetime(2026, 11, 27, 10, 15, tzinfo=TZ), "events": [], "incidents": [],
         "warnings": [], "dollars_saved": 0, "investigations": [inv, {**inv, "truck_id": "T05", "mode": "offline",
                                                                      "model": None, "confidence": "medium"}],
         "fusion_s": 0.1, "agent_s": 0.5}
    text = run_demo.format_tick(s)
    assert "agent T07 [llm groq:openai/gpt-oss-120b, high]" in text and "agent T05 [offline, medium]" in text
