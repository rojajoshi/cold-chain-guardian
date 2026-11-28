"""Ops dashboard: friendly overview of the dark trucks, what to do, and where they are.

Run: python -m streamlit run dashboard/app.py
Reads data/incidents.json (written by `python -m core.ranker`).
If that file doesn't exist yet it shows data/sample_incidents.json with a warning.
Opens in light mode; the Dark mode switch (top right) changes the colour set.
The data sections re-read the files every REFRESH_S seconds (Streamlit fragments,
so only they redraw, no full-page reload); the refresh button reloads everything.
"""
import json
import math
import sys
from datetime import datetime
from pathlib import Path

import pydeck as pdk
import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:  # `streamlit run dashboard/app.py` only puts dashboard/ on the path
    sys.path.insert(0, str(ROOT))
from dashboard import changes  # noqa: E402

DATA = ROOT / "data"
MAP_HEIGHT = 520  # tall enough to sit beside the action list
MAP_ZOOM = 8.55  # fits the Melbourne-Geelong routes in the middle column, with room at the edges
MAP_EAST_NUDGE = 0.03  # degrees east of the routes' centre, so Melbourne and Footscray aren't cut off
REFRESH_S = 2  # the data sections re-read the files this often
PHONE_TTL_S = 60  # a dark truck's phone area (Telstra Location Retrieval) is re-asked this often

# Per status: label and icon. Tier 0 (already unsafe) overrides the cause.
STATUS = {
    "unsafe": "Already unsafe", "suspicious": "Suspicious", "off_route": "Off route",
    "tracker_fault": "Tracker fault", "patchy_coverage": "Patchy coverage",
    "no_coverage": "No coverage", "expected_gap": "Expected gap",
}
OTHER = "Unknown"

# Colour sets. Each pair is (soft background, strong text colour).
THEMES = {
    "dark": {
        "page": "#0F1115", "text": "#E8EAED", "muted": "#8B929C", "card": "#1A1D23",
        "border": "#262A31", "line": "#2C3038", "inset": "#23272F", "inset_text": "#E8EAED",
        "chip_text": "#C9CED6", "shadow": "rgba(0,0,0,0.25)", "map": pdk.map_styles.CARTO_DARK,
        "top_tint": "rgba(245,158,91,0.06)",
        "status": {
            "unsafe": ("#3A1D20", "#FF7A75"), "suspicious": ("#2A2142", "#B9A2FF"),
            "off_route": ("#3A2618", "#FFA766"), "tracker_fault": ("#38301A", "#FFD25E"),
            "teal": ("#16312E", "#5EDBC9"), "other": ("#262A31", "#A7AFBA"),
        },
        "stats": [("#38301A", "#FFD25E"), ("#3A1D20", "#FF7A75"), ("#3A2618", "#FFA766"), ("#1C3324", "#7FD69A")],
        "precool": ("#18263D", "#8CB8FF"), "clear": ("#1C3324", "#7FD69A"), "agent": "#2A2142",
        "delta_bad": "#FF7A75",  # tile delta red, at least 5.2:1 on every stat tile
    },
    # light map: Carto Voyager (CARTO_ROAD), clearer streets and suburb names than Positron
    "light": {
        "page": "#F7F5F2", "text": "#1F2328", "muted": "#8A8F98", "card": "#FFFFFF",
        "border": "#EFEBE5", "line": "#ECE8E2", "inset": "#FFFFFF", "inset_text": "#1F2328",
        "chip_text": "#4B5058", "shadow": "rgba(31,35,40,0.06)", "map": pdk.map_styles.CARTO_ROAD,
        "top_tint": "rgba(245,158,91,0.10)",
        "status": {
            "unsafe": ("#FDE2E1", "#D63F3A"), "suspicious": ("#EDE7FB", "#6D4BD8"),
            "off_route": ("#FFE8D6", "#D9661F"), "tracker_fault": ("#FFF4CC", "#A67C00"),
            "teal": ("#DDF3F0", "#1F8A7E"), "other": ("#EEF0F3", "#5B6573"),
        },
        "stats": [("#FFF4CC", "#7A5B00"), ("#FDE2E1", "#B3302B"), ("#FFE8D6", "#A8501A"), ("#DDEEDB", "#3E6B41")],
        "precool": ("#E3EEFD", "#2F5BB7"), "clear": ("#DDEEDB", "#3E6B41"), "agent": "#EDE7FB",
        "delta_bad": "#B3302B",  # tile delta red, at least 5.08:1 on every stat tile (4.5 needed)
    },
}
TEAL_CAUSES = {"patchy_coverage", "no_coverage", "expected_gap"}
T = THEMES["light"]  # the active colour set, chosen in main()


def css(t: dict) -> str:
    return f"""
<style>
@import url('https://fonts.googleapis.com/css2?family=Manrope:wght@400;500;600;700;800&display=swap');
.stApp, .stApp p, .stApp div, .stApp label, .stApp input, .stApp textarea, .stApp li,
.stApp h1, .stApp h2, .stApp h3, .stApp button p {{
    font-family:'Manrope', 'Segoe UI', system-ui, sans-serif;}}
/* soft off-white page; a faint warm tint fades out behind the title */
.stApp {{background-color:{t['page']}; color:{t['text']};
    background-image:linear-gradient(180deg, {t['top_tint']} 0, transparent 220px);
    background-repeat:no-repeat;}}
[data-testid="stHeader"] {{background:transparent;}}
[data-testid="stMarkdownContainer"], [data-testid="stWidgetLabel"] p {{color:{t['text']};}}
[data-testid="stTextInput"] input {{background:{t['card']}; color:{t['text']}; border-color:{t['border']};}}
[data-testid="stBaseButton-secondary"] {{background:{t['card']}; color:{t['text']};
    border:1px solid {t['border']}; border-radius:12px;}}
[data-testid="stBaseButton-secondary"]:hover {{border-color:#F59E5B; color:#F59E5B;}}
.block-container {{padding-top: 2.4rem; max-width: 1400px;}}
.card {{background:{t['card']}; border:1px solid {t['border']}; border-radius:22px; padding:18px 20px;
       margin-bottom:14px; box-shadow:0 8px 24px {t['shadow']};}}
.section {{display:flex; justify-content:space-between; align-items:baseline; margin:4px 2px 10px;}}
.section b {{font-size:1.15rem; font-weight:700; letter-spacing:-0.01em;}}
.section span {{color:{t['muted']}; font-size:0.8rem;}}
.hello {{font-size:2.2rem; font-weight:800; line-height:1.1; letter-spacing:-0.025em;}}
.sub {{color:{t['muted']}; font-size:0.9rem; margin-top:4px;}}
.stat {{border-radius:16px; padding:10px 14px; margin-bottom:10px;}}
.stat .n {{font-size:1.35rem; font-weight:800; letter-spacing:-0.01em; font-variant-numeric:tabular-nums;
           white-space:nowrap;}}
.stat .l {{font-size:0.8rem; opacity:0.8;}}
.stat .d {{font-size:0.75rem; font-weight:700; margin-top:2px; font-variant-numeric:tabular-nums;}}
.icon {{display:inline-flex; align-items:center; justify-content:center; width:46px; height:46px;
       border-radius:14px; font-size:1.4rem; flex-shrink:0;}}
.row {{display:flex; align-items:center; gap:14px; padding:10px 0; border-bottom:1px dashed {t['line']};}}
.row:last-child {{border-bottom:none;}}
.row .main {{flex:1; min-width:0;}}
.row .title {{font-weight:600;}}
.row .meta {{color:{t['muted']}; font-size:0.8rem; margin-top:2px;}}
.tag {{display:inline-block; border-radius:999px; padding:3px 10px; font-size:0.72rem; font-weight:600;}}
.time {{font-weight:700; font-size:0.95rem; white-space:nowrap; font-variant-numeric:tabular-nums;}}
.hero {{border-radius:20px; padding:14px 16px; margin-bottom:12px;}}
.hero .big {{font-size:1.85rem; font-weight:800; line-height:1; letter-spacing:-0.02em;
             font-variant-numeric:tabular-nums;}}
.hero .label {{font-size:0.8rem; opacity:0.75;}}
.inset {{background:{t['inset']}; color:{t['inset_text']}; border-radius:14px; padding:10px 12px;}}
.muted {{color:{t['muted']}; font-size:0.85rem;}}
[data-testid="stDeckGlJsonChart"] {{border-radius:22px; overflow:hidden; border:1px solid {t['border']};}}
</style>
"""


def load_incidents() -> tuple[dict, bool]:
    """(data, is_sample). Never swaps in the sample silently.

    The ranker replaces incidents.json while we read it every few seconds; if a
    read fails (file being replaced), the last good copy is shown instead.
    """
    real = DATA / "incidents.json"
    if real.exists():
        try:
            data = json.loads(real.read_text())
        except (OSError, ValueError):
            if "last_incidents" in st.session_state:
                return st.session_state["last_incidents"], False
            raise
        st.session_state["last_incidents"] = data
        return data, False
    return json.loads((DATA / "sample_incidents.json").read_text()), True


def status_of(incident: dict) -> tuple[str, str, str]:
    """(label, background, text colour) in the active colour set."""
    key = "unsafe" if incident.get("tier") == 0 else incident.get("cause", "")
    label = STATUS.get(key, OTHER)
    colour_key = "teal" if key in TEAL_CAUSES else key if key in T["status"] else "other"
    bg, fg = T["status"][colour_key]
    return label, bg, fg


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


def sim_time(data: dict, incidents: list[dict]) -> datetime | None:
    stamp = next((i["timestamp"] for i in incidents if i.get("timestamp")), data.get("generated_at"))
    try:
        return datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return None


def read_json(name: str, default):
    """A data file, or default if it's missing or being replaced right now."""
    try:
        return json.loads((DATA / name).read_text())
    except (OSError, ValueError):
        return default


def routes_view() -> pdk.ViewState:
    """Start centred on the routes (Melbourne to Geelong), from data/routes.json."""
    circles = [c for r in read_json("routes.json", []) for c in r.get("circles", [])]
    if not circles:
        return pdk.ViewState(latitude=-37.98, longitude=144.65 + MAP_EAST_NUDGE, zoom=MAP_ZOOM)
    lats, lngs = [c["lat"] for c in circles], [c["lng"] for c in circles]
    return pdk.ViewState(latitude=(min(lats) + max(lats)) / 2,
                         longitude=(min(lngs) + max(lngs)) / 2 + MAP_EAST_NUDGE,
                         zoom=MAP_ZOOM)


def rgb(hex_colour: str) -> list[int]:
    h = hex_colour.lstrip("#")
    return [int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)]


def section(title: str, note: str = ""):
    st.markdown(f'<div class="section"><b>{title}</b><span>{note}</span></div>', unsafe_allow_html=True)


def html(block: str):
    st.markdown(block, unsafe_allow_html=True)



# ---------------------------------------------------------------- agent (Network Detective)

OFFLINE_PREFIX = "Offline mode: "
EXAMPLES = ["Why is T03 offline?", "Which trucks hit a planned outage today?",
            "What if T07 stays dark another hour?"]


def latest_decisions() -> dict:
    """truck_id -> latest decision-log line (C7). Empty if there's no log yet."""
    from agent import decision_log  # noqa: PLC0415

    try:
        return decision_log.latest_decisions()
    except (OSError, ValueError):
        return {}


def decision_for(incident: dict, decisions: dict) -> dict | None:
    """The agent's decision for this incident, only if it is about the truck's current cause."""
    d = decisions.get(incident["truck_id"])
    if not d or d.get("cause") != incident.get("cause"):
        return None
    offline = d.get("explanation", "").startswith(OFFLINE_PREFIX)
    return {**d, "offline": offline,
            "text": d.get("explanation", "")[len(OFFLINE_PREFIX):] if offline else d.get("explanation", "")}


def state_tag(d: dict) -> str:
    """Small tag: approved / rejected / needs approval (nothing if no approval is needed)."""
    if d.get("approved") is True:
        bg, fg = T["clear"]
        return f'<span class="tag" style="background:{bg}; color:{fg}">Approved</span>'
    if d.get("approved") is False:
        bg, fg = T["status"]["unsafe"]
        return f'<span class="tag" style="background:{bg}; color:{fg}">Rejected</span>'
    if d.get("needs_approval"):
        bg, fg = T["status"]["off_route"]
        return f'<span class="tag" style="background:{bg}; color:{fg}">Needs approval</span>'
    return ""


def offline_tag(d: dict) -> str:
    if not d.get("offline"):
        return ""
    return (f'<span class="tag" style="background:transparent; color:{T["muted"]}; '
            f'border:1px solid {T["border"]}; font-weight:500">offline mode</span>')


def _approve(truck_id: str, approved: bool):
    """Record the click and say what it did, with the $ it protected (if any)."""
    data, _ = load_incidents()
    try:  # stamped with the sim time, like the decisions themselves
        st.toast(changes.record(truck_id, approved, data, now=sim_time(data, data.get("incidents", []))))
    except ValueError:  # the decision was replaced in the meantime
        st.toast(f"No current decision for {truck_id} to approve.")


def approval_buttons(d: dict, where: str):
    """Approve / Reject for a pending decision that needs approval; nothing otherwise."""
    if not d.get("needs_approval") or d.get("approved") is not None:
        return
    key = f"{where}_{d['truck_id']}_{d['timestamp']}"
    yes, no = st.columns(2)
    yes.button("Approve", key=f"approve_{key}", on_click=_approve, args=(d["truck_id"], True),
               use_container_width=True)
    no.button("Reject", key=f"reject_{key}", on_click=_approve, args=(d["truck_id"], False),
              use_container_width=True)


# ---------------------------------------------------------------- columns

@st.fragment(run_every=REFRESH_S)
def sample_warning():
    if load_incidents()[1]:
        st.warning("Showing SAMPLE data: run `python -m core.ranker` to write data/incidents.json.")


@st.fragment(run_every=REFRESH_S)
def title_and_clock():
    data, _ = load_incidents()
    now = sim_time(data, data.get("incidents", []))
    when = now.strftime("%A %d %b, %I:%M %p") if now else ""
    st.markdown(f'<div class="hello">Cold-Chain Guardian</div><div class="sub">{when} (sim time)</div>',
                unsafe_allow_html=True)


def header():
    """Title and sim time on the left (refreshing); a small refresh button and the
    dark mode switch on the right. The controls stay outside the fragments so they
    rerun the whole page (the theme's CSS is set there)."""
    title, controls = st.columns([5, 1.3], vertical_alignment="center")
    with title:
        title_and_clock()
    with controls:
        refresh, mode = st.columns([1, 2.4], vertical_alignment="center")
        refresh.button(":material/refresh:", help="Refresh")
        mode.toggle("Dark mode", value=False, key="dark_mode")
    st.write("")


def stats(data: dict, incidents: list[dict]):
    # an expected gap is a pre-cooled truck inside a planned outage: silent, but not at risk
    value = sum(i.get("load_value_aud", 0) for i in incidents if i.get("cause") != "expected_gap")
    urgent = sum(1 for i in incidents if (i.get("worst_case_minutes_left") or 1e9) <= 60)
    saved = data.get("dollars_saved_aud", 0)
    tiles = [  # (label, raw value, shown as, is money, up is good)
        ("trucks dark", len(incidents), str(len(incidents)), False, False),
        ("under 1 hour", urgent, str(urgent), False, False),
        ("value at risk", value, changes.money(value), True, False),
        ("loads protected", saved, changes.money(saved), True, True),
    ]
    # each tile's last change stays under it until that tile changes again (per browser session)
    last = changes.tile_deltas({t[0]: t[1] for t in tiles}, st.session_state.setdefault("tile_prev", {}),
                               st.session_state.setdefault("tile_delta", {}))
    section("At a glance")
    a, b = st.columns(2)
    for n, ((label, _, num, is_money, up_is_good), (bg, fg)) in enumerate(zip(tiles, T["stats"])):
        change = last.get(label, 0)
        good, bad = T["clear"][1], T["delta_bad"]
        colour = good if changes.delta_is_good(change, up_is_good) else bad
        delta = (f'<div class="d" style="color:{colour}">{changes.delta_text(change, is_money)}</div>'
                 if change else '<div class="d">&nbsp;</div>')
        (a if n % 2 == 0 else b).markdown(
            f'<div class="stat" style="background:{bg}; color:{fg}">'
            f'<div class="n">{num}</div><div class="l">{label}</div>{delta}</div>', unsafe_allow_html=True)


def top_priority(incidents: list[dict], decisions: dict):
    section("Top priority", "handle this first")
    if not incidents:
        bg, fg = T["clear"]
        html(f'<div class="hero" style="background:{bg}; color:{fg}">'
             '<div class="big">All clear</div><div class="label">No trucks are dark.</div></div>')
        return
    i = incidents[0]
    label, bg, fg = status_of(i)
    d = decision_for(i, decisions)
    if d:
        agent = (f'<div class="inset" style="margin-top:10px; font-size:0.9rem"><b>{d["action"]}</b>'
                 f'<div style="font-size:0.82rem; margin-top:6px; opacity:0.85">{d["text"]}</div>'
                 f'<div style="margin-top:8px">{state_tag(d)} {offline_tag(d)}</div></div>')
    else:
        agent = f'<div class="inset" style="margin-top:10px; font-size:0.9rem">{i.get("default_action", "")}</div>'
    html(f"""
<div class="hero" style="background:{bg}; color:{fg}">
  <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:10px">
    <div><div style="font-size:1.25rem; font-weight:700">{i['truck_id']} · {label}</div>
         <div style="font-size:0.85rem; margin-top:2px">{i.get('load', '')} · ${i.get('load_value_aud', 0):,}
           · {i.get('suburb', '')}{network_tag(i)}</div></div>
    <div style="text-align:right"><div class="big">{fmt_minutes(i.get('worst_case_minutes_left'))}</div>
         <div class="label">until unsafe</div></div>
  </div>
  {agent}
</div>""")
    if d:
        approval_buttons(d, "top")


def action_list(incidents: list[dict], decisions: dict):
    section("Today's actions", f"{len(incidents)} trucks, worst first")
    if not incidents:
        html('<div class="card muted">Nothing to do right now.</div>')
        return
    rows = []
    for i in incidents:
        label, bg, fg = status_of(i)
        d = decision_for(i, decisions)
        agent = (f'<div class="meta" style="margin-top:4px">Agent: {d["action"]} {state_tag(d)} {offline_tag(d)}</div>'
                 if d else "")
        rows.append(f"""
<div class="row">
  <div style="width:5px; align-self:stretch; border-radius:4px; background:{fg}"></div>
  <div class="main">
    <div class="title">#{i.get('rank', '-')} {i['truck_id']} · {i.get('default_action', '')}</div>
    <div class="meta">{i.get('load', '')} · ${i.get('load_value_aud', 0):,}
      · {i.get('suburb', '')} · dark {i.get('minutes_since_last_reading', '-')} min{network_tag(i)}</div>
    {agent}
  </div>
  <div style="text-align:right">
    <span class="tag" style="background:{bg}; color:{fg}">{label}</span>
    <div class="time" style="color:{fg}; margin-top:4px">{fmt_minutes(i.get('worst_case_minutes_left'))}</div>
  </div>
</div>""")
    html(f'<div class="card">{"".join(rows)}</div>')


def network_unknown(incident: dict) -> bool:
    """Fusion couldn't get the network state: either "unknown" in the signals, or
    the "network check failed, assumed healthy" warning it adds when it falls back."""
    if (incident.get("signals") or {}).get("network") == "unknown":
        return True
    return any("network check failed" in w for w in incident.get("fusion_warnings") or [])


def network_tag(incident: dict) -> str:
    if not network_unknown(incident):
        return ""
    return (f'<span class="tag" style="background:{T["inset"]}; color:{T["muted"]}; '
            f'border:1px solid {T["border"]}; margin-left:6px">network status unknown</span>')


@st.cache_data(ttl=PHONE_TTL_S, show_spinner=False)
def phone_area(truck_id: str) -> dict | None:
    """The driver's phone area from Location Retrieval (agent tool), or None when the
    status isn't "ok" (e.g. "unknown") or the check failed. Cached, so the API is
    asked at most once a minute per truck, not on every refresh."""
    from agent import tools as agent_tools  # noqa: PLC0415

    r = agent_tools.locate_phone(truck_id)
    if r.get("status") != "ok" or r.get("lat") is None or r.get("lng") is None:
        return None
    return {"lat": r["lat"], "lng": r["lng"], "radius_m": r.get("radius_m") or 1000}


def fleet_map(incidents: list[dict]):
    """Every truck (data/fleet_state.json): online ones in a neutral colour, dark ones
    in their status colour, plus the route lines, depots and, for dark trucks, the
    driver's phone area when Location Retrieval knows it."""
    section("Where they are", "colour = status, grey = online")
    by_id = {i["truck_id"]: i for i in incidents}
    fleet = read_json("fleet_state.json", None) or incidents  # sample mode: incidents only
    trucks, phones = [], []
    for t in fleet:
        if t.get("lat") is None or t.get("lng") is None:
            continue
        incident = by_id.get(t["truck_id"])
        dark = t.get("tracker_status", "dark") == "dark" or incident is not None
        if incident:
            label, _, fg = status_of(incident)
        else:
            label, fg = ("Dark" if dark else "Online"), (T["status"]["other"][1] if dark else T["muted"])
        trucks.append({"lat": t["lat"], "lng": t["lng"], "color": rgb(fg), "title": t["truck_id"],
                       "load": t.get("load", ""), "status": label})
        area = phone_area(t["truck_id"]) if dark else None
        if area:
            phones.append({**area, "color": rgb(fg) + [40], "line": rgb(fg) + [160],
                           "title": f"{t['truck_id']} driver's phone", "load": "",
                           "status": f"within ~{area['radius_m']:,} m"})
    if not trucks:
        html('<div class="card muted">No truck positions in this data.</div>')
        return
    routes = [{"path": [[c["lng"], c["lat"]] for c in r.get("circles", [])]}
              for r in read_json("routes.json", [])]
    depots = [{"lat": d["lat"], "lng": d["lng"], "title": d.get("name", d.get("depot_id", "")),
               "load": "", "status": "Depot"} for d in read_json("depots.json", [])]
    line, card = rgb(T["muted"]) + [150], rgb(T["card"])
    layers = [
        pdk.Layer("PathLayer", routes, get_path="path", get_color=line, get_width=60,
                  width_min_pixels=3, pickable=False),
        pdk.Layer("ScatterplotLayer", phones, get_position=["lng", "lat"], get_radius="radius_m",
                  get_fill_color="color", get_line_color="line", stroked=True, line_width_min_pixels=1,
                  pickable=True),
        pdk.Layer("ScatterplotLayer", depots, get_position=["lng", "lat"], get_radius=900,
                  radius_min_pixels=6, get_fill_color=card, get_line_color=line, stroked=True,
                  line_width_min_pixels=2, pickable=True),
        pdk.Layer("ScatterplotLayer", trucks, get_position=["lng", "lat"], get_fill_color="color",
                  get_radius=1500, radius_min_pixels=6, pickable=True),
    ]
    tooltip = {"html": "<b>{title}</b><br/>{load}<br/>{status}",
               "style": {"backgroundColor": T["card"], "color": T["text"], "fontSize": "12px",
                         "borderRadius": "10px", "border": f"1px solid {T['border']}"}}
    # Carto basemaps (Positron / Dark Matter) are free and need no Mapbox token
    st.pydeck_chart(pdk.Deck(layers=layers, initial_view_state=routes_view(), tooltip=tooltip,
                             map_provider="carto", map_style=T["map"]),
                    use_container_width=True, height=MAP_HEIGHT)


def precool(warnings: list[dict]):
    section("Pre-cool alerts", "planned outages ahead")
    bg, fg = T["precool"]
    if not warnings:
        html(f'<div class="hero" style="background:{bg}; color:{fg}">'
             '<div style="font-weight:700">No planned outages ahead</div>'
             '<div class="label">Trucks heading into one will show up here.</div></div>')
    for w in warnings:
        html(f"""
<div class="hero" style="background:{bg}; color:{fg}">
  <div style="font-weight:700">{w.get('truck_id', '')} reaches {w.get('suburb', '')}
    in {fmt_minutes(w.get('minutes_until_outage'))}</div>
  <div class="label">Out of contact ~{fmt_minutes(w.get('outage_minutes'))}</div>
  <div class="inset" style="margin-top:12px">{w.get('action', '')}</div>
</div>""")


def ask_agent(question: str):
    """Ask the agent (agent.detective.ask) and keep the exchange in this session's chat."""
    from agent import detective  # noqa: PLC0415

    with st.spinner("Network Detective is looking into it…"):
        try:
            answer = detective.ask(question)
        except Exception as e:  # noqa: BLE001 - the chat must never break the dashboard
            answer = f"Sorry, the agent hit an error: {e}"
    st.session_state.setdefault("chat", []).append((question, answer))


def chat():
    html("""
<div class="card">
  <div class="row" style="border-bottom:none; padding:0">
    <div class="main"><div class="title">Ask about any truck</div>
      <div class="meta">The agent explains each decision in plain English and answers
      questions about the fleet.</div></div>
  </div>
</div>""")
    for col, q in zip(st.columns(len(EXAMPLES)), EXAMPLES):
        if col.button(q, key=f"example_{q}", use_container_width=True):
            ask_agent(q)
    for q, a in st.session_state.get("chat", [])[-6:]:
        with st.chat_message("user"):
            st.markdown(q)
        with st.chat_message("assistant"):
            st.markdown(a)
    with st.container():  # inside a container the input stays in the panel, not pinned to the page bottom
        question = st.chat_input("Ask the agent about a truck or the fleet")
    if question:
        ask_agent(question)
        st.rerun()


@st.fragment(run_every=REFRESH_S)
def pending_approvals():
    """Decisions that need approval, other than the top priority (it has its own buttons)."""
    data, _ = load_incidents()
    decisions = latest_decisions()
    waiting = [(i, d) for i in data.get("incidents", [])[1:]
               if (d := decision_for(i, decisions)) and d.get("needs_approval")]
    if not waiting:
        html('<div class="card muted">No other decisions need approval.</div>')
        return
    for i, d in waiting:
        label, bg, fg = status_of(i)
        html(f"""
<div class="card" style="padding:12px 16px; margin-bottom:8px">
  <div class="title" style="font-weight:600">#{i.get('rank', '-')} {i['truck_id']} · {d['action']}</div>
  <div class="meta" style="color:{T['muted']}; font-size:0.8rem; margin-top:4px">{d['text']}</div>
  <div style="margin-top:6px"><span class="tag" style="background:{bg}; color:{fg}">{label}</span>
    {state_tag(d)} {offline_tag(d)}</div>
</div>""")
        approval_buttons(d, "list")


def agent_panel():
    """Network Detective: chat with the agent, and approve the actions it recommends."""
    section("Network Detective", "AI agent · recommendations need a human OK")
    talk, approvals = st.columns([1.6, 1], gap="medium")
    with talk:
        chat()
    with approvals:
        section("Approvals", "reroutes, escalations, quarantines")
        pending_approvals()


def main():
    global T
    st.set_page_config(page_title="Cold-Chain Guardian", layout="wide")
    # The Dark mode switch (top right) stores its value here; read it before drawing anything.
    # The page opens in light mode.
    T = THEMES["dark" if st.session_state.get("dark_mode", False) else "light"]
    html(css(T))

    sample_warning()
    header()
    live_columns()
    agent_panel()


@st.fragment(run_every=REFRESH_S)
def live_columns():
    """The three data columns, redrawn from the files every REFRESH_S seconds."""
    data, _ = load_incidents()
    incidents = data.get("incidents", [])
    warnings = data.get("planned_outage_warnings", [])
    decisions = latest_decisions()
    left, middle, right = st.columns([1.15, 1.75, 1.6], gap="medium")
    with left:
        stats(data, incidents)
        top_priority(incidents, decisions)
        precool(warnings)
    with middle:
        fleet_map(incidents)
    with right:
        action_list(incidents, decisions)


main()
