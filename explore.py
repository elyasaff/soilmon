"""soilmon explorer - pick any sensors and a period, and plot them.

Run:  python -m streamlit run explore.py      (or double-click run_explorer_windows.bat)
It reads data/clean.parquet, which soilmon.py writes.
"""
import subprocess
import sys
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import soilmon  # noqa: E402  (same folder: config, colours)

CLEAN = HERE / "data" / "clean.parquet"
st.set_page_config(page_title="soilmon explorer", layout="wide")


@st.cache_data
def load(mtime):
    return pd.read_parquet(CLEAN)


cfg = soilmon.load_config(HERE / "config.toml")

with st.sidebar:
    st.header("Data")
    if st.button("Download latest and clean"):
        with st.spinner("Downloading ..."):
            r = subprocess.run([sys.executable, str(HERE / "soilmon.py"), "--no-open"],
                               capture_output=True, text=True, cwd=HERE)
        st.code((r.stdout + r.stderr).strip() or "done")
        st.cache_data.clear()

if not CLEAN.exists():
    st.error("No cleaned data yet. Press 'Download latest and clean', or run soilmon.py once.")
    st.stop()

df = load(CLEAN.stat().st_mtime)
cols = df.columns.tolist()
groups = {
    "Temperature, DS18B20": [c for c in cols if c.startswith("T_DS ")],
    "Temperature, SHT": [c for c in cols if c.startswith("T_SHT ")],
    "Humidity, SHT": [c for c in cols if c.startswith("RH ")],
    "Logger": [c for c in cols if not c.startswith(("T_", "RH "))],
}

with st.sidebar:
    st.header("What to show")
    left = []
    for g, members in groups.items():
        default = members if g == "Temperature, DS18B20" else []
        left += st.multiselect(g, members, default=default, key=f"left-{g}")
    right = st.multiselect("Second axis (right side)", cols, default=[],
                           help="For quantities with other units, e.g. humidity or voltage next to temperature.")

    st.header("Period")
    t0, t1 = df.index.min().date(), df.index.max().date()
    period = st.date_input("From – to", value=(t0, t1), min_value=t0, max_value=t1)
    if isinstance(period, tuple) and len(period) == 2:
        p0, p1 = period
    else:
        p0, p1 = t0, t1

    st.header("Time step")
    step = st.radio("Average over", ["every reading", "1 hour", "1 day"], horizontal=True)
    how = "mean"
    if step != "every reading":
        how = st.radio("Value per step", ["mean", "min", "max"], horizontal=True)

sel = df.loc[str(p0):str(p1)]
rule = {"1 hour": "1h", "1 day": "1D"}.get(step)
if rule:
    sel = getattr(sel.resample(rule), how)()      # steps with no readings stay empty, so lines break there
else:
    sel = soilmon.with_gaps(sel, cfg["cleaning"].get("max_gap_minutes", 30))


def line_style(col):
    lab = soilmon.column_label(col)
    if lab is None:
        return dict(width=1.5)
    style = dict(color=soilmon.colour_for(lab, cfg), width=1.8)
    if col.startswith("T_SHT "):
        style["dash"] = "dot"          # SHT drawn dotted so it can sit next to the DS18B20 of the same depth
    if lab == "air":
        style["dash"] = "dash"
    return style


fig = make_subplots(specs=[[{"secondary_y": True}]])
for c in left:
    fig.add_trace(go.Scattergl(x=sel.index, y=sel[c], name=c, mode="lines", line=line_style(c)), secondary_y=False)
for c in right:
    fig.add_trace(go.Scattergl(x=sel.index, y=sel[c], name=f"{c} (right)", mode="lines",
                               line=line_style(c) | dict(width=1.2)), secondary_y=True)
for ev in cfg.get("events", []):
    et = pd.Timestamp(ev["time"])
    if pd.Timestamp(p0) <= et <= pd.Timestamp(p1) + pd.Timedelta(days=1):
        fig.add_vline(x=et, line_width=1, line_dash="dot", line_color="gray")
        fig.add_annotation(x=et, y=1, yref="paper", text=ev["text"], showarrow=False,
                           xanchor="left", yanchor="bottom", font=dict(size=10, color="gray"))
fig.update_layout(height=620, template="plotly_white", hovermode="x unified",
                  legend=dict(orientation="h", y=-0.12), margin=dict(l=60, r=60, t=40, b=40))
fig.update_yaxes(secondary_y=True, showgrid=False)

st.title(cfg["site"]["name"])
st.caption(f"{len(sel):,} points · {p0:%d %b %Y} – {p1:%d %b %Y} · logger clock UTC+{cfg['source']['utc_offset_hours']}. "
           "Click a legend entry to hide it, double-click to show only that one; drag on the chart to zoom.")
if not left and not right:
    st.info("Pick at least one sensor in the sidebar.")
else:
    try:
        st.plotly_chart(fig, width="stretch")
    except TypeError:                      # older Streamlit
        st.plotly_chart(fig, use_container_width=True)
    shown = sel[left + [c for c in right if c not in left]].dropna(how="all")
    st.download_button("Download what is shown (CSV)", shown.to_csv().encode("utf-8"),
                       file_name=f"soilmon_{p0}_{p1}.csv", mime="text/csv")
    with st.expander("Summary of what is shown"):
        st.dataframe(shown.describe().T.round(2))
