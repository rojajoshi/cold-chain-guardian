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

import altair as alt
import pandas as pd
import pydeck as pdk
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
.chip {display:inline-block; background:#F1F5F9; color:#334155; border-radius:999px;
       padding:2px 9px; font-size:0.74rem; margin:2px 4px 2px 0;}
.chip-bad {background:#FEF2F2; color:#B91C1C;}
.bar {height:6px; background:#EEF2F7; border-radius:999px; margin:4px 0 6px; overflow:hidden;}
.bar-fill {height:100%; border-radius:999px;}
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


# What each fused signal looks like on a chip: (text, is_bad)
SIGNAL_TEXT = {
    ("tracker", "dark"): ("📡 Tracker dark", True),
    ("tracker", "online"): ("📡 Tracker online", False),
    ("driver_phone", "on_route"): ("📱 Phone on route", False),
    ("driver_phone", "off_route"): ("📱 Phone off route", True),
    ("driver_phone", "unreachable"): ("📱 Phone unreachable", True),
    ("network", "healthy"): ("📶 Network healthy", False),
    ("network", "current_outage"): ("📶 Outage now", True),
    ("network", "planned_outage"): ("📶 Planned outage", False),
    ("network", "unknown"): ("📶 Network unknown", True),
}
RESPONSE_WINDOW_MIN = 120  # same 2 h window the risk model uses for urgency


def signal_chips(signals: dict) -> str:
    """The three signals fusion combined, as small chips (bad ones in red)."""
    chips = []
    for key in ("tracker", "driver_phone", "network"):
        if key not in signals:
            continue
        text, bad = SIGNAL_TEXT.get((key, signals[key]), (f"{key}: {signals[key]}", False))
        chips.append(f'<span class="chip{" chip-bad" if bad else ""}">{text}</span>')
    return "".join(chips)


def time_bar(minutes, colour: str) -> str:
    """Bar that is full at the 2 h response window or more, empty when time runs out."""
    if minutes is None or (isinstance(minutes, float) and math.isinf(minutes)):
        pct, colour = 100, "#CBD5E1"
    else:
        pct = max(0, min(100, minutes / RESPONSE_WINDOW_MIN * 100))
    return (f'<div class="bar"><div class="bar-fill" '
            f'style="width:{pct:.0f}%; background:{colour}"></div></div>')


def incident_card(i: dict):
    label, colour = status_of(i)
    minutes = i.get("worst_case_minutes_left")
    st.markdown(f"""
<div class="card" style="border-left:5px solid {colour}">
  <div style="display:flex; justify-content:space-between; align-items:center">
    <b>#{i.get('rank', '-')} &nbsp;{i['truck_id']}</b>
    <span class="badge" style="background:{colour}">{label}</span>
  </div>
  <div class="muted">{i.get('load', '')} · ${i.get('load_value_aud', 0):,} · {i.get('suburb', '')}</div>
  <div style="margin-top:6px">{signal_chips(i.get('signals', {}))}</div>
  <div style="margin-top:8px">Worst case unsafe in
    <span class="timer" style="color:{colour}">{fmt_minutes(minutes)}</span></div>
  {time_bar(minutes, colour)}
  <div class="muted">Dark {i.get('minutes_since_last_reading', '-')} min · last {i.get('last_temp_c', '-')} °C</div>
  <div style="margin-top:6px">→ {i.get('default_action', '')}</div>
</div>""", unsafe_allow_html=True)


def rgb(hex_colour: str, alpha: int = 255) -> list[int]:
    h = hex_colour.lstrip("#")
    return [int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), alpha]


@st.cache_data
def routes_and_depots() -> tuple[list[dict], list[dict]]:
    """Route lines (lng/lat paths) and depots, read once."""
    routes = [{"name": r["name"], "path": [[c["lng"], c["lat"]] for c in r["circles"]]}
              for r in json.loads((DATA / "routes.json").read_text())]
    depots = json.loads((DATA / "depots.json").read_text())
    return routes, depots


def fleet_map(incidents: list[dict]):
    """Routes as lines, depots as grey squares-ish dots, trucks as glowing status dots."""
    routes, depots = routes_and_depots()
    trucks = [{"truck_id": i["truck_id"], "lng": i["lng"], "lat": i["lat"],
               "status": status_of(i)[0].title(), "load": i.get("load", ""),
               "value": f"${i.get('load_value_aud', 0):,}",
               "left": fmt_minutes(i.get("worst_case_minutes_left")),
               "fill": rgb(status_of(i)[1]), "glow": rgb(status_of(i)[1], 70)}
              for i in incidents if i.get("lat") is not None and i.get("lng") is not None]
    layers = [
        pdk.Layer("PathLayer", routes, get_path="path", get_color=rgb(PRECOOL_BLUE, 120),
                  width_min_pixels=3, rounded=True),
        pdk.Layer("ScatterplotLayer", depots, get_position=["lng", "lat"],
                  get_fill_color=[100, 116, 139, 220], get_radius=700, radius_min_pixels=5),
        pdk.Layer("ScatterplotLayer", trucks, get_position=["lng", "lat"],
                  get_fill_color="glow", get_radius=4000, radius_min_pixels=14),
        pdk.Layer("ScatterplotLayer", trucks, get_position=["lng", "lat"], pickable=True,
                  get_fill_color="fill", get_line_color=[255, 255, 255], stroked=True,
                  line_width_min_pixels=2, get_radius=1400, radius_min_pixels=7),
    ]
    view = pdk.ViewState(latitude=-37.97, longitude=144.62, zoom=8.6)
    tooltip = {"html": "<b>{truck_id}</b> · {status}<br/>{load} · {value}<br/>Unsafe in {left}",
               "style": {"backgroundColor": "#1F2937", "color": "white", "fontSize": "12px"}}
    st.pydeck_chart(pdk.Deck(layers=layers, initial_view_state=view, tooltip=tooltip,
                             map_style=None), use_container_width=True, height=470)
    st.markdown('<span class="muted">— route &nbsp; ● depot &nbsp; ◉ dark truck (colour = status). '
                'Hover a truck for details.</span>', unsafe_allow_html=True)


def status_donut(incidents: list[dict]):
    """Donut of incidents per status, in the same colours as the cards."""
    counts: dict[tuple[str, str], int] = {}
    for i in incidents:
        counts[status_of(i)] = counts.get(status_of(i), 0) + 1
    if not counts:
        st.markdown('<div class="card muted">No incidents.</div>', unsafe_allow_html=True)
        return
    df = pd.DataFrame([{"status": label.title(), "count": n, "colour": colour}
                       for (label, colour), n in counts.items()])
    chart = alt.Chart(df).mark_arc(innerRadius=55, outerRadius=90, cornerRadius=4).encode(
        theta="count:Q",
        color=alt.Color("status:N", scale=alt.Scale(domain=list(df["status"]), range=list(df["colour"])),
                        legend=alt.Legend(title=None, orient="right")),
        tooltip=["status", "count"],
    ).properties(height=210)
    centre = alt.Chart(pd.DataFrame({"t": [str(len(incidents))]})).mark_text(
        fontSize=28, fontWeight="bold", color="#1F2937").encode(text="t:N")
    st.altair_chart(chart + centre, use_container_width=True)


def precool_warnings(warnings: list[dict]):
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
        fleet_map(incidents)
        donut_col, warn_col = st.columns(2)
        with donut_col:
            st.markdown("#### Incidents by status")
            status_donut(incidents)
        with warn_col:
            st.markdown("#### Planned outage warnings")
            precool_warnings(warnings)
    with right:
        st.markdown("#### Ranked incidents")
        if not incidents:
            st.success("No trucks are dark.")
        for i in incidents:
            incident_card(i)


def main():
    st.set_page_config(page_title="Cold-Chain Guardian", page_icon="🧊", layout="wide")
    st.markdown(CSS, unsafe_allow_html=True)
    dashboard()


main()
