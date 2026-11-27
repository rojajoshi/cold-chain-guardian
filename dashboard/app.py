"""Ops dashboard: KPIs, map, ranked incidents with countdowns, pre-cool warnings.

Run: python -m streamlit run dashboard/app.py
Reads data/incidents.json (written by `python -m core.ranker`) and refreshes
itself every few seconds. If that file doesn't exist yet it shows
data/sample_incidents.json with a warning.
"""
import json
import math
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

DATA = Path(__file__).resolve().parent.parent / "data"
REFRESH_SECONDS = 5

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
.block-container {padding-top: 2.6rem;}
.hero {background:linear-gradient(110deg,#2F5BD3 0%,#3B82F6 55%,#14B8A6 100%);
       border-radius:16px; padding:22px 26px; color:#FFFFFF; margin-bottom:14px;
       display:flex; justify-content:space-between; align-items:center;}
.hero-title {font-size:1.7rem; font-weight:700;}
.hero-tag {opacity:0.85; font-size:0.9rem; margin-top:4px;}
.pill {background:rgba(255,255,255,0.18); border:1px solid rgba(255,255,255,0.35);
       border-radius:999px; padding:6px 14px; font-size:0.85rem; font-weight:600; white-space:nowrap;}
.dot {display:inline-block; width:8px; height:8px; border-radius:50%; background:#4ADE80;
      margin-right:6px; box-shadow:0 0 6px #4ADE80;}
.card {background:#FFFFFF; border:1px solid #E6EAF2; border-radius:12px;
       padding:14px 16px; margin-bottom:10px;}
.kpi-row {display:flex; justify-content:space-between; align-items:center;}
.kpi-icon {font-size:1.6rem;}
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


def sim_clock(data: dict, incidents: list[dict]) -> str:
    """Simulation time from the incidents, else when the file was written."""
    stamp = next((i["timestamp"] for i in incidents if i.get("timestamp")), data.get("generated_at", ""))
    try:
        return datetime.fromisoformat(stamp).strftime("%d %b %H:%M")
    except (TypeError, ValueError):
        return "-"


def header(data: dict, incidents: list[dict]):
    st.markdown(f"""
<div class="hero">
  <div><div class="hero-title">🧊 Cold-Chain Guardian</div>
       <div class="hero-tag">Live fleet view · powered by Telstra network APIs</div></div>
  <div class="pill"><span class="dot"></span>LIVE · sim time {sim_clock(data, incidents)}</div>
</div>""", unsafe_allow_html=True)


def kpi(col, icon: str, label: str, value: str, accent: str):
    col.markdown(f'<div class="card" style="border-top:4px solid {accent}"><div class="kpi-row"><div>'
                 f'<div class="kpi-label">{label}</div><div class="kpi-value">{value}</div></div>'
                 f'<div class="kpi-icon">{icon}</div></div></div>', unsafe_allow_html=True)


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


@st.fragment(run_every=REFRESH_SECONDS)
def dashboard():
    """Re-runs every REFRESH_SECONDS, so the page follows the simulator by itself."""
    data, is_sample = load_incidents()
    incidents = data.get("incidents", [])
    warnings = data.get("planned_outage_warnings", [])

    header(data, incidents)
    if is_sample:
        st.warning("Showing SAMPLE data: run `python -m core.ranker` to write data/incidents.json.")

    # KPI row
    c1, c2, c3, c4 = st.columns(4)
    top = incidents[0] if incidents else None
    kpi(c1, "🚚", "Trucks dark", str(len(incidents)), "#64748B")
    kpi(c2, "⚠️", "Top priority",
        f"{top['truck_id']} · {status_of(top)[0].title()}" if top else "None",
        status_of(top)[1] if top else "#14B8A6")
    kpi(c3, "💰", "Value at risk", f"${sum(i.get('load_value_aud', 0) for i in incidents):,}", "#F97316")
    kpi(c4, "🛡️", "Loads protected", f"${data.get('dollars_saved_aud', 0):,}", "#14B8A6")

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


def main():
    st.set_page_config(page_title="Cold-Chain Guardian", page_icon="🧊", layout="wide")
    st.markdown(CSS, unsafe_allow_html=True)
    dashboard()


main()
