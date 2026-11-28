"""Detective tests. The LLM is mocked; the live Gemini test only runs when asked:
  $env:RUN_LIVE_TESTS = "1"; python -m pytest tests/test_agent_detective.py -k live -s
"""
import json
import os

import pytest

from agent import detective as d
from agent import tools
from telstra import location_verification as lv
from telstra import network_availability as na

T07 = {"rank": 2, "truck_id": "T07", "tier": 2, "cause": "off_route", "score": 25200,
       "worst_case_minutes_left": 74.9, "default_action": "Call driver now, prepare reroute to nearest depot",
       "suburb": "Altona North", "state": "VIC", "postcode": "3025", "lat": -37.865, "lng": 144.83,
       "route_id": "R_GEELONG", "circle_index": 1, "driver_phone": "+61400002001",
       "load": "Vaccines", "load_value_aud": 42000, "minutes_since_last_reading": 15,
       "last_temp_c": 4.1, "t_min_c": 2, "t_max_c": 8, "spoilage_risk_aud": 12600,
       "security_risk_aud": 12600, "tracker_status": "dark",
       "signals": {"tracker": "dark", "driver_phone": "off_route", "network": "healthy"}}
T09_SUSPICIOUS = {**T07, "truck_id": "T09", "rank": 1, "tier": 1, "cause": "suspicious", "score": 16500,
                  "suburb": "Werribee", "default_action": "Escalate to ops + security",
                  "signals": {"tracker": "dark", "driver_phone": "unreachable", "network": "healthy"}}
ROUTES = [{"route_id": "R_GEELONG", "circles": [
    {"lat": -37.8136, "lng": 144.9631, "radius_m": 2000, "suburb": "Melbourne"},
    {"lat": -37.865, "lng": 144.83, "radius_m": 2000, "suburb": "Altona North"}]}]
DEPOTS = [{"depot_id": "D_LAVERTON", "name": "Laverton North cold store", "lat": -37.83, "lng": 144.79}]

GOOD_REPLY = json.dumps({
    "explanation": "T07's tracker went dark 15 minutes ago in Altona North. The network there is healthy "
                   "but the driver's phone is outside the route area, so the truck is off route.",
    "recommended_action": "Call the driver now and prepare a reroute to Laverton North cold store (7 min).",
    "confidence": "high"})


def mock_telstra(monkeypatch):
    """The prefetched checks, offline: healthy network, driver's phone off route."""
    monkeypatch.setattr(na, "get_status", lambda *a: {"current": [], "near_future": [], "far_future": []})
    monkeypatch.setattr(na, "network_state", lambda *a, **k: na.HEALTHY)
    monkeypatch.setattr(lv, "verify_circle", lambda phone, circle: lv.OFF_ROUTE)


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    d.clear_cache()
    mock_telstra(monkeypatch)
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)  # never a real Ollama from .env in tests
    monkeypatch.delenv("LLM_CHAT_PROVIDER", raising=False)
    monkeypatch.delenv("OLLAMA_FOR_INVESTIGATE", raising=False)
    monkeypatch.delenv("OLLAMA_FOR_CHAT", raising=False)
    monkeypatch.setattr(tools, "DATA", tmp_path)
    (tmp_path / "depots.json").write_text(json.dumps(DEPOTS))
    (tmp_path / "routes.json").write_text(json.dumps(ROUTES))
    monkeypatch.setattr(d, "_sleep", lambda s: None)
    write_incident(tmp_path, T07)
    return tmp_path


def write_incident(path, *trucks):
    (path / "incidents.json").write_text(json.dumps(
        {"generated_at": "2026-11-27T10:30:00+11:00", "incidents": list(trucks),
         "planned_outage_warnings": [], "dollars_saved_aud": 0}))


@pytest.fixture
def llm(monkeypatch):
    """Fake Gemini (replaces one _generate request): calls the named tools, like
    automatic function calling, then replies."""
    calls = []
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "main-model")
    monkeypatch.delenv("LLM_FALLBACK_MODEL", raising=False)
    monkeypatch.setenv("LLM_CHAT_PROVIDER", "gemini")  # these chat tests are about Gemini

    def setup(reply=GOOD_REPLY, use_tools=()):
        def fake(model, system, prompt, fns, **kw):
            by_name = {f.__name__: f for f in fns}
            for name, args in use_tools:
                by_name[name](**args)
            calls.append({"prompt": prompt, "tools": sorted(by_name)})
            return reply
        monkeypatch.setattr(d, "_generate", fake)
        return calls
    return setup


# ---- investigate with a (mocked) LLM that calls tools ----

def test_investigate_prefetches_checks_then_makes_one_llm_call(llm):
    calls = llm()
    r = d.investigate("T07")
    assert r["truck_id"] == "T07" and r["cause"] == "off_route" and r["mode"] == "llm"
    assert r["confidence"] == "high" and "Laverton" in r["recommended_action"]
    assert [e["tool"] for e in r["evidence"]] == ["get_truck", "check_network", "verify_driver", "nearest_depot"]
    network, driver, depot = (e["result"] for e in r["evidence"][1:])
    assert network["network"] == "healthy" and driver["result"] == "FALSE" and depot["drive_minutes"] == 7
    assert "+61400002001" not in json.dumps(r["evidence"])
    (call,) = calls  # one request, with the checks' results in the prompt
    assert '"verify_driver"' in call["prompt"] and '"drive_minutes":7' in call["prompt"]
    assert call["tools"] == ["get_incidents", "get_precool_warnings", "locate_phone"]  # only what it lacks


def test_llm_may_still_call_an_extra_tool(llm, monkeypatch):
    from telstra import location_retrieval as lr
    monkeypatch.setattr(lr, "retrieve_location", lambda phone: {"status": "ok", "lat": -37.86, "lng": 144.83,
                                                                "radius_m": 800, "last_location_time": None})
    llm(use_tools=(("locate_phone", {"truck_id": "T07"}),))
    r = d.investigate("T07")
    assert [e["tool"] for e in r["evidence"]][-1] == "locate_phone" and r["mode"] == "llm"


def test_failed_check_is_passed_on_as_an_error_not_a_crash(llm, monkeypatch):
    def down(*a):
        raise RuntimeError("sandbox down")
    monkeypatch.setattr(lv, "verify_circle", down)
    calls = llm()
    r = d.investigate("T07")
    assert "error" in r["evidence"][2]["result"] and r["mode"] == "llm"
    assert '"error"' in calls[0]["prompt"]


def test_invented_number_falls_back_to_offline(llm):
    llm(reply=json.dumps({"explanation": "About 2 hours 10 minutes until unsafe.",
                          "recommended_action": "Call driver", "confidence": "high"}))
    r = d.investigate("T07")
    assert r["mode"] == "offline" and "not in any tool result" in r["offline_reason"]


@pytest.mark.parametrize("text, bad", [
    ("Load worth $42,000, 74.9 min left (75 min), p_fail 30%.", set()),
    ("Load worth $50,000.", {"50000"}),
])
def test_number_guard(text, bad):
    evidence = [{"result": {"load_value_aud": 42000, "worst_case_minutes_left": 74.9, "p_fail": 0.3}}]
    assert d.unsupported_numbers(text, evidence) == bad


def test_bad_json_reply_falls_back_to_offline(llm):
    llm(reply="I think the truck is off route.")
    assert d.investigate("T07")["mode"] == "offline"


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


def test_unknown_truck_gives_offline_note_not_a_crash(llm):
    calls = llm()
    r = d.investigate("T99")
    assert r["mode"] == "offline" and "no data for T99" in r["explanation"] and calls == []


# ---- chat ----

def test_ask_always_calls_the_llm(llm):
    calls = llm(reply="T07 is off route near Altona North; Laverton North is 7 min away.")
    assert "Laverton" in d.ask("What should we do about T07?")
    d.ask("What should we do about T07?")
    assert len(calls) == 2


def test_ask_may_repeat_numbers_from_the_question(llm):
    reply = "If T07 stays dark another 60 minutes it passes 74.9 minutes of safe time soon after."
    llm(reply=reply)  # 74.9 is in T07's prefetched facts, 60 in the question
    assert d.ask("What if T07 stays dark another 60 minutes?") == reply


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
    assert "don't quote the time left, the $ at risk" in p
    assert all(f in p for f in d.LIVE_FIELDS if f not in ("rank", "rank_reason"))  # every live number
    assert "under 30 minutes" in p and "under 60 minutes" in p


def test_band_wording_passes_number_guard(llm, fresh):
    # 30 and 60 are in no tool result here, but band words are allowed
    write_incident(fresh, {**T07, "worst_case_minutes_left": 45.2})
    llm(reply=json.dumps({"explanation": "T07 is off route near Altona North with under 60 minutes "
                                         "before the load could pass 8 C, not yet under 30 minutes.",
                          "recommended_action": "Call the driver now", "confidence": "high"}),
        use_tools=())
    assert d.investigate("T07")["mode"] == "llm"


# ---- fallback: retry, fallback model, offline template ----

class FakeAPIError(Exception):
    def __init__(self, code):
        super().__init__(f"{code} error")
        self.code = code


@pytest.fixture
def gemini(monkeypatch):
    """Scripted _generate: each item is an error code (raised) or a reply (returned)."""
    log = {"models": [], "sleeps": []}
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "main-model")
    monkeypatch.setenv("LLM_FALLBACK_MODEL", "backup-model")
    monkeypatch.setenv("LLM_CHAT_PROVIDER", "gemini")
    monkeypatch.setattr(d, "_sleep", lambda s: log["sleeps"].append(s))

    def setup(*script):
        steps = list(script)

        def fake(model, system, prompt, fns, **kw):
            log["models"].append(model)
            log.setdefault("kw", []).append(kw)
            by_name = {f.__name__: f for f in fns}
            if "get_precool_warnings" in by_name:  # investigate: an extra tool call per attempt
                by_name["get_precool_warnings"]()
            step = steps.pop(0)
            if isinstance(step, int):
                raise FakeAPIError(step)
            return step
        monkeypatch.setattr(d, "_generate", fake)
        return log
    return setup


def test_503_is_retried_once_after_2_seconds(gemini):
    log = gemini(503, GOOD_REPLY)
    r = d.investigate("T07")
    assert r["mode"] == "llm"
    assert log["models"] == ["main-model", "main-model"] and log["sleeps"] == [2]
    # the failed attempt's tool calls are not kept as evidence
    assert [e["tool"] for e in r["evidence"]] == [*d.PREFETCHED, "get_precool_warnings"]


def test_fallback_model_after_main_model_fails_twice(gemini):
    log = gemini(503, 429, GOOD_REPLY)
    assert d.investigate("T07")["mode"] == "llm"
    assert log["models"] == ["main-model", "main-model", "backup-model"]


def test_other_errors_are_not_retried_on_the_same_model(gemini):
    log = gemini(400, GOOD_REPLY)
    assert d.investigate("T07")["mode"] == "llm"
    assert log["models"] == ["main-model", "backup-model"] and log["sleeps"] == []


def test_everything_fails_gives_offline_template(gemini):
    log = gemini(429, 429, 503, 503)
    r = d.investigate("T07")
    assert log["models"] == ["main-model"] * 2 + ["backup-model"] * 2 and log["sleeps"] == [2, 2]
    assert r["mode"] == "offline" and "FakeAPIError" in r["offline_reason"]
    assert r["explanation"].startswith("Offline mode: T07's tracker is dark near Altona North")
    assert "off route" in r["explanation"] and "more than 60 minutes" in r["explanation"]
    assert r["recommended_action"] == T07["default_action"]
    assert r["worst_case_minutes_left"] == 74.9  # countdown still there


def test_no_key_goes_straight_to_offline(gemini, monkeypatch):
    log = gemini(GOOD_REPLY)
    monkeypatch.delenv("LLM_API_KEY")
    r = d.investigate("T07")
    assert r["mode"] == "offline" and r["offline_reason"].startswith("no LLM configured") and log["models"] == []


def test_use_llm_false_never_calls_the_llm(gemini):
    log = gemini(GOOD_REPLY)
    assert d.investigate("T07", use_llm=False)["mode"] == "offline"
    assert d.ask("Why is T07 first?", use_llm=False).startswith("Offline mode: T07")
    assert log["models"] == []


def test_offline_result_kept_then_llm_retried_later(gemini, monkeypatch):
    log = gemini(400, 400, GOOD_REPLY)
    assert d.investigate("T07")["mode"] == "offline"
    assert d.investigate("T07")["cached"] is True and len(log["models"]) == 2  # no new call
    monkeypatch.setattr(d, "OFFLINE_RETRY_S", 0)
    assert d.investigate("T07")["mode"] == "llm"


def test_online_truck_needs_no_llm(gemini, fresh):
    log = gemini(GOOD_REPLY)
    write_incident(fresh)  # nothing in incidents
    (fresh / "fused_state.json").write_text(json.dumps([{"truck_id": "T01", "tracker_status": "online",
                                                         "cause": None}]))
    r = d.investigate("T01")
    assert "online" in r["explanation"] and log["models"] == []


def test_ask_falls_back_to_top_incidents(gemini):
    gemini(503, 503, 503, 503)
    answer = d.ask("Which trucks need attention?")
    assert answer == ("Offline mode: the agent can't reach the LLM. Top incidents: "
                      "T07 is #2: tier 2 (other) (off_route). Action: Call driver now, prepare reroute to nearest depot.")


def test_template_bands_match_time_left():
    t = {**T07, "worst_case_minutes_left": 25}
    assert "under 30 minutes" in d.offline_investigation("T07", t, "test")["explanation"]
    t = {**T07, "worst_case_minutes_left": None}
    assert "can't pass its limit" in d.offline_investigation("T07", t, "test")["explanation"]


def test_fallback_models_are_a_comma_separated_list(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "main")
    monkeypatch.setenv("LLM_FALLBACK_MODEL", " backup-a, backup-b ,,main")
    assert d.gemini_models() == ["main", "backup-a", "backup-b"]  # blanks and repeats dropped
    monkeypatch.delenv("LLM_FALLBACK_MODEL")
    assert d.gemini_models() == ["main"]


def test_each_fallback_model_gets_the_same_retry_rule(gemini, monkeypatch):
    monkeypatch.setenv("LLM_FALLBACK_MODEL", "backup-a,backup-b")
    log = gemini(429, 429, 503, 400, GOOD_REPLY)
    assert d.investigate("T07")["mode"] == "llm"
    # main: 429, retry, 429 -> backup-a: 503, retry, 400 -> backup-b answers
    assert log["models"] == ["main-model", "main-model", "backup-a", "backup-a", "backup-b"]
    assert log["sleeps"] == [2, 2]


# ---- Ollama: local provider after Gemini ----

OLLAMA_REPLY = json.dumps({
    "explanation": "The tracker has gone dark in Altona North, the network there is healthy and the "
                   "driver's phone is off route, so the truck has left its route.",
    "recommended_action": "Call the driver and prepare a reroute to Laverton North cold store.",
    "confidence": "high"})


@pytest.fixture
def ollama(monkeypatch):
    """Fake local Ollama: records each request, returns the scripted replies (or raises)."""
    seen = []
    monkeypatch.setenv("OLLAMA_MODEL", "qwen2.5:7b")
    monkeypatch.setenv("OLLAMA_FOR_INVESTIGATE", "true")  # these tests are about Ollama investigating

    def setup(*replies):
        steps = list(replies)

        def fake(model, system, prompt, json_reply):
            seen.append({"model": model, "prompt": prompt, "json": json_reply})
            step = steps.pop(0)
            if isinstance(step, Exception):
                raise step
            return step
        monkeypatch.setattr(d, "_ollama_generate", fake)
        return seen
    return setup


def test_ollama_answers_when_every_gemini_model_fails(gemini, ollama):
    log = gemini(429, 429, 503, 503)
    seen = ollama(OLLAMA_REPLY)
    r = d.investigate("T07")
    assert r["mode"] == "llm" and r["model"] == "ollama:qwen2.5:7b"
    assert log["models"] == ["main-model", "main-model", "backup-model", "backup-model"]
    (req,) = seen  # once, no retry; JSON output asked for
    assert req["json"] is True and '"verify_driver"' in req["prompt"]  # same prefetched evidence
    assert [e["tool"] for e in r["evidence"]] == list(d.PREFETCHED)  # failed Gemini attempts dropped


def test_ollama_alone_without_a_gemini_key(gemini, ollama, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY")
    log = gemini(GOOD_REPLY)
    ollama(OLLAMA_REPLY)
    r = d.investigate("T07")
    assert r["model"] == "ollama:qwen2.5:7b" and log["models"] == []


def test_bad_gemini_reply_moves_on_to_ollama(gemini, ollama, monkeypatch):
    monkeypatch.delenv("LLM_FALLBACK_MODEL")
    invented = json.dumps({"explanation": "About 2 hours 10 minutes until unsafe.",
                           "recommended_action": "Call the driver", "confidence": "high"})
    log = gemini(invented)
    ollama(OLLAMA_REPLY)
    r = d.investigate("T07")
    assert log["models"] == ["main-model"]  # a bad reply is not retried on the same model
    assert r["model"] == "ollama:qwen2.5:7b"


@pytest.mark.parametrize("reply", [
    json.dumps({"explanation": "It has 2 hours 10 minutes left.", "recommended_action": "Wait",
                "confidence": "low"}),                       # invented number
    "not json at all",
    ConnectionError("Ollama is not running"),
])
def test_ollama_failure_gives_offline_template(gemini, ollama, monkeypatch, reply):
    monkeypatch.delenv("LLM_API_KEY")
    gemini()
    seen = ollama(reply)
    r = d.investigate("T07")
    assert r["mode"] == "offline" and len(seen) == 1


def test_ollama_request_format(monkeypatch):
    sent = {}

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"message": {"role": "assistant", "content": OLLAMA_REPLY}}

    def post(url, json, timeout):
        sent.update(url=url, body=json, timeout=timeout)
        return Resp()
    import requests
    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:11434/")
    assert d._ollama_generate("llama3.1:8b", "sys", "prompt", json_reply=True) == OLLAMA_REPLY
    assert sent["url"] == "http://127.0.0.1:11434/api/chat"
    body = sent["body"]
    assert body["model"] == "llama3.1:8b" and body["stream"] is False and body["format"] == "json"
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert sent["timeout"] == d.OLLAMA_TIMEOUT_S


# ---- chat provider ----

def test_chat_defaults_to_ollama_and_never_touches_gemini(gemini, ollama, monkeypatch):
    monkeypatch.delenv("LLM_CHAT_PROVIDER")
    log = gemini()
    seen = ollama("T07 is off route near Altona North; Laverton North cold store is 7 min away.")
    answer = d.ask("Why is T07 offline?")
    assert "Laverton" in answer and log["models"] == []
    (req,) = seen
    assert req["json"] is False and '"get_incidents"' in req["prompt"] and '"T07"' in req["prompt"]


def test_ollama_chat_failure_gives_offline_answer_not_gemini(gemini, ollama, monkeypatch):
    monkeypatch.delenv("LLM_CHAT_PROVIDER")
    log = gemini(GOOD_REPLY)
    ollama(ConnectionError("Ollama is not running"))
    assert d.ask("What's happening?").startswith("Offline mode") and log["models"] == []


def test_ollama_chat_answer_gets_the_number_check(gemini, ollama, monkeypatch):
    monkeypatch.delenv("LLM_CHAT_PROVIDER")
    gemini()
    ollama("T07 has about 3 hours 47 minutes left.")  # 47 is in no fact
    assert d.ask("How long has T07 got?").startswith("Offline mode")


def test_gemini_chat_falls_back_to_ollama_when_allowed(gemini, ollama, monkeypatch):
    monkeypatch.setenv("OLLAMA_FOR_CHAT", "true")
    log = gemini(400, 400)
    ollama("T07 is off route near Altona North.")
    assert d.ask("Why is T07 offline?") == "T07 is off route near Altona North."
    assert log["models"] == ["main-model", "backup-model"]


def test_unknown_chat_provider_means_ollama(monkeypatch):
    monkeypatch.setenv("LLM_CHAT_PROVIDER", "openai")
    assert d.chat_provider() == "ollama"
    monkeypatch.setenv("LLM_CHAT_PROVIDER", " Gemini ")
    assert d.chat_provider() == "gemini"


# ---- ranking rule + compact prompts ----

def test_system_prompt_explains_the_ranking():
    assert "ranked by tier first (0 unsafe, 1 suspicious, 2 other), then by score" in d.SYSTEM_PROMPT


def test_prompt_facts_are_compact_and_only_what_is_needed(llm):
    calls = llm()
    r = d.investigate("T07")
    prompt = calls[0]["prompt"]
    for gone in ("lat", "lng", "k", "t_out_c", "minutes_since_last_reading", "spoilage_risk_aud",
                 "phone", "radius_m", "basis", "depot_id"):
        assert f'"{gone}"' not in prompt
    for kept in ('"tier":2', '"cause":"off_route"', '"result":"FALSE"', '"network":"healthy"',
                 '"name":"Laverton North cold store"', '"worst_case_minutes_left":74.9'):
        assert kept in prompt
    assert len(d.facts_json(r["evidence"])) < 0.6 * len(json.dumps(r["evidence"], indent=1))
    assert "lat" in r["evidence"][0]["result"]  # returned evidence stays complete


def test_compact_keeps_errors_and_planner_gaps():
    assert d._compact_result("verify_driver", {"error": "403 not allowed"}) == {"error": "403 not allowed"}
    net = {"suburb": "Geelong West", "network": "planned_outage", "current_outages": [],
           "planned_outages": [{"window": "near_future", "start": "x", "end": "y", "duration_min": 134,
                                "technology": "5G", "root_cause": "Planned Maintenance"}],
           "planner_gaps": [{"truck_id": "T03", "start": "10:22", "end": "12:35", "duration_min": 134,
                             "technology": "5G", "root_cause": "Planned Maintenance"}]}
    out = d._compact_result("check_network", net)
    assert out["planned_outages"] == [{"window": "near_future", "duration_min": 134, "technology": "5G",
                                       "root_cause": "Planned Maintenance"}]
    assert out["planner_gaps"] == [{"truck_id": "T03", "start": "10:22", "end": "12:35", "duration_min": 134}]


def test_chat_facts_list_incidents_with_tier_and_score(gemini, ollama, monkeypatch):
    monkeypatch.delenv("LLM_CHAT_PROVIDER")
    gemini()
    seen = ollama("T07 is rank 2.")
    d.ask("why is T07 second?")
    prompt = seen[0]["prompt"]
    assert '"rank":2,"truck_id":"T07","tier":2,"cause":"off_route","score":25200' in prompt
    assert '"signals"' not in prompt.split('"get_incidents"')[1].split("\n")[0]  # incident rows stay short


# ---- Ollama keep-alive + warm-up ----

def _fake_post(monkeypatch, sent, fail=False):
    import requests

    class Resp:
        def raise_for_status(self):
            if fail:
                raise requests.HTTPError("404 model not found")

        def json(self):
            return {"message": {"content": OLLAMA_REPLY}, "response": ""}

    def post(url, json, timeout):
        sent.append({"url": url, "body": json})
        return Resp()
    monkeypatch.setattr(requests, "post", post)


def test_every_ollama_request_keeps_the_model_loaded(monkeypatch):
    sent = []
    _fake_post(monkeypatch, sent)
    d._ollama_generate("qwen2.5:3b", "sys", "prompt", json_reply=True)
    assert sent[0]["body"]["keep_alive"] == "30m"


def test_warm_up_loads_the_model_with_an_empty_prompt(monkeypatch):
    sent = []
    _fake_post(monkeypatch, sent)
    monkeypatch.setenv("OLLAMA_MODEL", "qwen2.5:3b")
    assert d.warm_up_ollama() >= 0
    (req,) = sent
    assert req["url"].endswith("/api/generate")
    assert req["body"] == {"model": "qwen2.5:3b", "prompt": "", "keep_alive": "30m"}


def test_warm_up_without_a_model_or_server_is_harmless(monkeypatch):
    sent = []
    _fake_post(monkeypatch, sent, fail=True)
    assert d.warm_up_ollama() is None and sent == []  # no OLLAMA_MODEL: nothing sent
    monkeypatch.setenv("OLLAMA_MODEL", "qwen2.5:3b")
    assert d.warm_up_ollama() is None  # server error: logged, never raised


# ---- rank_reason in prompts and the offline template ----

def test_rank_reason_reaches_investigate_and_chat_prompts(llm, gemini, ollama, monkeypatch, fresh):
    write_incident(fresh, {**T09_SUSPICIOUS}, {**T07, "rank": 2})
    calls = llm()
    d.investigate("T07")
    assert '"rank_reason":"T07 is #2: tier 2 (other)"' in calls[0]["prompt"]
    monkeypatch.delenv("LLM_CHAT_PROVIDER")
    seen = ollama("T09 is first: tier 1 ranks above all tier 2 trucks.")
    assert d.ask("why is T09 first?") == "T09 is first: tier 1 ranks above all tier 2 trucks."
    assert '"rank_reason":"T09 is #1: tier 1 (suspicious) ranks above all tier 2 trucks"' in seen[0]["prompt"]


def test_offline_template_says_why_and_stays_current(fresh):
    write_incident(fresh, {**T07, "rank": 1})
    first = d.investigate("T07", use_llm=False)
    assert first["explanation"].endswith("Priority: T07 is #1: tier 2 (other).")
    write_incident(fresh, {**T09_SUSPICIOUS}, {**T07, "rank": 2})
    again = d.investigate("T07", use_llm=False)  # same cause/tier/band: kept, but rebuilt
    assert again["cached"] is True
    assert again["explanation"].endswith("Priority: T07 is #2: tier 2 (other).")
    assert again["rank_reason"] == "T07 is #2: tier 2 (other)"


def test_offline_chat_gives_the_rank_reasons(fresh):
    write_incident(fresh, {**T09_SUSPICIOUS}, {**T07, "rank": 2})
    answer = d.ask("What's first?", use_llm=False)
    assert ("T09 is #1: tier 1 (suspicious) ranks above all tier 2 trucks (suspicious). "
            "Action: Escalate to ops + security. T07 is #2") in answer


# ---- OLLAMA_FOR_INVESTIGATE ----

def test_investigate_skips_ollama_by_default(gemini, ollama, monkeypatch):
    monkeypatch.delenv("OLLAMA_FOR_INVESTIGATE")
    log = gemini(503, 503, 503, 503)
    seen = ollama(OLLAMA_REPLY)
    r = d.investigate("T07")
    assert r["mode"] == "offline" and seen == []  # Gemini models, then the template
    assert log["models"] == ["main-model", "main-model", "backup-model", "backup-model"]


def test_investigate_without_gemini_key_goes_offline_even_with_ollama_set(gemini, ollama, monkeypatch):
    monkeypatch.delenv("OLLAMA_FOR_INVESTIGATE")
    monkeypatch.delenv("LLM_API_KEY")
    gemini()
    seen = ollama(OLLAMA_REPLY)
    r = d.investigate("T07")
    assert r["mode"] == "offline" and r["offline_reason"].startswith("no LLM configured") and seen == []


def test_chat_flag_is_separate_from_the_investigate_flag(gemini, ollama, monkeypatch):
    monkeypatch.delenv("OLLAMA_FOR_INVESTIGATE")
    monkeypatch.setenv("OLLAMA_FOR_CHAT", "true")
    gemini(400, 400)
    ollama("T07 is off route near Altona North.")
    assert d.ask("Why is T07 offline?") == "T07 is off route near Altona North."


@pytest.mark.parametrize("value, on", [("true", True), ("1", True), (" Yes ", True),
                                       ("false", False), ("", False), ("no", False)])
def test_ollama_for_investigate_values(monkeypatch, value, on):
    monkeypatch.setenv("OLLAMA_FOR_INVESTIGATE", value)
    assert d.ollama_for_investigate() is on



# ---- fast chat: facts first, one call, 15 s, no same-model retry ----

def test_chat_is_one_call_with_prefetched_facts_and_no_tools(llm, fresh):
    write_incident(fresh, {**T09_SUSPICIOUS}, {**T07, "rank": 2})
    calls = llm(reply="T09 is first: tier 1 (suspicious) ranks above all tier 2 trucks.")
    assert d.ask("why is T09 first?") == "T09 is first: tier 1 (suspicious) ranks above all tier 2 trucks."
    (call,) = calls
    assert call["tools"] == []  # no tool round trips
    assert '"rank_reason":"T09 is #1: tier 1 (suspicious) ranks above all tier 2 trucks"' in call["prompt"]
    assert '"get_precool_warnings"' in call["prompt"] and '"tool":"get_truck","args":{"truck_id":"T09"}' in call["prompt"]


def test_chat_uses_the_short_timeout_and_never_retries_a_model(gemini):
    log = gemini(429, 504)  # main quota, backup timeout
    answer = d.ask("Which trucks need attention?")
    assert answer.startswith("Offline mode")
    assert log["models"] == ["main-model", "backup-model"] and log["sleeps"] == []
    assert [kw["timeout_ms"] for kw in log["kw"]] == [d.CHAT_TIMEOUT_MS] * 2 == [15_000] * 2


def test_chat_skips_ollama_by_default_with_gemini(gemini, ollama):
    gemini(429, 429)
    seen = ollama("should not be asked")
    assert d.ask("Why is T07 offline?").startswith("Offline mode") and seen == []


def test_investigate_keeps_the_long_timeout(gemini):
    log = gemini(GOOD_REPLY)
    d.investigate("T07")
    assert log["kw"][0]["timeout_ms"] == d.REQUEST_TIMEOUT_MS == 60_000


@pytest.mark.parametrize("value, on", [("true", True), ("1", True), ("", False), ("false", False)])
def test_ollama_for_chat_values(monkeypatch, value, on):
    monkeypatch.setenv("OLLAMA_FOR_CHAT", value)
    assert d.ollama_for_chat() is on


# ---- Groq: first in the chain ----

@pytest.fixture
def groq(monkeypatch):
    """Fake Groq: records each request, returns scripted replies (an int = HTTP error code)."""
    seen = []
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")
    monkeypatch.delenv("GROQ_MODEL", raising=False)

    def setup(*replies):
        steps = list(replies)

        def fake(model, system, prompt, json_reply, timeout_ms=d.REQUEST_TIMEOUT_MS):
            seen.append({"model": model, "prompt": prompt, "json": json_reply, "timeout_ms": timeout_ms})
            step = steps.pop(0)
            if isinstance(step, int):
                raise d.GroqError(step, "error")
            return step
        monkeypatch.setattr(d, "_groq_generate", fake)
        return seen
    return setup


def test_groq_answers_first(groq, gemini):
    seen = groq(GOOD_REPLY)
    log = gemini(GOOD_REPLY)
    r = d.investigate("T07")
    assert r["mode"] == "llm" and r["model"] == "groq:openai/gpt-oss-120b" and log["models"] == []
    (req,) = seen
    assert req["json"] is True and '"verify_driver"' in req["prompt"]
    assert [e["tool"] for e in r["evidence"]] == list(d.PREFETCHED)


def test_groq_429_goes_to_gemini_without_retry(groq, gemini):
    seen = groq(429)
    log = gemini(GOOD_REPLY)
    r = d.investigate("T07")
    assert r["model"] == "main-model" and len(seen) == 1 and log["sleeps"] == []


def test_bad_groq_reply_goes_to_gemini(groq, gemini):
    groq(json.dumps({"explanation": "About 2 hours 10 minutes until unsafe.",
                     "recommended_action": "Call the driver", "confidence": "high"}))
    gemini(GOOD_REPLY)
    assert d.investigate("T07")["model"] == "main-model"


def test_groq_alone_and_groq_failing_alone(groq, gemini, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY")
    gemini()
    groq(GOOD_REPLY, 503)
    assert d.investigate("T07")["model"] == "groq:openai/gpt-oss-120b"
    d.clear_cache()
    r = d.investigate("T07")
    assert r["mode"] == "offline"


def test_chat_cloud_chain_starts_with_groq_at_15_s(groq, gemini, fresh):
    write_incident(fresh, {**T09_SUSPICIOUS}, {**T07, "rank": 2})
    seen = groq("T09 is first: tier 1 (suspicious) ranks above all tier 2 trucks.")
    log = gemini()
    assert d.ask("why is T09 first?").startswith("T09 is first")
    assert seen[0]["timeout_ms"] == 15_000 and seen[0]["json"] is False and log["models"] == []


def test_chat_groq_then_gemini_then_offline(groq, gemini):
    seen = groq(429)
    log = gemini(429, 504)
    assert d.ask("Which trucks need attention?").startswith("Offline mode")
    assert len(seen) == 1 and log["models"] == ["main-model", "backup-model"]


@pytest.mark.parametrize("provider", ["groq", "gemini"])
def test_groq_and_gemini_chat_settings_both_mean_the_cloud_chain(groq, monkeypatch, provider):
    monkeypatch.setenv("LLM_CHAT_PROVIDER", provider)
    seen = groq("T07 is off route near Altona North.")
    assert d.ask("Why is T07 offline?") == "T07 is off route near Altona North." and len(seen) == 1


def test_ollama_chat_setting_skips_groq(groq, ollama, monkeypatch):
    monkeypatch.delenv("LLM_CHAT_PROVIDER", raising=False)
    seen = groq("never")
    ollama("T07 is off route near Altona North.")
    assert d.ask("Why is T07 offline?") == "T07 is off route near Altona North." and seen == []


def test_groq_request_format(monkeypatch):
    sent = {}

    class Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"choices": [{"message": {"role": "assistant", "content": GOOD_REPLY}}]}

    def post(url, json, timeout, headers):
        sent.update(url=url, body=json, timeout=timeout, headers=headers)
        return Resp()
    import requests
    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")
    assert d._groq_generate("openai/gpt-oss-120b", "sys", "prompt", json_reply=True, timeout_ms=15_000) == GOOD_REPLY
    assert sent["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert sent["headers"] == {"Authorization": "Bearer test-groq-key"} and sent["timeout"] == 15
    body = sent["body"]
    assert body["model"] == "openai/gpt-oss-120b" and body["response_format"] == {"type": "json_object"}
    assert body["reasoning_effort"] == "low" and body["include_reasoning"] is False
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    d._groq_generate("llama-3.3-70b-versatile", "sys", "prompt", json_reply=False)
    assert "reasoning_effort" not in sent["body"] and "response_format" not in sent["body"]


def test_groq_http_error_carries_the_status(monkeypatch):
    class Resp:
        status_code = 429
        text = '{"error":{"message":"Rate limit reached ... tokens per minute (TPM): Limit 8000"}}'

    import requests
    monkeypatch.setattr(requests, "post", lambda *a, **k: Resp())
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")
    with pytest.raises(d.GroqError) as e:
        d._groq_generate("openai/gpt-oss-120b", "sys", "prompt", json_reply=True)
    assert e.value.code == 429 and "TPM" in str(e.value)


def test_groq_model_from_env(monkeypatch):
    monkeypatch.delenv("GROQ_MODEL", raising=False)
    assert d.groq_model() == "openai/gpt-oss-120b"
    monkeypatch.setenv("GROQ_MODEL", " openai/gpt-oss-20b ")
    assert d.groq_model() == "openai/gpt-oss-20b"


def test_tests_never_see_the_real_groq_key():
    assert os.getenv("GROQ_API_KEY") is None  # tests/conftest.py removes it


# ---- cause meanings + action rules ----

def test_system_prompt_explains_every_cause():
    p = d.SYSTEM_PROMPT
    for cause in ("tracker_fault", "patchy_coverage", "off_route", "suspicious", "no_coverage", "expected_gap"):
        assert f"- {cause}:" in p
    assert "possible theft or tampering" in p
    assert "Start from the truck's default_action" in p
    assert "Never recommend quarantine unless the truck is tier 0" in p


def test_investigate_prompt_names_the_default_action(llm, fresh):
    write_incident(fresh, {**T09_SUSPICIOUS})
    calls = llm(reply=json.dumps({"explanation": "Tracker and phone are both silent near Werribee while "
                                                 "the network is healthy: possible theft or tampering.",
                                  "recommended_action": "Escalate to ops + security", "confidence": "high"}))
    assert d.investigate("T09")["recommended_action"] == "Escalate to ops + security"
    prompt = calls[0]["prompt"]
    assert "Its cause is suspicious and it is tier 1" in prompt
    assert 'must start from: "Escalate to ops + security"' in prompt


def test_quarantine_for_a_tier_2_truck_is_rejected(llm):
    llm(reply=json.dumps({"explanation": "The truck is off route near Altona North.",
                          "recommended_action": "Divert to Laverton North cold store for quarantine",
                          "confidence": "high"}))
    r = d.investigate("T07")  # tier 2: the reply is unusable, so offline template
    assert r["mode"] == "offline" and "quarantin" not in r["recommended_action"].lower()


def test_quarantine_is_allowed_for_tier_0(llm, fresh):
    write_incident(fresh, {**T07, "tier": 0, "default_action": "Check load, quarantine if over limit"})
    llm(reply=json.dumps({"explanation": "The load is already over its limit.",
                          "recommended_action": "Check load, quarantine if over limit, at Laverton North cold store",
                          "confidence": "high"}))
    r = d.investigate("T07")
    assert r["mode"] == "llm" and "quarantine" in r["recommended_action"]


def test_bad_action_moves_on_to_the_next_model(groq, gemini):
    groq(json.dumps({"explanation": "The truck is off route near Altona North.",
                     "recommended_action": "Quarantine the load", "confidence": "high"}))
    gemini(GOOD_REPLY)
    assert d.investigate("T07")["model"] == "main-model"
