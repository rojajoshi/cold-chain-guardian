"""Network Detective agent: reads the ranked incident list, picks actions,
explains them in plain English, answers ops questions. Never invents API results.

investigate(truck_id) -> {truck_id, cause, explanation, recommended_action,
                          confidence, evidence, ...}
ask(question) -> answer (dashboard chat)

LLM: Google Gemini via google-genai (LLM_API_KEY, LLM_MODEL in .env). The model
calls the functions in agent/tools.py; every tool result it used is returned as
evidence, and an answer quoting a number that isn't in that evidence is rejected.

Re-investigation rule (keeps us inside free-tier rate limits): a truck is sent
to the LLM again only when its cause or tier changes, or its worst-case time
left crosses 60 or 30 min. Otherwise the last explanation is kept, and only the
countdown numbers (time left, $ at risk) are refreshed from the risk model.
ask() always calls the LLM.
"""
import json
import os
import re

from dotenv import load_dotenv

from agent import tools

load_dotenv()

DEFAULT_MODEL = "gemini-3.8-flash"
MAX_TOOL_CALLS = 6
TIME_BANDS = (60, 30)  # re-investigate when time left crosses these (minutes)
BAND_WORDS = {str(b) for b in TIME_BANDS}  # "under 30 minutes" is allowed in explanations
CONFIDENCE = ("high", "medium", "low")
LIVE_FIELDS = ("worst_case_minutes_left", "spoilage_risk_aud", "security_risk_aud", "score",
               "rank", "minutes_since_last_reading")

SYSTEM_PROMPT = """You are Network Detective, an ops assistant for a refrigerated truck fleet
(vaccines, insulin, seafood, dairy). When a truck's IoT tracker goes dark you explain the
most likely cause from three signals: the tracker, the driver's phone (Telstra Location
Verification) and the network at the truck's suburb (Telstra Network Availability).

Rules:
- Use the tools to get facts. Only use numbers that appear in tool results, quoted exactly
  as given (minutes stay minutes, dollars as given). Never estimate or invent a number.
- In an investigation's explanation and action, don't quote the time left or the $ at risk
  (worst_case_minutes_left, spoilage_risk_aud, security_risk_aud, score): the dashboard
  shows them as a live countdown. If urgency matters, use a band: "more than 60 minutes",
  "under 60 minutes" or "under 30 minutes".
- If a tool returns an error, say that check was unavailable; don't guess its result.
- Actions are recommendations for a human operator to approve, never done automatically.
- Be brief and plain: no jargon, no markdown headings."""

INVESTIGATE_PROMPT = """Investigate truck {truck_id}. Its current record (from get_truck):
{truck}

Call more tools if they help (for example nearest_depot for off_route or tier 0, check_network
to confirm an outage). Then reply with only a JSON object:
{{"explanation": "2-3 plain sentences: what the signals show and the likely cause",
  "recommended_action": "one short action for the operator to approve",
  "confidence": "high" | "medium" | "low"}}"""

_cache: dict = {}  # truck_id -> {"key": (cause, tier, band), "result": dict}


# ---------------------------------------------------------------- LLM call

def api_key() -> str | None:
    return (os.getenv("LLM_API_KEY") or "").strip() or None


def model_name() -> str:
    return (os.getenv("LLM_MODEL") or "").strip() or DEFAULT_MODEL


def _call_llm(system: str, prompt: str, fns: list) -> str:
    """One Gemini request with automatic function calling over fns. Returns the reply text.

    Raises on anything that goes wrong (no key, 429, network, empty reply).
    """
    from google import genai  # noqa: PLC0415 - only needed when the LLM is used
    from google.genai import types  # noqa: PLC0415

    key = api_key()
    if not key:
        raise RuntimeError("LLM_API_KEY is not set")
    client = genai.Client(api_key=key)
    resp = client.models.generate_content(
        model=model_name(), contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=system, tools=fns, temperature=0.2,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(
                maximum_remote_calls=MAX_TOOL_CALLS)))
    if not resp.text:
        raise RuntimeError("LLM returned no text")
    return resp.text


def _recording(evidence: list) -> list:
    """The agent tools, wrapped so each call the LLM makes is kept as evidence."""
    def wrap(fn):
        def recorded(*args, **kwargs):
            result = fn(*args, **kwargs)
            evidence.append({"tool": fn.__name__, "args": kwargs or list(args), "result": result})
            return result
        recorded.__name__, recorded.__doc__ = fn.__name__, fn.__doc__
        recorded.__wrapped__ = fn  # keeps the signature, so the SDK can build the schema
        return recorded
    return [wrap(fn) for fn in tools.TOOLS]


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


def _llm_investigation(truck_id: str, truck: dict) -> dict:
    evidence = [{"tool": "get_truck", "args": {"truck_id": truck_id}, "result": truck}]
    prompt = INVESTIGATE_PROMPT.format(truck_id=truck_id, truck=json.dumps(truck))
    reply = _parse_json(_call_llm(SYSTEM_PROMPT, prompt, _recording(evidence)))
    explanation = str(reply.get("explanation", "")).strip()
    action = str(reply.get("recommended_action", "")).strip()
    if not explanation or not action:
        raise ValueError("LLM reply is missing explanation or recommended_action")
    bad = unsupported_numbers(f"{explanation} {action}", evidence) - BAND_WORDS
    if bad:
        raise ValueError(f"LLM used numbers not in any tool result: {sorted(bad)}")
    confidence = str(reply.get("confidence", "")).lower()
    return {"truck_id": truck_id, "cause": truck.get("cause"), "explanation": explanation,
            "recommended_action": action,
            "confidence": confidence if confidence in CONFIDENCE else "medium",
            "evidence": evidence, "mode": "llm"}


def investigate(truck_id: str) -> dict:
    """Explain one truck's incident and recommend an action (for a human to approve).

    Sent to the LLM only when cause, tier or time band changed since the last
    investigation; otherwise the last explanation is returned with fresh numbers.
    """
    truck = tools.get_truck(truck_id)
    if "error" in truck:
        raise LookupError(truck["error"])
    key = cache_key(truck)
    cached = _cache.get(truck_id)
    if cached and cached["key"] == key:
        result = dict(cached["result"], cached=True)
    else:
        result = dict(_llm_investigation(truck_id, truck), cached=False)
        _cache[truck_id] = {"key": key, "result": result}
    result.update({f: truck.get(f) for f in LIVE_FIELDS if f in truck})  # countdown stays live
    return result


def clear_cache():
    _cache.clear()


# ---------------------------------------------------------------- chat

ASK_PROMPT = """An operator asks: {question}

Use the tools to look up what you need (get_incidents is a good start), then answer in at
most 4 short sentences."""


def ask(question: str) -> str:
    """Answer an ops question for the dashboard chat. Always calls the LLM."""
    evidence: list = []
    answer = _call_llm(SYSTEM_PROMPT, ASK_PROMPT.format(question=question),
                       _recording(evidence)).strip()
    bad = unsupported_numbers(answer, evidence + [{"question": question}])
    if bad:
        raise ValueError(f"LLM used numbers not in any tool result: {sorted(bad)}")
    return answer
