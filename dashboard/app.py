"""Ops dashboard: map, ranked incidents, countdowns, pre-cool warnings, agent chat, $ saved.

Run: streamlit run dashboard/app.py
Reads data/sample_incidents.json until the engine writes real output.
"""
import json
from pathlib import Path

import streamlit as st

st.set_page_config(page_title="Cold-Chain Guardian", layout="wide")
st.title("Cold-Chain Guardian")

data = json.loads((Path(__file__).parent.parent / "data" / "sample_incidents.json").read_text())
st.metric("Loads protected (simulated)", f"${data['dollars_saved_aud']:,}")
st.subheader("Ranked incidents")
st.dataframe([{k: v for k, v in i.items() if k != "signals"} for i in data["incidents"]])
st.subheader("Planned outage warnings")
st.dataframe(data["planned_outage_warnings"])
