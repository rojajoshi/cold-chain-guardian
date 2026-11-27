"""Detective tests. The LLM is mocked; the live Gemini test only runs when asked:
  $env:RUN_LIVE_TESTS = "1"; python -m pytest tests/test_agent_detective.py -k live -s
"""
import json
import os

import pytest

from agent import detective as d
from agent import tools

T07 = {"rank": 2, "truck_id": "T07", "tier": 2, "cause": "off_route", "score": 25200,
       "worst_case_minutes_left": 74.9, "default_action": "Call driver now, prepare reroute to nearest depot",
       "suburb": "Altona North", "state": "VIC", "postcode": "3025", "lat": -37.865, "lng": 144.83,
       "route_id": "R_GEELONG", "circle_index": 1, "driver_phone": "+61400002001",
       "load": "Vaccines", "load_value_aud": 42000, "minutes_since_last_reading": 15,
       "last_temp_c": 4.1, "t_min_c": 2, "t_max_c": 8, "spoilage_risk_aud": 12600,
       "security_risk_aud": 12600, "tracker_status": "dark",
       "signals": {"tracker": "dark", "driver_phone": "off_route", "network": "healthy"}}
DEPOTS = [{"depot_id": "D_LAVERTON", "name": "Laverton North cold store", "lat": -37.83, "lng": 144.79}]

GOOD_REPLY = json.dumps({
    "explanation": "T07's tracker went dark 15 minutes ago in Altona North. The network there is healthy "
                   "but the driver's phone is outside the route area, so the truck is off route.",
    "recommended_action": "Call the driver now and prepare a reroute to Laverton North cold store (7 min).",
    "confidence": "high"})


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    d.clear_cache()
    monkeypatch.setattr(tools, "DATA", tmp_path)
    (tmp_path / "depots.json").write_text(json.dumps(DEPOTS))
    write_incident(tmp_path, T07)
    return tmp_path


def write_incident(path, *trucks):
    (path / "incidents.json").write_text(json.dumps(
        {"generated_at": "2026-11-27T10:30:00+11:00", "incidents": list(trucks),
         "planned_outage_warnings": [], "dollars_saved_aud": 0}))


@pytest.fixture
def llm(monkeypatch):
    """Fake Gemini: calls the named tools (like automatic function calling) then replies."""
    calls = []

    def setup(reply=GOOD_REPLY, use_tools=(("nearest_depot", {"truck_id": "T07"}),)):
        def fake(system, prompt, fns):
            by_name = {f.__name__: f for f in fns}
            for name, args in use_tools:
                by_name[name](**args)
            calls.append(prompt)
            return reply
        monkeypatch.setattr(d, "_call_llm", fake)
        return calls
    return setup


# ---- investigate with a (mocked) LLM that calls tools ----

def test_investigate_uses_tools_and_returns_evidence(llm):
    llm()
    r = d.investigate("T07")
    assert r["truck_id"] == "T07" and r["cause"] == "off_route" and r["mode"] == "llm"
    assert r["confidence"] == "high" and "Laverton" in r["recommended_action"]
    assert [e["tool"] for e in r["evidence"]] == ["get_truck", "nearest_depot"]
    assert r["evidence"][1]["result"]["drive_minutes"] == 7
    assert "+61400002001" not in json.dumps(r["evidence"])


def test_invented_number_is_rejected(llm):
    llm(reply=json.dumps({"explanation": "About 2 hours 10 minutes until unsafe.",
                          "recommended_action": "Call driver", "confidence": "high"}))
    with pytest.raises(ValueError, match="not in any tool result"):
        d.investigate("T07")


@pytest.mark.parametrize("text, bad", [
    ("Load worth $42,000, 74.9 min left (75 min), p_fail 30%.", set()),
    ("Load worth $50,000.", {"50000"}),
])
def test_number_guard(text, bad):
    evidence = [{"result": {"load_value_aud": 42000, "worst_case_minutes_left": 74.9, "p_fail": 0.3}}]
    assert d.unsupported_numbers(text, evidence) == bad


def test_bad_json_reply_is_rejected(llm):
    llm(reply="I think the truck is off route.")
    with pytest.raises(ValueError):
        d.investigate("T07")


# ---- re-investigation rule ----

@pytest.mark.parametrize("minutes, band", [(None, 0), (200, 0), (60, 0), (59.9, 1), (30, 1), (29, 2), (0, 2)])
def test_time_band(minutes, band):
    assert d.time_band(minutes) == band


def test_same_cause_tier_and_band_keeps_explanation_but_refreshes_countdown(llm, fresh):
    calls = llm()
    first = d.investigate("T07")
    write_incident(fresh, {**T07, "worst_case_minutes_left": 70.2, "spoilage_risk_aud": 13000, "rank": 1})
    again = d.investigate("T07")
    assert len(calls) == 1 and again["cached"] is True
    assert again["explanation"] == first["explanation"]
    assert (again["worst_case_minutes_left"], again["spoilage_risk_aud"], again["rank"]) == (70.2, 13000, 1)


@pytest.mark.parametrize("change", [
    {"cause": "suspicious"},
    {"tier": 1},
    {"worst_case_minutes_left": 59},   # crossed 60
    {"worst_case_minutes_left": 29},   # crossed 30 (and 60)
])
def test_cause_tier_or_time_band_change_reinvestigates(llm, fresh, change):
    calls = llm()
    d.investigate("T07")
    write_incident(fresh, {**T07, **change})
    assert d.investigate("T07")["cached"] is False
    assert len(calls) == 2


def test_unknown_truck_raises_lookup_error(llm):
    llm()
    with pytest.raises(LookupError):
        d.investigate("T99")


# ---- chat ----

def test_ask_always_calls_the_llm(llm):
    calls = llm(reply="T07 is off route near Altona North; Laverton North is 7 min away.")
    assert "Laverton" in d.ask("What should we do about T07?")
    d.ask("What should we do about T07?")
    assert len(calls) == 2


def test_ask_may_repeat_numbers_from_the_question(llm):
    llm(reply="If T07 stays dark another 60 minutes it passes 74.9 minutes of safe time soon after.",
        use_tools=(("get_truck", {"truck_id": "T07"}),))
    assert d.ask("What if T07 stays dark another 60 minutes?")


def test_model_from_env(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "gemini-test-flash")
    assert d.model_name() == "gemini-test-flash"
    monkeypatch.delenv("LLM_MODEL")
    assert d.model_name() == d.DEFAULT_MODEL


# ---- live Gemini: opt-in only ----

@pytest.mark.skipif(os.getenv("RUN_LIVE_TESTS") != "1" or not d.api_key(),
                    reason="live LLM test: set RUN_LIVE_TESTS=1 and LLM_API_KEY in .env")
def test_live_gemini_investigates_t07():
    r = d.investigate("T07")
    print(json.dumps({k: v for k, v in r.items() if k != "evidence"}, indent=2))
    print("tools used:", [e["tool"] for e in r["evidence"]])
    assert r["mode"] == "llm" and r["explanation"] and r["recommended_action"]


# ---- no live countdown numbers in explanations ----

def test_system_prompt_keeps_countdown_numbers_out_of_explanations():
    p = d.SYSTEM_PROMPT
    assert "don't quote the time left or the $ at risk" in p
    assert all(f in p for f in ("worst_case_minutes_left", "spoilage_risk_aud", "security_risk_aud"))
    assert "under 30 minutes" in p and "under 60 minutes" in p


def test_band_wording_passes_number_guard(llm, fresh):
    # 30 and 60 are in no tool result here, but band words are allowed
    write_incident(fresh, {**T07, "worst_case_minutes_left": 45.2})
    llm(reply=json.dumps({"explanation": "T07 is off route near Altona North with under 60 minutes "
                                         "before the load could pass 8 C, not yet under 30 minutes.",
                          "recommended_action": "Call the driver now", "confidence": "high"}),
        use_tools=())
    assert d.investigate("T07")["mode"] == "llm"
