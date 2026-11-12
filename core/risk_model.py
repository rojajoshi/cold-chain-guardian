"""Spoilage + security risk.

Worst-case time to unsafe (Newton cooling):
  t_unsafe = -(1/k) * ln((T_out - T_max) / (T_out - T_last))
spoilage risk = p_fail * load value * urgency,  urgency = min(1, H / worst-case time left)
security risk = p_loss * load value
score = spoilage + security
Edge cases: T_last >= T_max -> already unsafe; T_out <= T_max -> time left = inf.
"""
import math


def worst_case_minutes_left(t_last: float, t_out: float, t_max: float, k: float, minutes_since: float) -> float:
    if t_last >= t_max:
        return 0.0
    if t_out <= t_max:
        return math.inf
    t_unsafe = -(1 / k) * math.log((t_out - t_max) / (t_out - t_last))
    return t_unsafe - minutes_since
