"""What changed on the dashboard, for the demo: tile deltas.

Plain functions (no Streamlit calls) so they can be tested; app.py keeps the
state in st.session_state and shows the results. Nothing here knows about a
particular truck, cause or amount: everything comes from the live data.
"""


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

