#!/usr/bin/env python3
"""soilmon - download, clean and plot the deep soil temperature logger.

Usage
  python soilmon.py                  download (if allowed), clean, build the report, open it
  python soilmon.py --no-download    use the last downloaded file
  python soilmon.py --file x.csv     use a local CSV instead of the server
  python soilmon.py --days 14        show only the last 14 days in the report
  python soilmon.py --no-open        do not open the report in the browser

Outputs (next to this script)
  data/raw/latest.csv        last download, plus one dated copy per day
  data/clean.parquet, .csv   cleaned data, one column per sensor and depth
  data/cleaning_log.csv      what was removed and why
  reports/latest.html        interactive report
"""
import argparse
import os
import datetime as dt
import sys
import time
import webbrowser
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:          # Python < 3.11
    import tomli as tomllib

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import requests

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
REPORTS = HERE / "reports"


# ---------------------------------------------------------------- config

def load_config(path):
    with open(path, "rb") as f:
        return tomllib.load(f)


def depth_label(d):
    return "air" if str(d).lower() == "air" else f"{d} cm"


def depth_value(d):
    return -1 if str(d).lower() == "air" else float(d)


# ---------------------------------------------------------------- download

def download(cfg):
    src = cfg["source"]
    raw = DATA / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    latest = raw / "latest.csv"
    stamp = DATA / "last_download.txt"
    if stamp.exists() and latest.exists():
        age_min = (time.time() - float(stamp.read_text())) / 60
        if age_min < src["min_minutes_between_downloads"]:
            print(f"Last download was {age_min:.1f} min ago; the server allows one per "
                  f"{src['min_minutes_between_downloads']} min. Using the saved copy.")
            return latest
    # Environment variables override config.toml, so the password can live in a GitHub secret.
    url = os.environ.get("SOILMON_URL") or src["url"]
    user = os.environ.get("SOILMON_USER") or src.get("username", "")
    password = os.environ.get("SOILMON_PASSWORD") or src.get("password", "")
    auth = (user, password) if user and password else None   # no login set = download without one
    print("Downloading ..." + ("" if auth else " (no login)"))
    r = requests.get(url, auth=auth, timeout=120)
    r.raise_for_status()
    head = r.content[:2000].decode("utf-8", errors="replace")
    if src["time_column"] not in head.splitlines()[0]:
        sys.exit(f"The server answered, but not with the expected CSV (no '{src['time_column']}' column).\n"
                 f"First line: {head.splitlines()[0][:200]}")
    latest.write_bytes(r.content)
    stamp.write_text(str(time.time()))
    daily = raw / f"{dt.date.today():%Y-%m-%d}.csv"
    if not daily.exists():
        daily.write_bytes(r.content)
    print(f"Saved {len(r.content) / 1e6:.2f} MB to {latest.relative_to(HERE)}")
    return latest


# ---------------------------------------------------------------- cleaning

def clean(raw, cfg):
    """Return (clean dataframe indexed by logger time, cleaning log dataframe)."""
    src, cl = cfg["source"], cfg["cleaning"]
    log = []
    df = raw.copy()
    n0 = len(df)

    t = pd.to_datetime(df[src["time_column"]], format=src["time_format"], errors="coerce")
    log.append(("unreadable timestamp", "all", int(t.isna().sum())))
    df = df.assign(time=t).dropna(subset=["time"])

    start = pd.Timestamp(cfg["site"]["start"])
    now_logger = pd.Timestamp.now(tz="UTC").tz_localize(None) + pd.Timedelta(hours=src["utc_offset_hours"])
    outside = (df.time < start) | (df.time > now_logger + pd.Timedelta(hours=1))
    log.append(("before installation or in the future", "all", int(outside.sum())))
    df = df[~outside].sort_values("time")

    dup = df.time.duplicated(keep="first")
    log.append(("duplicate timestamp", "all", int(dup.sum())))
    df = df[~dup].set_index("time").drop(columns=[src["time_column"]])

    # rename sensor columns to depth names
    rename = {}
    for i, d in enumerate(cfg["sensors"]["depths"], start=1):
        lab = depth_label(d)
        rename[f"ds{i}_T"] = f"T_DS {lab}"
        rename[f"sht{i}_T"] = f"T_SHT {lab}"
        rename[f"sht{i}_RH"] = f"RH {lab}"
    df = df.rename(columns=rename)
    df = df.apply(pd.to_numeric, errors="coerce")

    for col in df.columns:
        if col.startswith("T_"):
            lo, hi = cl["temp_range"]; thr = cl["spike_temp"]
        elif col.startswith("RH "):
            lo, hi = cl["rh_range"]; thr = cl["spike_rh"]
        else:
            continue
        s = df[col]
        bad = (s < lo) | (s > hi)
        log.append(("out of range", col, int(bad.sum())))
        s = s.mask(bad)
        med = s.rolling(cl["spike_window"], center=True, min_periods=3).median()
        spike = (s - med).abs() > thr
        log.append(("spike", col, int(spike.sum())))
        df[col] = s.mask(spike)

    log = pd.DataFrame(log, columns=["step", "column", "removed"])
    print(f"Rows: {n0} read, {len(df)} kept.")
    return df, log


# ---------------------------------------------------------------- report

def sensor_cols(df, prefix, cfg):
    """(column, label, depth value) for one sensor kind, in depth order."""
    out = []
    for d in cfg["sensors"]["depths"]:
        c = f"{prefix} {depth_label(d)}"
        if c in df.columns:
            out.append((c, depth_label(d), depth_value(d)))
    return out


# One distinct colour per depth, warm near the surface to dark at depth; the air sensor is grey.
DEPTH_PALETTE = ["#d62728", "#ff7f0e", "#e3b505", "#2ca02c", "#17becf", "#1f77b4", "#6a3d9a", "#3b1f5c",
                 "#e377c2", "#8c564b"]
AIR_COLOUR = "#7f7f7f"


def colour_for(label, cfg):
    """Colour for a depth label such as 'air' or '50 cm', the same in every chart."""
    if label == "air":
        return AIR_COLOUR
    soil = [depth_label(d) for d in cfg["sensors"]["depths"] if str(d).lower() != "air"]
    i = soil.index(label) if label in soil else len(soil)
    return DEPTH_PALETTE[i % len(DEPTH_PALETTE)]


def column_label(col):
    """'T_DS 50 cm' -> '50 cm'; 'RH air' -> 'air'; other columns -> None."""
    for p in ("T_DS ", "T_SHT ", "RH "):
        if col.startswith(p):
            return col[len(p):]
    return None


def add_events(fig, cfg, t0, t1):
    for ev in cfg.get("events", []):
        et = pd.Timestamp(ev["time"])
        if t0 <= et <= t1:
            fig.add_vline(x=et, line_width=1, line_dash="dot", line_color="gray")
            fig.add_annotation(x=et, y=1, yref="paper", text=ev["text"], showarrow=False,
                               xanchor="left", yanchor="bottom", font=dict(size=10, color="gray"))


def base_layout(fig, title, ytitle, height=430):
    fig.update_layout(title=dict(text=title, x=0.01), height=height, template="plotly_white",
                      margin=dict(l=60, r=20, t=60, b=40), hovermode="x unified",
                      legend=dict(orientation="h", y=-0.15), yaxis_title=ytitle)
    return fig


def with_gaps(df, minutes):
    """Insert an empty row inside every stretch longer than `minutes` without readings,
    so plotted lines break there instead of bridging the missing data."""
    if len(df) < 2:
        return df
    step = df.index.to_series().diff()
    gaps = step[step > pd.Timedelta(minutes=minutes)]
    if gaps.empty:
        return df
    holes = pd.DataFrame(index=gaps.index - gaps / 2, columns=df.columns, dtype=float)
    return pd.concat([df, holes]).sort_index()


def timeseries(df, cols, title, ytitle, cfg, unit):
    df = with_gaps(df, cfg["cleaning"]["max_gap_minutes"])
    fig = go.Figure()
    for c, lab, dv in cols:
        fig.add_trace(go.Scattergl(x=df.index, y=df[c], name=lab, mode="lines",
                                   line=dict(color=colour_for(lab, cfg), width=1.8,
                                             dash="dash" if dv < 0 else "solid"),
                                   hovertemplate=f"{lab}: %{{y:.2f}} {unit}<extra></extra>"))
    add_events(fig, cfg, df.index.min(), df.index.max())
    return base_layout(fig, title, ytitle, 480)


def full_days(df, cfg, frac=0.8):
    """Index of days with at least `frac` of the expected readings (partial days skew daily stats)."""
    n = df.iloc[:, 0].resample("D").size()
    return n[n >= frac * cfg["cleaning"]["expected_per_day"]].index


TIME_STEPS = [("10 min", None), ("Hourly", "1h"), ("Daily", "1D"), ("Weekly", "W-MON"), ("Monthly", "MS")]


def hex_rgba(hex_colour, alpha):
    h = hex_colour.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return f"rgba({r},{g},{b},{alpha})"


def aggregate(df, cols, rule, cfg):
    """Mean, min, max and reading count per period; periods with too few readings are left empty.
    Returns (mean, mn, mx, count, complete) where complete marks periods with >= 90% of the expected readings."""
    per_day = cfg["cleaning"]["expected_per_day"]
    g = df[cols].resample(rule, label="left", closed="left")
    mean, mn, mx, cnt = g.mean(), g.min(), g.max(), g.count()
    idx = mean.index
    if rule == "1h":
        expected = pd.Series(per_day / 24, index=idx); keep_min = 3
    elif rule == "1D":
        expected = pd.Series(per_day, index=idx); keep_min = per_day / 2
    elif rule == "W-MON":
        expected = pd.Series(7 * per_day, index=idx); keep_min = 3 * per_day
    else:
        expected = pd.Series(idx.days_in_month * per_day, index=idx); keep_min = 7 * per_day
    keep = cnt.ge(keep_min)
    complete = cnt.ge(0.9 * expected, axis=0)
    return mean.where(keep), mn.where(keep), mx.where(keep), cnt, complete


def period_mid(idx, rule):
    if rule == "1D":
        return idx + pd.Timedelta(hours=12)
    if rule == "W-MON":
        return idx + pd.Timedelta(days=3.5)
    return idx + (idx + pd.offsets.MonthBegin(1) - idx) / 2


def period_labels(idx, rule):
    if rule == "1D":
        return [f"{t:%d %b %Y}" for t in idx]
    if rule == "W-MON":
        return [f"week {t:%d %b}–{t + pd.Timedelta(days=6):%d %b %Y}" for t in idx]
    return [f"{t:%B %Y}" for t in idx]


def band_polygon(x, lo, hi):
    """Closed min–max shapes, one per run of periods without gaps (None separates them)."""
    ok = (lo.notna() & hi.notna()).values
    xs, ys, i, n = [], [], 0, len(ok)
    xv, lv, hv = list(x), lo.values, hi.values
    while i < n:
        if not ok[i]:
            i += 1; continue
        j = i
        while j < n and ok[j]:
            j += 1
        seg = range(i, j)
        xs += [xv[k] for k in seg] + [xv[k] for k in reversed(seg)] + [None]
        ys += [hv[k] for k in seg] + [lv[k] for k in reversed(seg)] + [None]
        i = j
    return xs, ys


def stepped_fig(df, cfg, kinds, title, unit, height=540, steps=None, hourly_days=None):
    """One chart holding every time step (and sensor type); page buttons (stepped_controls) pick what shows.
    kinds: list of (column prefix, kind key, sensor name for labels or None)."""
    pc = cfg.get("plots", {})
    steps = steps or TIME_STEPS
    raw_days, hourly_days = pc.get("raw_days", 14), hourly_days or pc.get("hourly_days", 60)
    end = df.index.max()
    fig = go.Figure()
    for si, (step, rule) in enumerate(steps):
        for ki, (prefix, kind, sensor) in enumerate(kinds):
            cols = sensor_cols(df, prefix, cfg)
            names = [c for c, _, _ in cols]
            if not names:
                continue
            if rule is None:
                part = with_gaps(df.loc[df.index >= end - pd.Timedelta(days=raw_days), names], cfg["cleaning"]["max_gap_minutes"]).round(2)
                mean = part; mn = mx = cnt = complete = None
            else:
                part = df.loc[df.index >= end - pd.Timedelta(days=hourly_days)] if rule == "1h" else df
                mean, mn, mx, cnt, complete = aggregate(part, names, rule, cfg)
                mean, mn, mx = mean.round(2), mn.round(2), mx.round(2)
                mid = period_mid(mean.index, rule)
                plabel = period_labels(mean.index, rule)
            for c, lab, dv in cols:
                colour = colour_for(lab, cfg)
                name = f"{lab} ({sensor})" if sensor else lab
                who = f"{lab} {sensor}" if sensor else lab
                meta = dict(step=si, kind=kind, band=False, air=bool(dv < 0))
                dash = "dash" if dv < 0 else "solid"
                if rule in ("1D", "W-MON", "MS"):
                    bx, by = band_polygon(mid, mn[c], mx[c])
                    fig.add_trace(go.Scatter(x=bx, y=by, mode="lines", line=dict(width=0, color=colour),
                                             fill="toself", fillcolor=hex_rgba(colour, 0.15),
                                             showlegend=False, hoverinfo="skip", visible=False,
                                             legendgroup=f"{kind}-{lab}", meta=dict(meta, band=True)))
                if rule is None or rule == "1h":
                    fig.add_trace(go.Scattergl(
                        x=mean.index, y=mean[c], name=name, mode="lines", legendgroup=f"{kind}-{lab}",
                        visible=(si == 0 and ki == 0), meta=meta,
                        line=dict(color=colour, width=1.8, dash=dash),
                        hovertemplate=f"{who}: %{{y:.2f}} {unit}<extra></extra>"))
                else:
                    cd = np.column_stack([mn[c].values, mx[c].values, cnt[c].values, plabel])
                    fig.add_trace(go.Scatter(
                        x=mid, y=mean[c], name=name, mode="lines+markers",
                        legendgroup=f"{kind}-{lab}", visible=False, meta=meta, customdata=cd,
                        line=dict(color=colour, width=1.8, dash=dash),
                        marker=dict(size=7 if rule != "1D" else 4, color=colour,
                                    symbol=["circle" if ok else "circle-open" for ok in complete[c].values]),
                        hovertemplate=(f"{who}, %{{customdata[3]}}<br>mean %{{y:.2f}} {unit} · "
                                       "min %{customdata[0]:.2f} · max %{customdata[1]:.2f}<br>"
                                       "%{customdata[2]:.0f} readings<extra></extra>")))
    add_events(fig, cfg, df.index.min(), df.index.max())
    return base_layout(fig, title, unit, height).update_layout(hovermode="closest")


def temperature_fig(df, cfg):
    return stepped_fig(df, cfg, [("T_DS", "DS", "DS18B20"), ("T_SHT", "SHT", "SHT")], "Temperature by depth", "°C")


def rh_fig(df, cfg):
    return stepped_fig(df, cfg, [("RH", "RH", None)], "Soil-air relative humidity by depth (SHT)", "%", 500)


def stepped_controls(cid, kind_buttons=None, steps=None):
    """Buttons above a stepped_fig chart and the script that drives it. kind_buttons: [(key, label)] or None."""
    step_list = steps or TIME_STEPS
    band_ok = [i for i, (_, r) in enumerate(step_list) if r in ("1D", "W-MON", "MS")]
    steps = "".join(f'<button data-step="{i}">{n}</button>' for i, (n, _) in enumerate(step_list))
    kinds = ""
    first = "ALL"
    if kind_buttons:
        kinds = '<span class="lab">Sensor</span>' + "".join(
            f'<button data-kind="{k}">{lab}</button>' for k, lab in kind_buttons)
        first = kind_buttons[0][0]
    before = f"""
<div class="ctrl" id="{cid}-c">
  <span class="lab">Time step</span>{steps}{kinds}
  <label class="lab" id="{cid}-bl"><input type="checkbox" id="{cid}-b"> min–max band</label>
  <span class="note">Open markers: period not complete yet or with missing data.</span>
</div>"""
    after = """
<script>
(function () {
  var cid = '%CID%', gd = document.getElementById(cid), step = 0, kind = '%FIRST%', band = false, bandOk = %BANDOK%;
  function apply() {
    if (!gd || !gd.data) return;
    var vis = [], dash = [];
    gd.data.forEach(function (t) {
      var m = t.meta || {};
      vis.push(m.step === step && (kind === 'ALL' || kind === 'Both' || m.kind === kind) && (!m.band || band));
      dash.push(m.band ? 'solid' : (kind === 'Both' && m.kind === 'SHT') ? 'dot' : (m.air ? 'dash' : 'solid'));
    });
    Plotly.restyle(gd, {visible: vis, 'line.dash': dash});
    // x range = the data shown (event lines elsewhere in time must not stretch it)
    var lo = null, hi = null;
    var fd = gd._fullData || [];   // decoded copy (gd.data may hold base64-packed arrays)
    gd.data.forEach(function (t, i) {
      var f = fd[i];
      if (!vis[i] || (t.meta || {}).band || !f || !f.x || !f.y) return;
      for (var k = 0; k < f.x.length; k++) {
        var v = f.x[k], y = f.y[k];
        if (v === null || v === undefined || y === null || y === undefined || Number.isNaN(y)) continue;
        if (lo === null || v < lo) lo = v; if (hi === null || v > hi) hi = v;
      }
    });
    var lay = {'yaxis.autorange': true};
    if (lo !== null && lo !== hi) lay['xaxis.range'] = [lo, hi]; else lay['xaxis.autorange'] = true;
    Plotly.relayout(gd, lay);
    document.querySelectorAll('#' + cid + '-c button').forEach(function (b) {
      b.classList.toggle('on', (b.dataset.step !== undefined && +b.dataset.step === step) || b.dataset.kind === kind);
    });
    var noBand = bandOk.indexOf(step) < 0;
    document.getElementById(cid + '-b').disabled = noBand;
    document.getElementById(cid + '-bl').style.opacity = noBand ? 0.4 : 1;
  }
  document.querySelectorAll('#' + cid + '-c button').forEach(function (b) {
    b.addEventListener('click', function () {
      if (b.dataset.step !== undefined) step = +b.dataset.step; else kind = b.dataset.kind;
      apply();
    });
  });
  document.getElementById(cid + '-b').addEventListener('change', function (e) { band = e.target.checked; apply(); });
  window.addEventListener('load', apply);
})();
</script>""".replace("%CID%", cid).replace("%FIRST%", first).replace("%BANDOK%", str(band_ok))
    return dict(div_id=cid, before=before, after=after)


def depth_time_fig(df, cfg, prefix="T_DS", title="Soil temperature by depth and date (daily means, DS18B20)",
                   unit="°C", colorscale="RdYlBu", reverse=True, step=2, what="isotherms"):
    """Daily mean as colour, date across, depth down; interpolated between sensor depths."""
    cols = [c for c in sensor_cols(df, prefix, cfg) if c[2] >= 0]
    if len(cols) < 2:
        return None
    zs = np.array([c[2] for c in cols])
    daily = df[[c[0] for c in cols]].resample("D").mean()
    daily.loc[~daily.index.isin(full_days(df, cfg))] = np.nan
    grid = np.arange(zs.min(), zs.max() + 0.1, 2.5)
    Z = np.full((len(grid), len(daily)), np.nan)
    for j, (_, row) in enumerate(daily.iterrows()):
        v = row.values.astype(float); ok = ~np.isnan(v)
        if ok.sum() >= 2:
            Z[:, j] = np.interp(grid, zs[ok], v[ok], left=np.nan, right=np.nan)
    start = np.floor(np.nanmin(Z) / step) * step if np.isfinite(Z).any() else 0
    fig = go.Figure(go.Contour(
        x=daily.index, y=grid, z=Z, colorscale=colorscale, reversescale=reverse, connectgaps=False,
        contours=dict(coloring="heatmap", showlabels=True, start=start,
                      size=step, labelfont=dict(size=10, color="black")),
        line=dict(width=0.5, color="rgba(0,0,0,0.35)"),
        colorbar=dict(title=unit),
        hovertemplate=f"%{{x|%d %b %Y}}, %{{y:.0f}} cm: %{{z:.1f}} {unit}<extra></extra>"))
    fig.add_hline(y=50, line_dash="dash", line_color="black", line_width=1,
                  annotation_text="raft base ≈ 50 cm", annotation_position="bottom right",
                  annotation_bgcolor="rgba(255,255,255,0.8)")
    fig.update_yaxes(autorange="reversed", tickvals=list(zs), title="depth (cm)")
    fig.update_xaxes(range=[daily.index.min() - pd.Timedelta(hours=12), daily.index.max() + pd.Timedelta(hours=12)])
    add_events(fig, cfg, daily.index.min(), daily.index.max())
    fig = base_layout(fig, title, "depth (cm)", 480)
    fig.update_layout(margin=dict(b=80))
    fig.add_annotation(xref="paper", yref="paper", x=0, y=-0.2, showarrow=False, xanchor="left", align="left",
                       font=dict(size=11, color="gray"),
                       text=f"Lines are {what} every {step:g} {unit}.<br>Interpolated between sensor depths; blank = no complete day.")
    return fig


def rh_depth_time_fig(df, cfg):
    return depth_time_fig(df, cfg, "RH", "Soil-air relative humidity by depth and date (daily means, SHT)",
                          "%", "YlGnBu", False, 5, "lines of equal RH")


def profile_periods(df, cfg, rule, n, min_days):
    """Mean temperature per depth for the last n periods ('D', 'W-MON' or 'MS').
    A period counts only with at least min_days complete days; shorter ones are labelled with their length."""
    cols = [c for c in sensor_cols(df, "T_DS", cfg) if c[2] >= 0]
    days = full_days(df, cfg)
    daily = df[[c[0] for c in cols]].resample("D").mean()
    daily = daily[daily.index.isin(days)]
    if rule == "D":
        per = daily.tail(n)
        return cols, [(f"{d:%d %b}", r) for d, r in per.iterrows()]
    grp = daily.resample(rule, label="left", closed="left")
    means, counts = grp.mean(), grp.size()
    out = []
    for p, r in means.iterrows():
        nd = int(counts.get(p, 0))
        if nd < min_days or r.isna().all():
            continue
        if rule == "MS":
            full_len = p.days_in_month
            lab = f"{p:%b %Y}"
        else:
            full_len = 7
            lab = f"week of {p:%d %b}"
        if nd < full_len:
            lab += f" ({nd} d)"
        out.append((lab, r))
    return cols, out[-n:]


def profile_fig(df, cfg):
    views = [("Daily", "D", 7, 1, "last 7 days, daily means"),
             ("Weekly", "W-MON", 7, 3, "last 7 weeks, weekly means"),
             ("Monthly", "MS", 12, 7, "last 12 months, monthly means")]
    fig = go.Figure()
    owner, subtitles = [], []
    for vi, (name, rule, n, min_days, sub) in enumerate(views):
        cols, periods = profile_periods(df, cfg, rule, n, min_days)
        subtitles.append(sub if periods else sub + " (not enough data yet)")
        for k, (lab, row) in enumerate(periods):
            a = 0.25 + 0.75 * (k + 1) / len(periods)
            fig.add_trace(go.Scatter(x=row.values, y=[c[2] for c in cols], mode="lines+markers",
                                     name=lab, visible=(vi == 0),
                                     line=dict(color=f"rgba(30,90,200,{a:.2f})"),
                                     hovertemplate="%{y} cm: %{x:.2f} °C<extra>" + lab + "</extra>"))
            owner.append(vi)
    title = lambda vi: f"Temperature profile, {subtitles[vi]} (DS18B20)"
    fig.update_layout(updatemenus=[dict(
        type="buttons", direction="right", x=0.55, xanchor="left", y=1.13, yanchor="bottom",
        buttons=[dict(label=v[0], method="update",
                      args=[{"visible": [o == vi for o in owner]}, {"title.text": title(vi)}])
                 for vi, v in enumerate(views)])])
    fig.update_yaxes(autorange="reversed", title="depth (cm)")
    fig.update_xaxes(title="mean temperature (°C)")
    return base_layout(fig, title(0), "depth (cm)", 480).update_layout(hovermode="closest", showlegend=True)


def daily_swing_table(df, cols, cfg):
    """Peak-to-peak size of each day's 24-hour wave, from a sine fit with a linear trend.
    Unlike max - min, the slow seasonal warming or cooling within the day does not count."""
    w = 2 * np.pi / 86400
    days = full_days(df, cfg)
    out = pd.DataFrame(index=days, columns=cols, dtype=float)
    for d in days:
        g = df.loc[d:d + pd.Timedelta("1D") - pd.Timedelta("1s"), cols]
        for c in cols:
            s = g[c].dropna()
            if len(s) < 0.8 * cfg["cleaning"]["expected_per_day"]:
                continue
            t = (s.index - d).total_seconds().values
            X = np.column_stack([np.ones_like(t), np.cos(w * t), np.sin(w * t), t / 86400])
            b = np.linalg.lstsq(X, s.values, rcond=None)[0]
            out.loc[d, c] = 2 * np.hypot(b[1], b[2])
    all_days = pd.date_range(df.index.min().normalize(), df.index.max().normalize(), freq="D")
    return out.reindex(all_days)          # days without a fit stay empty, so lines break there


def daily_swing_fig(df, cfg):
    fig = go.Figure()
    kinds = []
    for prefix, name in (("T_SHT", "SHT"), ("T_DS", "DS18B20")):
        cols = sensor_cols(df, prefix, cfg)
        sw = daily_swing_table(df, [c for c, _, _ in cols], cfg)
        for c, lab, dv in cols:
            fig.add_trace(go.Scatter(
                x=sw.index, y=sw[c], name=f"{lab} ({name})", mode="lines+markers", legendgroup=lab,
                visible=(prefix == "T_SHT"),
                line=dict(color=colour_for(lab, cfg)), marker=dict(size=5),
                hovertemplate=f"{lab} {name}: %{{y:.3f}} °C<extra></extra>"))
            kinds.append(prefix)
    show = lambda keep: [k in keep for k in kinds]
    alone = ["solid"] * len(kinds)
    both = ["solid" if k == "T_SHT" else "dot" for k in kinds]
    fig.update_layout(updatemenus=[dict(
        type="buttons", direction="right", x=0.32, xanchor="left", y=1.13, yanchor="bottom",
        buttons=[dict(label="SHT", method="update", args=[{"visible": show(("T_SHT",)), "line.dash": alone}]),
                 dict(label="DS18B20", method="update", args=[{"visible": show(("T_DS",)), "line.dash": alone}]),
                 dict(label="Both", method="update", args=[{"visible": show(("T_SHT", "T_DS")), "line.dash": both}])])])
    ticks = [0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50]
    fig.update_yaxes(type="log", tickvals=ticks, ticktext=[f"{t:g}" for t in ticks], minor=dict(showgrid=False))
    fig.add_annotation(xref="paper", yref="paper", x=0, y=-0.2, showarrow=False, xanchor="left", align="left",
                       font=dict(size=11, color="gray"),
                       text="Size of each day's 24-hour wave (sine fit, seasonal trend removed). Below ~0.02 °C it is sensor noise.")
    return base_layout(fig, "Daily swing by depth", "°C peak to peak (log scale)", 460).update_layout(
        legend=dict(orientation="h", y=-0.28))


def pair_diff_fig(df, cfg):
    fig = go.Figure()
    depths = cfg["sensors"]["depths"]
    for d in depths:
        lab = depth_label(d)
        a, b = f"T_DS {lab}", f"T_SHT {lab}"
        if a in df and b in df:
            diff = (df[a] - df[b]).resample("D").mean()
            fig.add_trace(go.Scatter(x=diff.index, y=diff, name=lab, mode="lines+markers",
                                     line=dict(color=colour_for(lab, cfg))))
    fig.add_hline(y=0, line_color="gray", line_width=1)
    return base_layout(fig, "Sensor check: DS18B20 minus SHT at the same depth (daily mean)", "°C")


def system_fig(df, cfg):
    from plotly.subplots import make_subplots
    df = with_gaps(df, cfg["cleaning"]["max_gap_minutes"])
    fig = make_subplots(specs=[[{"secondary_y": True}]])
    for c in [c for c in df.columns if not c.startswith(("T_", "RH "))]:
        is_temp = "temp" in c.lower()
        fig.add_trace(go.Scattergl(x=df.index, y=df[c], name=c, mode="lines"), secondary_y=is_temp)
    # Voltage axis: fixed limits from config if given, otherwise the 1st-99th percentile
    # of the readings plus a margin, so one-off spikes (USB connected, restarts) don't flatten the scale.
    vcols = [c for c in df.columns if not c.startswith(("T_", "RH ")) and "temp" not in c.lower()]
    vrange = cfg.get("plots", {}).get("voltage_range")
    if not vrange and vcols:
        v = df[vcols].stack().dropna()
        if len(v):
            lo, hi = v.quantile(0.01), v.quantile(0.99)
            pad = max(0.02, 0.15 * (hi - lo))
            vrange = [lo - pad, hi + pad]
    fig.update_yaxes(title_text="V", secondary_y=False, range=vrange)
    fig.update_yaxes(title_text="board °C", secondary_y=True, showgrid=False)
    title = "Logger: voltages (left) and board temperature (right)"
    if vrange:
        title += " · double-click to show all values"
    return base_layout(fig, title, "V")


def coverage_fig(df, cfg):
    n = df.iloc[:, 0].resample("D").size()
    fig = go.Figure(go.Bar(x=n.index, y=n.values, marker_color="rgb(120,150,200)"))
    fig.add_hline(y=cfg["cleaning"]["expected_per_day"], line_dash="dot", line_color="gray",
                  annotation_text="expected", annotation_position="top left")
    return base_layout(fig, "Readings per day (logged rows after removing duplicates)", "rows", 320)


def checks(df, log, cfg):
    al = cfg["alerts"]; out = []
    last = df.index.max()
    now_logger = pd.Timestamp.now(tz="UTC").tz_localize(None) + pd.Timedelta(hours=cfg["source"]["utc_offset_hours"])
    age_h = (now_logger - last).total_seconds() / 3600
    out.append(("Last reading", f"{last:%d %b %Y %H:%M} ({age_h:.1f} h ago)", age_h > al["max_hours_since_last_reading"]))
    step = df.index.to_series().diff()
    gaps = step[step > pd.Timedelta(minutes=cfg["cleaning"]["max_gap_minutes"])].sort_values(ascending=False)
    if len(gaps):
        g_end = gaps.index[0]; g = gaps.iloc[0]
        out.append(("Gaps", f"{len(gaps)} longer than {cfg['cleaning']['max_gap_minutes']} min; longest "
                    f"{g.total_seconds() / 3600:.1f} h ({g_end - g:%d %b %H:%M} – {g_end:%d %b %H:%M})",
                    g > pd.Timedelta(hours=al["max_hours_since_last_reading"])))
    else:
        out.append(("Gaps", "none", False))
    volt = [c for c in df.columns if c.lower().startswith(("notecard_v", "batt"))]
    for c in volt:
        v = df[c].dropna()
        if len(v):
            out.append((c, f"{v.iloc[-1]:.2f} V (min {v.min():.2f})", v.iloc[-1] < al["min_battery_volts"]))
    removed = log[log.column != "all"].groupby("column").removed.sum()
    for c, n in removed.items():
        pct = 100 * n / max(1, len(df))
        if pct > al["max_removed_percent"]:
            out.append((f"Sensor {c}", f"{pct:.1f}% of readings removed", True))
    for c in df.columns:
        if c.startswith(("T_", "RH ")) and df[c].tail(12).isna().all():
            out.append((f"Sensor {c}", "no valid reading in the last 12 samples", True))
    return out


def latest_table(df, cfg):
    rows = []
    for d in cfg["sensors"]["depths"]:
        lab = depth_label(d)
        vals = []
        for c in (f"T_DS {lab}", f"T_SHT {lab}", f"RH {lab}"):
            v = df[c].dropna() if c in df else pd.Series(dtype=float)
            vals.append(f"{v.iloc[-1]:.2f}" if len(v) else "—")
        rows.append(f"<tr><td>{lab}</td><td>{vals[0]}</td><td>{vals[1]}</td><td>{vals[2]}</td></tr>")
    return ("<table><tr><th>Depth</th><th>DS18B20 °C</th><th>SHT °C</th><th>SHT RH %</th></tr>"
            + "".join(rows) + "</table>")


PAGE_CSS = """
body{font-family:system-ui,-apple-system,Segoe UI,sans-serif;max-width:1500px;margin:24px auto;padding:0 16px;color:#222}
h1{font-weight:500;margin-bottom:4px} .sub{color:#666;margin-top:0} a{color:#1f77b4}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:24px}
table{border-collapse:collapse;font-size:14px} td,th{padding:4px 10px;border-bottom:1px solid #ddd;text-align:right}
td:first-child,th:first-child{text-align:left} li.bad{color:#b00020} li.ok{color:#2e7d32}
ul.status{padding-left:20px}
details{margin:8px 0 24px} .fig{margin:12px 0}
.ctrl{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin:8px 0 -4px;font-size:13px}
.ctrl .lab{color:#666;margin:0 4px 0 12px} .ctrl .lab:first-child{margin-left:0}
.ctrl button{border:1px solid #ccc;background:#fff;border-radius:4px;padding:3px 10px;cursor:pointer;font-size:13px}
.ctrl button.on{background:#1f77b4;color:#fff;border-color:#1f77b4} .ctrl .note{color:#888;font-size:12px;margin-left:12px}
@media(max-width:800px){body{margin:12px auto;padding:0 8px} h1{font-size:22px} .grid{grid-template-columns:1fr}
 .ctrl{margin-bottom:6px} .ctrl button{padding:5px 12px;font-size:14px}
 .ctrl .note{display:block;width:100%;margin-left:0;line-height:1.4} .modebar{display:none!important}
 table{font-size:12px} td,th{padding:3px 5px}}
"""

PHONE_SCRIPT = """
<script>
// On phones a finger drag should scroll the page, not zoom the chart; zoom with a pinch.
window.addEventListener('load', function () {
  if (window.innerWidth >= 800) return;
  document.querySelectorAll('.js-plotly-plot').forEach(function (gd) {
    var t = (gd.layout.title && gd.layout.title.text) || '';
    Plotly.relayout(gd, {dragmode: false, 'legend.font.size': 10, 'title.font.size': 14,
                         'title.text': t.replace(/ *[(·].*$/, ''), 'margin.l': 45, 'margin.r': 10});
    gd.data.forEach(function (tr, i) { if (tr.type === 'contour') Plotly.restyle(gd, {'colorbar.thickness': 10}, [i]); });
  });
});
</script>"""


def render_figs(figs, plotlyjs):
    """figs: (figure, sits beside the next one?, optional dict(div_id, before, after)) in display order."""
    blocks, pending = [], None
    for i, entry in enumerate(figs):
        f, pair = entry[0], entry[1]
        extra = entry[2] if len(entry) > 2 else {}
        h = f.to_html(full_html=False, include_plotlyjs=(plotlyjs if i == 0 else False), div_id=extra.get("div_id"),
                      config={"displaylogo": False, "responsive": True})
        h = extra.get("before", "") + h + extra.get("after", "")
        if pair:
            pending = h
        elif pending is not None:
            blocks.append(f'<div class="grid fig"><div>{pending}</div><div>{h}</div></div>')
            pending = None
        else:
            blocks.append(f'<div class="fig">{h}</div>')
    return "".join(blocks)


def page(cfg, title, header, body):
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>{PAGE_CSS}</style></head><body>
<h1>{cfg['site']['name']}</h1>
{header}
{body}
{PHONE_SCRIPT}
</body></html>"""


def build_report(df, log, cfg, days=None):
    full = df
    if days:
        df = df[df.index >= df.index.max() - pd.Timedelta(days=days)]
    t_map, rh_map = depth_time_fig(df, cfg), rh_depth_time_fig(df, cfg)
    figs = [(temperature_fig(df, cfg), False, stepped_controls("tempfig", [("DS", "DS18B20"), ("SHT", "SHT"), ("Both", "Both")]))]
    if t_map is not None:
        figs.append((t_map, False))
    figs.append((rh_fig(df, cfg), False, stepped_controls("rhfig")))
    if rh_map is not None:
        figs.append((rh_map, False))
    figs += [
        (profile_fig(df, cfg), False),
        (daily_swing_fig(df, cfg), False),
        (pair_diff_fig(df, cfg), False),
        (system_fig(df, cfg), False),
        (coverage_fig(df, cfg), False),
    ]
    alerts = checks(full, log, cfg)
    alert_html = "".join(
        f"<li class='{'bad' if bad else 'ok'}'><b>{k}:</b> {v}</li>" for k, v, bad in alerts)
    log_nz = log[log.removed > 0]
    log_html = log_nz.to_html(index=False, border=0) if len(log_nz) else "<p>Nothing removed.</p>"
    generated = dt.datetime.now().strftime("%d %b %Y %H:%M")
    span = f"{df.index.min():%d %b %Y %H:%M} – {df.index.max():%d %b %Y %H:%M}"
    header = f"""<p class="sub">Data {span} (logger clock, UTC+{cfg['source']['utc_offset_hours']}) · {len(df):,} readings · generated {generated} · <a href="m.html">phone version</a></p>
<div class="grid"><div><h3>Checks</h3><ul>{alert_html}</ul></div>
<div><h3>Latest values</h3>{latest_table(full, cfg)}</div></div>
<details><summary>What the cleaning removed</summary>{log_html}</details>"""
    html = page(cfg, f"{cfg['site']['name']} – report", header, render_figs(figs, True))
    REPORTS.mkdir(exist_ok=True)
    latest = REPORTS / "latest.html"
    latest.write_text(html, encoding="utf-8")
    return latest


PHONE_STEPS = [("3 days", "1h"), ("Daily", "1D"), ("Weekly", "W-MON"), ("Monthly", "MS")]


def build_phone(df, log, cfg):
    """Short page for phones: status, latest values, temperature and humidity (hourly or coarser) and the two colour maps.
    Plotly is loaded from its CDN, so after the first visit only the data is downloaded."""
    t = stepped_fig(df, cfg, [("T_DS", "DS", None)], "Temperature by depth (DS18B20)", "°C", 460,
                    steps=PHONE_STEPS, hourly_days=3)
    rh = stepped_fig(df, cfg, [("RH", "RH", None)], "Soil-air relative humidity by depth (SHT)", "%", 440,
                     steps=PHONE_STEPS, hourly_days=3)
    figs = [(t, False, stepped_controls("ptemp", steps=PHONE_STEPS))]
    t_map, rh_map = depth_time_fig(df, cfg), rh_depth_time_fig(df, cfg)
    if t_map is not None:
        figs.append((t_map, False))
    figs.append((rh, False, stepped_controls("prh", steps=PHONE_STEPS)))
    if rh_map is not None:
        figs.append((rh_map, False))
    alerts = checks(df, log, cfg)
    keep = [a for a in alerts if a[2] or a[0] == "Last reading" or a[1].endswith(")") and " V " in a[1]]
    bad = [a for a in alerts if a[2]]
    status = "".join(f"<li class='{'bad' if b else 'ok'}'><b>{k}:</b> {v}</li>" for k, v, b in keep)
    verdict = ("<p class='sub' style='color:#b00020'><b>Needs attention</b></p>" if bad
               else "<p class='sub' style='color:#2e7d32'><b>All checks OK</b></p>")
    generated = dt.datetime.now().strftime("%d %b %H:%M")
    header = f"""<p class="sub">Updated {generated} · <a href="latest.html">full report</a></p>
{verdict}<ul class="status">{status}</ul>
<h3>Latest values</h3>{latest_table(df, cfg)}"""
    html = page(cfg, f"{cfg['site']['name']} – phone", header, render_figs(figs, "cdn"))
    REPORTS.mkdir(exist_ok=True)
    out = REPORTS / "m.html"
    out.write_text(html, encoding="utf-8")
    return out


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=HERE / "config.toml")
    ap.add_argument("--file", help="use this local CSV instead of downloading")
    ap.add_argument("--no-download", action="store_true", help="use the last downloaded file")
    ap.add_argument("--days", type=float, help="report only the last N days")
    ap.add_argument("--no-open", action="store_true", help="do not open the report")
    a = ap.parse_args()

    cfg = load_config(a.config)
    DATA.mkdir(exist_ok=True)
    if a.file:
        path = Path(a.file)
    elif a.no_download:
        path = DATA / "raw" / "latest.csv"
    else:
        path = download(cfg)
    if not path.exists():
        sys.exit(f"No data file at {path}")

    raw = pd.read_csv(path)
    df, log = clean(raw, cfg)
    df.to_parquet(DATA / "clean.parquet")
    df.to_csv(DATA / "clean.csv", date_format="%Y-%m-%d %H:%M:%S")
    log.to_csv(DATA / "cleaning_log.csv", index=False)
    report = build_report(df, log, cfg, a.days)
    phone = build_phone(df, log, cfg)
    print(f"Report: {report}")
    print(f"Phone page: {phone}")
    if not a.no_open:
        webbrowser.open(report.as_uri())


if __name__ == "__main__":
    main()
