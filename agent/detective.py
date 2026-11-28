"""Network Detective agent: reads the ranked incident list, picks actions,
explains them in plain English, answers ops questions. Never invents API results.

investigate(truck_id) -> {truck_id, cause, explanation, recommended_action,
                          confidence, evidence, ...}
ask(question) -> answer (dashboard chat)

LLM: Groq first (GROQ_API_KEY, GROQ_MODEL; OpenAI-compatible API, facts in the
prompt, no tools), then Google Gemini via google-genai (LLM_API_KEY, LLM_MODEL),
whose model may also call the functions in agent/tools.py. Every tool result used
is returned as evidence, and an answer quoting a number that isn't in that
evidence is rejected.
Fast path: investigate() runs get_truck, check_network, verify_driver and
nearest_depot itself and sends the results with the prompt, so one Gemini request
usually does it; the model may still call the other tools if it needs more.

Re-investigation rule (keeps us inside free-tier rate limits): a truck is sent
to the LLM again only when its cause or tier changes, or its worst-case time
left crosses 60 or 30 min. Otherwise the last explanation is kept, and only the
countdown numbers (time left, $ at risk) are refreshed from the risk model.
ask() always calls an LLM, fast: facts gathered first, one request with no tools,
15 s per model; by default the local Ollama model (LLM_CHAT_PROVIDER), and with
gemini, Ollama only as a fallback if OLLAMA_FOR_CHAT.

Fallback: GROQ_MODEL (once, no retry: its 429 is a per-minute token cap), then
LLM_MODEL, then each model in LLM_FALLBACK_MODEL (comma-separated;
each retried once after 2 s on 503/429), then OLLAMA_MODEL on the local Ollama
API (same prefetched-evidence prompt and number check, no tools; for investigate()
only when OLLAMA_FOR_INVESTIGATE is true), then an offline template built from the truck's own fields and
marked "offline mode", so the demo never breaks.
"""
import json
import logging
import os
import re
import time
from datetime import datetime

from dotenv import load_dotenv

from agent import decision_log, tools

load_dotenv()
log = logging.getLogger(__name__)
_sleep = time.sleep  # patched in tests

DEFAULT_MODEL = "gemini-3.6-flash"
MAX_TOOL_CALLS = 6
RETRY_STATUS = (429, 503)  # retried once per model
RETRY_DELAY_S = 2
REQUEST_TIMEOUT_MS = 60_000  # per investigate request
CHAT_TIMEOUT_MS = 15_000  # per chat request: an operator is waiting
DEFAULT_OLLAMA_URL = "http://localhost:11434"
OLLAMA_TIMEOUT_S = 180  # a 7-8B model on a laptop CPU can take a while
OLLAMA_KEEP_ALIVE = "30m"  # keep the model loaded between calls (Ollama's default is 5m)
PROVIDERS = ("groq", "gemini", "ollama")  # tried in this order, then the offline template
CLOUD = ("groq", "gemini")
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"  # production model on console.groq.com/docs/models
GROQ_MAX_TOKENS = 1024  # reply plus the model's (low-effort) reasoning
DEFAULT_CHAT_PROVIDER = "ollama"  # dashboard chat stays off the Gemini quota
OFFLINE_RETRY_S = 60  # an offline result is kept this long before trying the LLM again
TIME_BANDS = (60, 30)  # re-investigate when time left crosses these (minutes)
BAND_WORDS = {str(b) for b in TIME_BANDS}  # "under 30 minutes" is allowed in explanations
CONFIDENCE = ("high", "medium", "low")
LIVE_FIELDS = ("worst_case_minutes_left", "spoilage_risk_aud", "security_risk_aud", "score",
               "rank", "rank_reason", "minutes_since_last_reading")

SYSTEM_PROMPT = """You are Network Detective, an ops assistant for a refrigerated truck fleet
(vaccines, insulin, seafood, dairy). When a truck's IoT tracker goes dark you explain the
most likely cause from three signals: the tracker, the driver's phone (Telstra Location
Verification) and the network at the truck's suburb (Telstra Network Availability).

Rules:
- Use the tools to get facts. Only use numbers that appear in tool results, quoted exactly
  as given (minutes stay minutes, dollars as given). Never estimate or invent a number.
- In an investigation's explanation and action, don't quote the time left, the $ at risk
  or how long the tracker has been dark (worst_case_minutes_left, spoilage_risk_aud,
  security_risk_aud, score, minutes_since_last_reading): the dashboard shows them live and
  a quoted number goes stale. Say "the tracker has gone dark", not for how long. If urgency
  matters, use a band: "more than 60 minutes", "under 60 minutes" or "under 30 minutes".
- If a tool returns an error, say that check was unavailable; don't guess its result.
- Incidents are ranked by tier first (0 unsafe, 1 suspicious, 2 other), then by score
  (higher first): a truck in a lower tier ranks above any truck in a higher tier, whatever
  their scores.
- Actions are recommendations for a human operator to approve, never done automatically.
- Be brief and plain: no jargon, no markdown headings.

What each cause means (decided by signal fusion; explain it, don't re-diagnose it):
- tracker_fault: tracker dark, driver's phone on route, network healthy. The tracker
  device has probably failed; the truck itself is where it should be.
- patchy_coverage: tracker dark, phone on route, network not fully healthy. Coverage
  is dropping in and out; expect the tracker to reconnect.
- off_route: the driver's phone is outside the planned route area. The truck has left
  its route.
- suspicious: tracker dark AND phone unreachable while the network is healthy. Nothing
  explains both going silent: possible theft or tampering, a security matter.
- no_coverage: phone unreachable and a current network outage where the truck was last
  seen. The outage explains the silence.
- expected_gap: the truck is inside a planned outage the planner flagged, and it was
  pre-cooled. The silence is expected; no alarm.

The recommended action:
- Start from the truck's default_action and keep its meaning. You may only add specifics
  from the tool results: that the operator calls the driver, or the nearest depot's name
  for a reroute. Don't replace it with a different plan or add other steps.
- Never recommend quarantine unless the truck is tier 0 (load already unsafe)."""

INVESTIGATE_PROMPT = """Investigate truck {truck_id}. These checks have already been run for you
(tool name, arguments and result):
{facts}

Its cause is {cause} and it is tier {tier}. Its default_action, which your
recommended_action must start from: "{default_action}".
These results are enough for an investigation: reply now, without calling a tool. Only if a check above
returned an error may you call one other tool to fill that gap. Reply with only a JSON object:
{{"explanation": "2-3 plain sentences: what the signals show and the likely cause",
  "recommended_action": "one short action for the operator to approve",
  "confidence": "high" | "medium" | "low"}}"""

# Fast path: investigate() runs these itself and sends the results with the prompt, so a
# typical investigation is one Gemini request instead of one per tool round trip.
PREFETCHED = ("get_truck", "check_network", "verify_driver", "nearest_depot")

# What the prompt shows of each tool result (compact JSON, only what a reply needs).
# Evidence and the number check keep the full results.
TRUCK_PROMPT_FIELDS = ("truck_id", "rank", "tier", "cause", "score", "rank_reason", "signals", "suburb",
                       "load", "last_temp_c", "t_max_c", "worst_case_minutes_left", "default_action")
INCIDENT_PROMPT_FIELDS = ("rank", "truck_id", "tier", "cause", "score", "rank_reason",
                          "worst_case_minutes_left", "suburb", "load", "default_action")
OUTAGE_PROMPT_FIELDS = ("window", "duration_min", "technology", "root_cause")
WARNING_PROMPT_FIELDS = ("truck_id", "suburb", "minutes_until_outage", "outage_minutes", "action")

_cache: dict = {}  # truck_id -> {"key": (cause, tier, band), "result": dict}


# ---------------------------------------------------------------- LLM call

def groq_key() -> str | None:
    return (os.getenv("GROQ_API_KEY") or "").strip() or None


def groq_model() -> str:
    return (os.getenv("GROQ_MODEL") or "").strip() or DEFAULT_GROQ_MODEL


class GroqError(RuntimeError):
    """An HTTP error from Groq; .code is the status (429 = rate limit, e.g. 8K tokens/min)."""

    def __init__(self, code: int, message: str):
        super().__init__(f"Groq {code}: {message}")
        self.code = code


def _groq_generate(model: str, system: str, prompt: str, json_reply: bool,
                   timeout_ms: int = REQUEST_TIMEOUT_MS) -> str:
    """One request to Groq's OpenAI-compatible chat API (no tools: the facts are in
    the prompt). Low reasoning effort and no reasoning text in the reply keep each
    call small under the free tier's tokens-per-minute cap."""
    import requests  # noqa: PLC0415

    body = {"model": model, "temperature": 0.2, "max_completion_tokens": GROQ_MAX_TOKENS,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
    if model.startswith("openai/gpt-oss"):
        body.update(reasoning_effort="low", include_reasoning=False)
    if json_reply:
        body["response_format"] = {"type": "json_object"}
    resp = requests.post(GROQ_URL, json=body, timeout=timeout_ms / 1000,
                         headers={"Authorization": f"Bearer {groq_key()}"})
    if resp.status_code >= 400:
        raise GroqError(resp.status_code, resp.text[:200])
    text = ((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    if not text.strip():
        raise RuntimeError("Groq returned no text")
    return text


def ollama_model() -> str | None:
    """Local model for the Ollama provider (OLLAMA_MODEL), tried after Gemini."""
    return (os.getenv("OLLAMA_MODEL") or "").strip() or None


def ollama_url() -> str:
    return ((os.getenv("OLLAMA_URL") or "").strip() or DEFAULT_OLLAMA_URL).rstrip("/")


def api_key() -> str | None:
    return (os.getenv("LLM_API_KEY") or "").strip() or None


def model_name() -> str:
    return (os.getenv("LLM_MODEL") or "").strip() or DEFAULT_MODEL


def fallback_models() -> list[str]:
    """Optional backup models, in order (LLM_FALLBACK_MODEL, comma-separated)."""
    return [m.strip() for m in (os.getenv("LLM_FALLBACK_MODEL") or "").split(",") if m.strip()]


def gemini_models() -> list[str]:
    """LLM_MODEL then the fallbacks, each once."""
    return list(dict.fromkeys([model_name(), *fallback_models()]))


def _generate(model: str, system: str, prompt: str, fns: list,
              timeout_ms: int = REQUEST_TIMEOUT_MS) -> str:
    """One Gemini request with automatic function calling over fns (none if empty).
    Returns the reply text.

    The SDK's own retries are off so our retry rule (in _call_llm) is the only one.
    """
    from google import genai  # noqa: PLC0415 - only needed when the LLM is used
    from google.genai import types  # noqa: PLC0415

    client = genai.Client(api_key=api_key(), http_options=types.HttpOptions(
        timeout=timeout_ms, retry_options=types.HttpRetryOptions(attempts=1)))
    resp = client.models.generate_content(
        model=model, contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=system, tools=fns or None, temperature=0.2,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(
                maximum_remote_calls=MAX_TOOL_CALLS)))
    if not resp.text:
        raise RuntimeError("LLM returned no text")
    return resp.text


def _retryable(err: Exception) -> bool:
    return getattr(err, "code", None) in RETRY_STATUS


def _ollama_generate(model: str, system: str, prompt: str, json_reply: bool) -> str:
    """One request to the local Ollama API (no tools: the facts are in the prompt)."""
    import requests  # noqa: PLC0415

    body = {"model": model, "stream": False, "keep_alive": OLLAMA_KEEP_ALIVE,
            "options": {"temperature": 0.2},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
    if json_reply:
        body["format"] = "json"
    resp = requests.post(f"{ollama_url()}/api/chat", json=body, timeout=OLLAMA_TIMEOUT_S)
    resp.raise_for_status()
    text = (resp.json().get("message") or {}).get("content", "")
    if not text.strip():
        raise RuntimeError("Ollama returned no text")
    return text


def warm_up_ollama() -> float | None:
    """Load OLLAMA_MODEL into memory now (an empty prompt generates nothing), so the
    first real call doesn't pay the load time. Returns the seconds it took, or None
    if no model is set or Ollama can't be reached (logged, never raises)."""
    model = ollama_model()
    if not model:
        return None
    import requests  # noqa: PLC0415

    start = time.perf_counter()
    try:
        resp = requests.post(f"{ollama_url()}/api/generate",
                             json={"model": model, "prompt": "", "keep_alive": OLLAMA_KEEP_ALIVE},
                             timeout=OLLAMA_TIMEOUT_S)
        resp.raise_for_status()
    except Exception as e:  # noqa: BLE001 - the demo goes on; calls fall back as usual
        log.warning("Ollama warm-up for %s failed: %s", model, str(e)[:200])
        return None
    return time.perf_counter() - start


def ollama_for_investigate() -> bool:
    """OLLAMA_FOR_INVESTIGATE (default false): let investigate() use Ollama after Gemini.
    Off by default: a small local model can misread the signals, and the offline
    template is accurate and instant. ask() uses Ollama either way."""
    return (os.getenv("OLLAMA_FOR_INVESTIGATE") or "").strip().lower() in ("1", "true", "yes", "on")


def investigate_providers() -> tuple:
    return PROVIDERS if ollama_for_investigate() else CLOUD


def llm_configured() -> bool:
    """Whether investigate() has any model to call (with the Ollama setting)."""
    return bool(groq_key() or api_key() or (ollama_for_investigate() and ollama_model()))


def _call_llm(system: str, prompt: str, evidence: list, fns: list | None = None,
              check=lambda text: text, providers=PROVIDERS, json_reply: bool = False,
              timeout_ms: int = REQUEST_TIMEOUT_MS, retry: bool = True):
    """Ask the LLM chain; returns (check(reply), model label), e.g. (dict, "gemini-3.6-flash").

    groq: GROQ_MODEL, once (no tools, timeout_ms).
    gemini: LLM_MODEL, then each LLM_FALLBACK_MODEL, recording every tool call into
    evidence; each model gets one retry after RETRY_DELAY_S on 503/429 (retry=False:
    straight on to the next model). timeout_ms applies to each Gemini request.
    ollama: OLLAMA_MODEL on the local API, once, no tools.
    check validates the reply (e.g. JSON + number guard) and raises if it is bad;
    a bad reply moves on to the next model, like an error. Raises the last error
    if everything fails, so the caller can switch to the offline template.
    """
    targets = [("groq", groq_model())] if "groq" in providers and groq_key() else []
    targets += [("gemini", m) for m in gemini_models() if "gemini" in providers and api_key()]
    if "ollama" in providers and ollama_model():
        targets.append(("ollama", ollama_model()))
    if not targets:
        raise RuntimeError("no LLM configured (GROQ_API_KEY, LLM_API_KEY or OLLAMA_MODEL)")
    base = list(evidence)
    last: Exception | None = None
    for provider, model in targets:
        label = model if provider == "gemini" else f"{provider}:{model}"
        for attempt in (1, 2):
            evidence[:] = base  # drop tool calls from a failed attempt
            try:
                if provider == "groq":
                    text = _groq_generate(model, system, prompt, json_reply, timeout_ms=timeout_ms)
                elif provider == "gemini":
                    text = _generate(model, system, prompt, _recording(evidence, fns), timeout_ms=timeout_ms)
                else:
                    text = _ollama_generate(model, system, prompt, json_reply)
            except Exception as e:  # noqa: BLE001 - any failure moves us down the chain
                last = e
                log.warning("LLM %s attempt %d failed: %s", label, attempt, str(e)[:200])
                if provider == "gemini" and retry and attempt == 1 and _retryable(e):
                    _sleep(RETRY_DELAY_S)
                    continue
                break
            try:
                return check(text), label
            except ValueError as e:  # bad JSON, missing fields, invented number
                last = e
                log.warning("LLM %s gave an unusable reply: %s", label, str(e)[:200])
                break
    evidence[:] = base
    raise last


def _recording(evidence: list, fns: list | None = None) -> list:
    """The agent tools (or fns), wrapped so each call the LLM makes is kept as evidence."""
    def wrap(fn):
        def recorded(*args, **kwargs):
            result = fn(*args, **kwargs)
            evidence.append({"tool": fn.__name__, "args": kwargs or list(args), "result": result})
            return result
        recorded.__name__, recorded.__doc__ = fn.__name__, fn.__doc__
        recorded.__wrapped__ = fn  # keeps the signature, so the SDK can build the schema
        return recorded
    return [wrap(fn) for fn in (tools.TOOLS if fns is None else fns)]


# ---------------------------------------------------------------- number guard

_NUM = re.compile(r"\d+(?:\.\d+)?")


def _numbers(text: str) -> set[str]:
    return set(_NUM.findall(re.sub(r"(?<=\d),(?=\d{3})", "", text)))


def _allowed_numbers(evidence: list) -> set[str]:
    """Every number in the evidence, plus rounded forms and percentages of fractions."""
    allowed = set()
    for n in _numbers(json.dumps(evidence)):
        x = float(n)
        allowed |= {n, str(round(x)), str(int(x)), f"{x:g}"}
        if x <= 1:
            allowed.add(f"{x * 100:g}")
    return allowed


def unsupported_numbers(text: str, evidence: list) -> set[str]:
    """Numbers in text that no tool result contains (empty set = OK)."""
    return _numbers(text) - _allowed_numbers(evidence)


def _pick(d: dict, fields) -> dict:
    return {k: d[k] for k in fields if k in d}


def _compact_result(tool: str, r):
    """The part of one tool result the model needs; errors and unknown tools pass through."""
    if not isinstance(r, dict) or "error" in r:
        return r
    if tool == "get_truck":
        return _pick(r, TRUCK_PROMPT_FIELDS)
    if tool == "check_network":
        return {"suburb": r.get("suburb"), "network": r.get("network"),
                "current_outages": [_pick(o, OUTAGE_PROMPT_FIELDS) for o in r.get("current_outages", [])],
                "planned_outages": [_pick(o, OUTAGE_PROMPT_FIELDS) for o in r.get("planned_outages", [])],
                "planner_gaps": [_pick(g, ("truck_id", "start", "end", "duration_min"))
                                 for g in r.get("planner_gaps", [])]}
    if tool == "verify_driver":
        return _pick(r, ("circle_suburb", "result"))
    if tool == "nearest_depot":
        return _pick(r, ("name", "distance_km", "drive_minutes"))
    if tool == "get_incidents":
        return {"incidents": [_pick(i, INCIDENT_PROMPT_FIELDS) for i in r.get("incidents", [])]}
    if tool == "get_precool_warnings":
        return {"warnings": [_pick(w, WARNING_PROMPT_FIELDS) for w in r.get("warnings", [])]}
    return r


def facts_json(evidence: list) -> str:
    """Evidence for a prompt: one compact line per tool call."""
    return "\n".join(json.dumps({"tool": e["tool"], "args": e["args"],
                                 "result": _compact_result(e["tool"], e["result"])},
                                separators=(",", ":")) for e in evidence)


def _parse_json(text: str) -> dict:
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise ValueError("LLM reply has no JSON object")
    return json.loads(match.group(0))


# ---------------------------------------------------------------- investigate

def time_band(minutes_left) -> int:
    """0 = more than 60 min (or can't spoil), 1 = 30-60 min, 2 = under 30 min."""
    if minutes_left is None:
        return 0
    return sum(minutes_left < b for b in TIME_BANDS)


def cache_key(truck: dict) -> tuple:
    return truck.get("cause"), truck.get("tier"), time_band(truck.get("worst_case_minutes_left"))


def prefetch(truck_id: str, truck: dict) -> list[dict]:
    """Evidence for the fast path: get_truck plus the checks every investigation needs.
    Tools never raise; a failed check is an {"error": ...} result the LLM reports as unavailable."""
    calls = [("check_network", {"suburb": truck.get("suburb"), "state": truck.get("state"),
                                "postcode": truck.get("postcode")}),
             ("verify_driver", {"truck_id": truck_id}),
             ("nearest_depot", {"truck_id": truck_id})]
    return ([{"tool": "get_truck", "args": {"truck_id": truck_id}, "result": truck}]
            + [{"tool": name, "args": args, "result": getattr(tools, name)(**args)} for name, args in calls])


def _llm_investigation(truck_id: str, truck: dict) -> dict:
    evidence = prefetch(truck_id, truck)
    prompt = INVESTIGATE_PROMPT.format(truck_id=truck_id, facts=facts_json(evidence),
                                       cause=truck.get("cause"), tier=truck.get("tier"),
                                       default_action=truck.get("default_action", ""))
    extra = [f for f in tools.TOOLS if f.__name__ not in PREFETCHED]

    def check(text: str) -> dict:
        reply = _parse_json(text)
        explanation = str(reply.get("explanation", "")).strip()
        action = str(reply.get("recommended_action", "")).strip()
        if not explanation or not action:
            raise ValueError("LLM reply is missing explanation or recommended_action")
        bad = unsupported_numbers(f"{explanation} {action}", evidence) - BAND_WORDS
        if bad:
            raise ValueError(f"LLM used numbers not in any tool result: {sorted(bad)}")
        if "quarantin" in action.lower() and truck.get("tier") != 0:
            raise ValueError("LLM recommended quarantine for a truck that is not tier 0")
        confidence = str(reply.get("confidence", "")).lower()
        return {"explanation": explanation, "recommended_action": action,
                "confidence": confidence if confidence in CONFIDENCE else "medium"}

    reply, model = _call_llm(SYSTEM_PROMPT, prompt, evidence, extra, check=check, json_reply=True,
                             providers=investigate_providers())
    return {"truck_id": truck_id, "cause": truck.get("cause"), **reply,
            "evidence": evidence, "mode": "llm", "model": model}


# ---------------------------------------------------------------- offline template

CAUSE_TEXT = {
    "tracker_fault": "the tracker has probably failed: the driver's phone is still on route and the network is healthy",
    "patchy_coverage": "this looks like patchy coverage: the driver's phone is on route but the network there is not fully healthy",
    "off_route": "the truck looks off route: the driver's phone is outside the planned route area",
    "suspicious": "this is suspicious: the tracker and the driver's phone are both silent while the network is healthy",
    "no_coverage": "this is most likely no coverage: there is a network outage where the truck was last seen",
    "expected_gap": "this is an expected gap: the truck is inside a planned outage the planner flagged, and it was pre-cooled",
}
BAND_TEXT = ("more than 60 minutes", "under 60 minutes", "under 30 minutes")


def offline_investigation(truck_id: str, truck: dict, reason: str) -> dict:
    """Rule-based explanation from the truck's own fields, so the demo never breaks."""
    cause = truck.get("cause")
    s = truck.get("signals") or {}
    left = truck.get("worst_case_minutes_left")
    if "error" in truck:
        explanation = f"Offline mode: no data for {truck_id} ({truck['error']})."
    elif not cause:
        explanation = f"Offline mode: {truck_id}'s tracker is online, so there is nothing to investigate."
    else:
        safe = ("the load can't pass its limit at this outside temperature" if left is None
                else f"worst-case time before the load passes its limit is {BAND_TEXT[time_band(left)]}")
        explanation = (f"Offline mode: {truck_id}'s tracker is dark near {truck.get('suburb', 'its last position')}, "
                       f"and {CAUSE_TEXT.get(cause, cause)}. Signals: phone {s.get('driver_phone', 'unknown')}, "
                       f"network {s.get('network', 'unknown')}; {safe}.")
        if truck.get("rank_reason"):
            explanation += f" Priority: {truck['rank_reason']}."
    return {"truck_id": truck_id, "cause": cause, "explanation": explanation,
            "recommended_action": truck.get("default_action") or "No action needed",
            "confidence": "medium" if cause else "high",
            "evidence": [{"tool": "get_truck", "args": {"truck_id": truck_id}, "result": truck}],
            "mode": "offline", "offline_reason": reason}


# ---------------------------------------------------------------- investigate

def investigate(truck_id: str, use_llm: bool = True, now: datetime | None = None) -> dict:
    """Explain one truck's incident and recommend an action (for a human to approve).

    Sent to the LLM only when cause, tier or time band changed since the last
    investigation; otherwise the last explanation is returned with fresh numbers.
    No key, use_llm=False, or any LLM failure (after retries and the fallback
    model) gives the offline template instead. An offline result is kept for
    OFFLINE_RETRY_S before the LLM is tried again for that truck.
    Each new decision (not a kept one) is appended to data/decision_log.jsonl (C7),
    stamped with now (e.g. the simulation clock; default: the real time).
    """
    truck = tools.get_truck(truck_id)
    if "error" in truck or not truck.get("cause"):
        return dict(offline_investigation(truck_id, truck, "nothing to investigate"), cached=False)
    key = cache_key(truck)
    cached = _cache.get(truck_id)
    keep = False
    if cached and cached["key"] == key:
        was_llm = cached["result"]["mode"] == "llm"
        recent = time.monotonic() - cached["at"] < OFFLINE_RETRY_S
        keep = was_llm or not use_llm or recent
    if keep and cached["result"]["mode"] == "offline":
        # instant to rebuild, so the priority line follows the current ranking
        result = dict(offline_investigation(truck_id, truck, cached["result"]["offline_reason"]), cached=True)
    elif keep:
        result = dict(cached["result"], cached=True)
    else:
        if not use_llm:
            result = offline_investigation(truck_id, truck, "LLM turned off (--no-llm)")
        elif not llm_configured():
            result = offline_investigation(
                truck_id, truck, "no LLM configured for investigate (GROQ_API_KEY, LLM_API_KEY, or "
                                 "OLLAMA_MODEL with OLLAMA_FOR_INVESTIGATE=true)")
        else:
            try:
                result = _llm_investigation(truck_id, truck)
            except Exception as e:  # noqa: BLE001 - 429, 503, bad reply, invented number...
                log.warning("Investigation of %s fell back to offline mode: %s", truck_id, str(e)[:200])
                result = offline_investigation(truck_id, truck, f"{type(e).__name__}: {str(e)[:200]}")
        result = dict(result, cached=False)
        decision = (result["recommended_action"], result["explanation"])
        repeat = cached and cached["key"] == key and cached["decision"] == decision
        if not repeat:  # e.g. an offline retry that changed nothing isn't logged again
            _log_decision(result, truck, now)
        _cache[truck_id] = {"key": key, "result": result, "at": time.monotonic(), "decision": decision}
    result.update({f: truck.get(f) for f in LIVE_FIELDS if f in truck})  # countdown stays live
    return result


def _log_decision(result: dict, truck: dict, now: datetime | None = None) -> None:
    """Append the new decision to the C7 log; a log write failure never breaks the agent."""
    try:
        decision_log.append(decision_log.entry(result, truck, now))
    except OSError as e:
        log.warning("Could not write decision log: %s", e)


def clear_cache():
    _cache.clear()


# ---------------------------------------------------------------- chat

ASK_FACTS_PROMPT = """An operator asks: {question}

Facts from the tools (tool name, arguments and result):
{facts}

Answer in at most 4 short sentences, using only these facts."""


def offline_answer(question: str, reason: str) -> str:
    """Rule-based chat answer: the asked-about truck if one is named, else the top incidents."""
    named = re.findall(r"\bT\d{2}\b", question.upper())
    if named:
        return " ".join(offline_investigation(t, tools.get_truck(t), reason)["explanation"]
                        for t in dict.fromkeys(named))
    data = tools.get_incidents()
    if "error" in data:
        return f"Offline mode: {data['error']}."
    top = [f"{i.get('rank_reason') or '#' + str(i['rank']) + ' ' + i['truck_id']} ({i['cause']}). "
           f"Action: {i['default_action']}." for i in data["incidents"][:3]]
    return "Offline mode: the agent can't reach the LLM. Top incidents: " + " ".join(top)


def chat_provider() -> str:
    """LLM_CHAT_PROVIDER: "ollama" (default, local) or "groq" / "gemini" (the cloud chain:
    Groq, then the Gemini models)."""
    value = (os.getenv("LLM_CHAT_PROVIDER") or "").strip().lower() or DEFAULT_CHAT_PROVIDER
    if value not in PROVIDERS:
        log.warning("Unknown LLM_CHAT_PROVIDER %r, using %s", value, DEFAULT_CHAT_PROVIDER)
        return DEFAULT_CHAT_PROVIDER
    return value


def ollama_for_chat() -> bool:
    """OLLAMA_FOR_CHAT (default false): with the cloud chain, try Ollama after the
    Groq and Gemini models. Off by default: a slow local model would keep the operator
    waiting, and the offline answer is instant."""
    return (os.getenv("OLLAMA_FOR_CHAT") or "").strip().lower() in ("1", "true", "yes", "on")


def chat_facts(question: str) -> list[dict]:
    """Evidence for a chat answer, gathered up front (no tools): the incident list with
    rank reasons, the pre-cool warnings and every truck the question names."""
    calls = [("get_incidents", {}), ("get_precool_warnings", {})]
    calls += [("get_truck", {"truck_id": t}) for t in dict.fromkeys(re.findall(r"\bT\d{2}\b", question.upper()))]
    return [{"tool": name, "args": args, "result": getattr(tools, name)(**args)} for name, args in calls]


def ask(question: str, use_llm: bool = True) -> str:
    """Answer an ops question for the dashboard chat, fast.

    The facts are gathered first (chat_facts) and sent in ONE request, no tools.
    LLM_CHAT_PROVIDER=groq or gemini: Groq, then each Gemini model, once each,
    CHAT_TIMEOUT_MS each, no same-model retry (429 or timeout -> next model), then
    Ollama only if OLLAMA_FOR_CHAT, then the offline answer. LLM_CHAT_PROVIDER=ollama (default):
    Ollama, then the offline answer. use_llm=False or nothing configured: offline.
    """
    if not use_llm:
        return offline_answer(question, "LLM off")
    if chat_provider() in CLOUD:
        providers = PROVIDERS if ollama_for_chat() else CLOUD
    else:
        providers = ("ollama",)
    evidence = chat_facts(question)
    prompt = ASK_FACTS_PROMPT.format(question=question, facts=facts_json(evidence))

    def check(text: str) -> str:
        bad = unsupported_numbers(text, evidence + [{"question": question}])
        if bad:
            raise ValueError(f"LLM used numbers not in any tool result: {sorted(bad)}")
        return text.strip()
    try:
        return _call_llm(SYSTEM_PROMPT, prompt, evidence, fns=[], check=check, providers=providers,
                         timeout_ms=CHAT_TIMEOUT_MS, retry=False)[0]
    except Exception as e:  # noqa: BLE001 - not configured, quota, timeout, bad reply...
        log.warning("Chat answer fell back to offline mode: %s", str(e)[:200])
        return offline_answer(question, str(e))
