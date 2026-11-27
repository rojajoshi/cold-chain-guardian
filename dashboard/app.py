"""Ops dashboard: KPIs, map, ranked incidents with countdowns, pre-cool warnings.

Run: python -m streamlit run dashboard/app.py
Reads data/incidents.json (written by `python -m core.ranker`).
If that file doesn't exist yet it shows data/sample_incidents.json with a warning.
"""
import json
import math
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

DATA = Path(__file__).resolve().parent.parent / "data"

# Status colour + label per cause. Tier 0 (already unsafe) overrides the cause.
STATUS = {
    "unsafe":          ("UNSAFE",          "#E5484D"),
    "suspicious":      ("SUSPICIOUS",      "#8B5CF6"),
    "off_route":       ("OFF ROUTE",       "#F97316"),
    "tracker_fault":   ("TRACKER FAULT",   "#EAB308"),
    "patchy_coverage": ("PATCHY COVERAGE", "#14B8A6"),
    "no_coverage":     ("NO COVERAGE",     "#14B8A6"),
    "expected_gap":    ("EXPECTED GAP",    "#14B8A6"),
}
PRECOOL_BLUE = "#3B6FE0"

CSS = """
<style>
.block-container {padding-top: 1.5rem;}
.card {background:#FFFFFF; border:1px solid #E6EAF2; border-radius:12px;
       padding:14px 16px; margin-bottom:10px;}
.kpi-label {color:#6B7280; font-size:0.8rem;}
.kpi-value {font-size:1.6rem; font-weight:700; color:#1F2937;}
.badge {display:inline-block; padding:2px 8px; border-radius:999px; font-size:0.7rem;
        font-weight:700; color:#FFFFFF;}
.muted {color:#6B7280; font-size:0.82rem;}
.timer {font-family:ui-monospace,Consolas,monospace; font-weight:700; font-size:1.05rem;}
</style>
"""


def load_incidents() -> tuple[dict, bool]:
    """(data, is_sample). Never swaps in the sample silently."""
    real = DATA / "incidents.json"
    if real.exists():
        return json.loads(real.read_text()), False
    return json.loads((DATA / "sample_incidents.json").read_text()), True


def status_of(incident: dict) -> tuple[str, str]:
    key = "unsafe" if incident.get("tier") == 0 else incident.get("cause", "")
    return STATUS.get(key, (str(key).upper(), "#6B7280"))


def fmt_minutes(minutes) -> str:
    """94.6 -> '1h 34m'; None/inf -> 'no limit'; <= 0 -> 'now'."""
    if minutes is None or (isinstance(minutes, float) and math.isinf(minutes)):
        return "no limit"
    if minutes <= 0:
        return "now"
    if minutes < 1:
        return "<1m"
    h, m = divmod(int(minutes), 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def kpi(col, label: str, value: str):
    col.markdown(f'<div class="card"><div class="kpi-label">{label}</div>'
                 f'<div class="kpi-value">{value}</div></div>', unsafe_allow_html=True)


def incident_card(i: dict):
    label, colour = status_of(i)
    st.markdown(f"""
<div class="card" style="border-left:5px solid {colour}">
  <div style="display:flex; justify-content:space-between; align-items:center">
    <b>#{i.get('rank', '-')} &nbsp;{i['truck_id']}</b>
    <span class="badge" style="background:{colour}">{label}</span>
  </div>
  <div class="muted">{i.get('load', '')} · ${i.get('load_value_aud', 0):,} · {i.get('suburb', '')}</div>
  <div style="margin-top:6px">Worst case unsafe in
    <span class="timer" style="color:{colour}">{fmt_minutes(i.get('worst_case_minutes_left'))}</span></div>
  <div class="muted">Dark {i.get('minutes_since_last_reading', '-')} min · last {i.get('last_temp_c', '-')} °C</div>
  <div style="margin-top:6px">→ {i.get('default_action', '')}</div>
</div>""", unsafe_allow_html=True)


def main():
    st.set_page_config(page_title="Cold-Chain Guardian", page_icon="🧊", layout="wide")
    st.markdown(CSS, unsafe_allow_html=True)

    data, is_sample = load_incidents()
    incidents = data.get("incidents", [])
    warnings = data.get("planned_outage_warnings", [])

    head, button = st.columns([5, 1], vertical_alignment="center")
    updated = data.get("generated_at", "")
    try:
        updated = datetime.fromisoformat(updated).strftime("%d %b %H:%M")
    except ValueError:
        pass
    head.markdown(f"## 🧊 Cold-Chain Guardian\n<span class='muted'>Updated {updated}</span>",
                  unsafe_allow_html=True)
    button.button("Refresh", use_container_width=True)
    if is_sample:
        st.warning("Showing SAMPLE data: run `python -m core.ranker` to write data/incidents.json.")

    # KPI row
    c1, c2, c3, c4 = st.columns(4)
    kpi(c1, "Trucks dark", str(len(incidents)))
    top = incidents[0] if incidents else None
    kpi(c2, "Top priority", f"{top['truck_id']} · {status_of(top)[0].title()}" if top else "None")
    kpi(c3, "Value at risk", f"${sum(i.get('load_value_aud', 0) for i in incidents):,}")
    kpi(c4, "Loads protected", f"${data.get('dollars_saved_aud', 0):,}")

    # Map + ranked list
    left, right = st.columns([3, 2])
    with left:
        st.markdown("#### Fleet map")
        points = [{"lat": i["lat"], "lng": i["lng"], "color": status_of(i)[1]}
                  for i in incidents if i.get("lat") is not None and i.get("lng") is not None]
        if points:
            st.map(pd.DataFrame(points), latitude="lat", longitude="lng",
                   color="color", size=1500, zoom=8, use_container_width=True)
        else:
            st.info("No truck positions in this data.")
    with right:
        st.markdown("#### Ranked incidents")
        if not incidents:
            st.success("No trucks are dark.")
        for i in incidents:
            incident_card(i)

    # Pre-cool warnings
    st.markdown("#### Planned outage warnings")
    if not warnings:
        st.markdown('<div class="card muted">No planned outages ahead on active routes.</div>',
                    unsafe_allow_html=True)
    for w in warnings:
        st.markdown(f"""
<div class="card" style="border-left:5px solid {PRECOOL_BLUE}">
  <span class="badge" style="background:{PRECOOL_BLUE}">PRE-COOL</span>
  &nbsp;<b>{w.get('truck_id', '')}</b> enters a planned outage in <b>{w.get('suburb', '')}</b>
  in {fmt_minutes(w.get('minutes_until_outage'))}, out of contact ~{fmt_minutes(w.get('outage_minutes'))}
  <div style="margin-top:6px">→ {w.get('action', '')}</div>
</div>""", unsafe_allow_html=True)


main()
