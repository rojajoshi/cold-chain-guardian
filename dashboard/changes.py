"""What changed on the dashboard, for the demo: tile deltas and approval toasts.

Plain functions (no Streamlit calls) so they can be tested; app.py keeps the
state in st.session_state and shows the results. Nothing here knows about a
particular truck, cause or amount: everything comes from the live data.
"""
from agent import decision_log, savings


def money(aud: float) -> str:
    """$ in the tiles' style: $42k, or $500 under a thousand."""
    aud = abs(aud)
    return f"${aud / 1000:,.0f}k" if aud >= 1000 else f"${aud:,.0f}"


# ---------------------------------------------------------------- tile deltas

def tile_deltas(values: dict[str, float], prev: dict[str, float], last: dict[str, float]) -> dict[str, float]:
    """Each tile's last change: label -> new minus old.

    values: this refresh's raw tile values. prev: the values last seen (updated in
    place). last: each tile's last change (updated in place and returned); a
    change stays until that tile changes again. The first values seen are not a
    change.
    """
    for label, value in values.items():
        if label in prev and value != prev[label]:
            last[label] = value - prev[label]
        prev[label] = value
    return last


def delta_text(change: float, is_money: bool) -> str:
    """"+$42k", "-1"; "" for no change."""
    if not change:
        return ""
    sign = "+" if change > 0 else "-"
    return sign + (money(change) if is_money else f"{abs(change):,.0f}")


def delta_is_good(change: float, up_is_good: bool) -> bool:
    return (change > 0) == up_is_good


# ---------------------------------------------------------------- approvals

def short_action(action: str) -> str:
    """The first clause of an action: "Call driver now, prepare reroute..." -> "Call driver now"."""
    for sep in (",", ";", " - ", ":"):
        action = action.split(sep)[0]
    return action.strip().rstrip(".")


def approval_message(truck_id: str, action: str, approved: bool, saved_before: int, saved_after: int) -> str:
    name = short_action(action)
    if not approved:
        return f"{truck_id} {name} rejected"
    diff = saved_after - saved_before
    gained = f": +{money(diff)} protected" if diff > 0 else ""
    return f"✅ {truck_id} {name} approved{gained}"


def saved_now(data: dict) -> int:
    """Simulated $ saved for the incidents on screen and the decision log as it is now.

    Only the difference before / after a click is used, so the same inputs go in
    both times (the ranker's own figure also knows which loads were pre-cooled).
    """
    return savings.dollars_saved(data.get("incidents", []), data.get("planned_outage_warnings", []))


def record(truck_id: str, approved: bool, data: dict, now=None) -> str:
    """Record the operator's Approve / Reject for truck_id; returns the toast text.

    Raises ValueError (from decision_log) if the truck has no current decision.
    """
    action = decision_log.latest_decisions().get(truck_id, {}).get("action", "action")
    before = saved_now(data)
    decision_log.record_approval(truck_id, approved, now=now)
    return approval_message(truck_id, action, approved, before, saved_now(data))
