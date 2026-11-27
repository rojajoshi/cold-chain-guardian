"""Spoilage + security risk.

Worst-case time to unsafe (Newton cooling):
  t_unsafe = -(1/k) * ln((T_out - T_max) / (T_out - T_last))
spoilage risk = p_fail * load value * urgency,  urgency = min(1, H / worst-case time left)
security risk = p_loss * load value
score = spoilage + security
Edge cases: T_last >= T_max -> already unsafe; T_out <= T_max -> time left = inf.

Input to score_truck() is one C2 object (C1 truck state + cause + signals).
Output is the same object plus the C3 risk fields.
"""
import math

# cause -> (p_fail, p_loss). Starting assumptions, not learned values.
RISK_TABLE = {
    "no_coverage":     (0.05, 0.0),
    "expected_gap":    (0.03, 0.0),
    "patchy_coverage": (0.05, 0.0),
    "tracker_fault":   (0.30, 0.0),
    "off_route":       (0.30, 0.30),
    "suspicious":      (0.60, 0.50),
}

H_MIN = 120  # response window, minutes

TIER0_ACTION = "Check load, quarantine if over limit"
CAUSE_ACTIONS = {
    "suspicious":      "Escalate to ops + security",
    "off_route":       "Call driver now, prepare reroute to nearest depot",
    "tracker_fault":   "Call driver to check tracker and fridge display",
    "patchy_coverage": "Message driver to confirm fridge temp, wait for reconnect",
    "no_coverage":     "Wait, escalate if outage outlasts worst-case safe time",
    "expected_gap":    "No alarm, watch for reconnect at end of window",
}


def worst_case_minutes_left(t_last: float, t_out: float, t_max: float, k: float, minutes_since: float) -> float:
    """Minutes until the load passes t_max if the fridge has failed.

    k is the warming rate per minute and must be > 0. The result can be
    negative (more time has passed than the load could last); callers treat
    <= 0 as already unsafe.
    """
    if k <= 0:
        raise ValueError(f"k must be > 0, got {k}")
    if t_last >= t_max:
        return 0.0
    if t_out <= t_max:
        return math.inf
    t_unsafe = -(1 / k) * math.log((t_out - t_max) / (t_out - t_last))
    return t_unsafe - minutes_since


def urgency(time_left: float) -> float:
    """0 when the load can't spoil, 1 when it could spoil within H_MIN."""
    if time_left == math.inf:
        return 0.0
    if time_left <= 0:
        return 1.0
    return min(1.0, H_MIN / time_left)


def tier(truck: dict, time_left: float) -> int:
    """0 = already unsafe, 1 = suspicious, 2 = everything else."""
    if truck["last_temp_c"] >= truck["t_max_c"] or time_left <= 0:
        return 0
    if truck["cause"] == "suspicious":
        return 1
    return 2


def default_action(cause: str, time_left: float) -> str:
    """Tier 0 (time left <= 0) first, then the per-cause action."""
    if time_left <= 0:
        return TIER0_ACTION
    # TODO: reroute override. If time left < expected time to fix, return
    # "Reroute to nearest depot now". Not implemented: the plan doesn't define
    # "expected time to fix" yet.
    return CAUSE_ACTIONS[cause]


def score_truck(truck: dict) -> dict:
    """Add p_fail, p_loss, worst_case_minutes_left, risks, score, tier and default_action."""
    p_fail, p_loss = RISK_TABLE[truck["cause"]]
    left = worst_case_minutes_left(truck["last_temp_c"], truck["t_out_c"], truck["t_max_c"],
                                   truck["k"], truck["minutes_since_last_reading"])
    value = truck["load_value_aud"]
    spoil = p_fail * value * urgency(left)
    sec = p_loss * value
    return {**truck,
            "p_fail": p_fail, "p_loss": p_loss,
            "worst_case_minutes_left": None if left == math.inf else round(max(left, 0), 1),
            "spoilage_risk_aud": round(spoil), "security_risk_aud": round(sec),
            "score": round(spoil + sec), "tier": tier(truck, left),
            "default_action": default_action(truck["cause"], left)}
