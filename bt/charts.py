"""Plotly figure builders for the dashboard (no Streamlit imports here).

Color rules: each entity (rule kind, portfolio, fund) keeps a fixed slot in the
categorical palette regardless of what's selected, so filtering never repaints.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import plotly.graph_objects as go

from bt.data import SplicedSeries

# Categorical palette, fixed order (validated: adjacent-pair CVD-safe in light mode).
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
NEUTRAL = "#8c8c8c"  # mid-gray: legible on light and dark surfaces
GRID = "rgba(128,128,128,0.22)"
AXIS = "rgba(128,128,128,0.55)"

RULE_KINDS = ["none", "calendar", "band", "buy_only", "hybrid"]
RULE_LABELS = {"none": "None", "calendar": "Calendar", "band": "Band", "buy_only": "Buy-only", "hybrid": "Hybrid"}
SYMBOLS = ["circle", "square", "diamond", "triangle-up", "x", "star", "hexagon", "cross"]


ANY_RULE = "any rule"  # label for single-fund variants, where every rule gives the same result


def rule_kind(rule_name: str) -> str:
    for kind in ["buy_only", "calendar", "band", "hybrid", "none"]:
        if rule_name.startswith(kind):
            return kind
    return "none"


def rule_label(rule_name: str) -> str:
    """Readable rule name: calendar_yearly -> Calendar (yearly), band_abs0.05 -> Band (±5pp), hybrid_k1.5 -> Hybrid (k=1.5)."""
    if rule_name == ANY_RULE:
        return "Any rule (single fund)"
    kind = rule_kind(rule_name)
    base = RULE_LABELS[kind]
    rest = rule_name[len(kind):].lstrip("_")
    if not rest:
        return base
    if kind == "calendar":
        return f"{base} ({rest})"
    if kind == "hybrid":
        return f"{base} (k={rest.removeprefix('k')})"
    if kind == "band":
        parts = []
        for p in rest.split("_"):
            if p.startswith("abs"):
                parts.append(f"±{float(p[3:]) * 100:g}pp")
            elif p.startswith("rel"):
                parts.append(f"±{float(p[3:]) * 100:g}% of target")
        return f"{base} ({', '.join(parts)})"
    return f"{base} ({rest})"


def rule_color(rule_name: str) -> str:
    if rule_name == ANY_RULE:
        return NEUTRAL
    return SERIES[RULE_KINDS.index(rule_kind(rule_name))]


def slot_color(name: str, order: list[str]) -> str:
    """Fixed color for an entity by its position in a canonical (config) order."""
    return SERIES[order.index(name) % len(SERIES)] if name in order else NEUTRAL


# ---------------------------------------------------------------------------
# Layout helpers
# ---------------------------------------------------------------------------
def _layout(fig: go.Figure, title: str, ytitle: str = "", *, height: int = 420, unified: bool = True) -> go.Figure:
    fig.update_layout(
        title=dict(text=title, x=0, xanchor="left", font=dict(size=15)),
        height=height,
        margin=dict(l=10, r=10, t=60, b=10),
        hovermode="x unified" if unified else "closest",
        legend=dict(orientation="h", yanchor="bottom", y=1.0, xanchor="right", x=1, title=None),
    )
    fig.update_xaxes(showgrid=False, showline=True, linecolor=AXIS)
    fig.update_yaxes(title=ytitle, gridcolor=GRID, zeroline=False)
    return fig


def log_ticks(lo: float, hi: float, fmt) -> tuple[list[float], list[str]]:
    """1-2-5 tick values spanning [lo, hi] for a log axis, with labels from `fmt`."""
    lo, hi = max(float(lo), 1e-12), max(float(hi), 1e-12)
    vals = []
    for e in range(int(np.floor(np.log10(lo))), int(np.ceil(np.log10(hi))) + 1):
        for m in (1, 2, 5):
            v = m * 10.0**e
            if lo / 1.05 <= v <= hi * 1.05:
                vals.append(v)
    if len(vals) > 9:  # long ranges: decades only
        vals = [v for v in vals if np.isclose(v / 10 ** np.floor(np.log10(v)), 1)]
    return vals, [fmt(v) for v in vals]


def _money_tick(v: float) -> str:
    for div, suf in [(1e9, "B"), (1e6, "M"), (1e3, "k")]:
        if v >= div:
            return f"${v / div:g}{suf}"
    return f"${v:g}"


def _set_log_axis(fig: go.Figure, values, fmt, axis: str = "y") -> None:
    arr = np.asarray(pd.concat([pd.Series(np.asarray(v, dtype=float).ravel()) for v in values]).dropna())
    arr = arr[arr > 0]
    if not len(arr):
        return
    vals, text = log_ticks(arr.min(), arr.max(), fmt)
    upd = dict(type="log", tickvals=vals, ticktext=text, minor=dict(showgrid=False))
    (fig.update_yaxes if axis == "y" else fig.update_xaxes)(**upd)


def _line(x, y, name, color, *, dash=None, width=2, hover="%{y:,.0f}", **kw) -> go.Scatter:
    return go.Scatter(
        x=x, y=y, name=name, mode="lines", line=dict(color=color, width=width, dash=dash),
        hovertemplate=f"{hover}<extra>{name}</extra>", **kw,
    )


# ---------------------------------------------------------------------------
# Single run
# ---------------------------------------------------------------------------
def value_chart(frames: dict[str, pd.DataFrame], log: bool = False) -> go.Figure:
    """Portfolio value per rule, plus cumulative contributions."""
    fig = go.Figure()
    first = next(iter(frames.values()))
    for rule, f in frames.items():
        fig.add_trace(_line(f.index, f["value"], rule_label(rule), rule_color(rule), hover="$%{y:,.0f}"))
    fig.add_trace(_line(first.index, first["contributed"], "Contributed", NEUTRAL, dash="dash", hover="$%{y:,.0f}"))
    _layout(fig, "Portfolio value", "Value ($)")
    if log:
        _set_log_axis(fig, [f["value"] for f in frames.values()] + [first["contributed"]], _money_tick)
    else:
        fig.update_yaxes(tickprefix="$", tickformat="~s")
    return fig


def drawdown_chart(paths: dict[str, pd.DataFrame]) -> go.Figure:
    """Daily drawdown of the time-weighted unit NAV (contributions excluded)."""
    fig = go.Figure()
    for rule, p in paths.items():
        dd = p["nav"] / p["nav"].cummax() - 1
        fig.add_trace(_line(dd.index, dd, rule_label(rule), rule_color(rule), width=1.5, hover="%{y:.1%}"))
    _layout(fig, "Drawdown (daily, time-weighted)", "From peak", height=320)
    fig.update_yaxes(tickformat=".0%")
    return fig


def weights_area(frame: pd.DataFrame, funds: list[str], fund_order: list[str], rule: str) -> go.Figure:
    fig = go.Figure()
    for f in funds:
        fig.add_trace(
            go.Scatter(
                x=frame.index, y=frame[f"w_{f}"], name=f, mode="lines", stackgroup="w",
                line=dict(width=0.5, color="#ffffff"), fillcolor=slot_color(f, fund_order),
                hovertemplate=f"%{{y:.1%}}<extra>{f}</extra>",
            )
        )
    _layout(fig, f"Weights over time - {rule_label(rule)}", "Weight", height=360)
    fig.update_yaxes(tickformat=".0%", range=[0, 1])
    return fig


def leverage_chart(frames: dict[str, pd.DataFrame], target: float) -> go.Figure:
    fig = go.Figure()
    for rule, f in frames.items():
        fig.add_trace(_line(f.index, f["effective_leverage"], rule_label(rule), rule_color(rule), hover="%{y:.2f}x"))
    fig.add_hline(y=target, line=dict(color=NEUTRAL, width=1, dash="dash"),
                  annotation_text=f"target {target:.2f}x", annotation_position="bottom right")
    _layout(fig, "Effective leverage (Σ weight × leverage)", "Leverage", height=380)
    fig.update_yaxes(ticksuffix="x")
    return fig


def fund_weight_chart(frames: dict[str, pd.DataFrame], fund: str, target: float) -> go.Figure:
    fig = go.Figure()
    for rule, f in frames.items():
        fig.add_trace(_line(f.index, f[f"w_{fund}"], rule_label(rule), rule_color(rule), hover="%{y:.1%}"))
    fig.add_hline(y=target, line=dict(color=NEUTRAL, width=1, dash="dash"),
                  annotation_text=f"target {target:.0%}", annotation_position="bottom right")
    _layout(fig, f"{fund} weight vs. target", "Weight", height=340)
    fig.update_yaxes(tickformat=".0%", rangemode="tozero")
    return fig


# ---------------------------------------------------------------------------
# Rolling
# ---------------------------------------------------------------------------
def multiple_box(results: pd.DataFrame, variant_order: list[str], log: bool = True) -> go.Figure:
    """Distribution of final value / contributed, grouped by variant, one box per rule."""
    fig = go.Figure()
    variants = [v for v in variant_order if v in set(results["variant"])]
    for rule in results["rule"].drop_duplicates():
        sub = results[results["rule"] == rule]
        fig.add_trace(
            go.Box(
                x=sub["variant"], y=sub["multiple"], name=rule_label(rule), marker_color=rule_color(rule),
                line=dict(width=1.5), boxpoints=False, whiskerwidth=0.4,
                hovertemplate="%{y:.2f}x<extra>" + rule_label(rule) + "</extra>",
            )
        )
    _layout(fig, "Final value ÷ total contributed across all windows (box = p25-p75, whiskers = 1.5 IQR)",
            "Multiple", height=440, unified=False)
    fig.update_layout(boxmode="group", boxgap=0.25, boxgroupgap=0.1)
    fig.update_xaxes(categoryorder="array", categoryarray=variants)
    if log:
        _set_log_axis(fig, [results["multiple"]], lambda v: f"{v:g}x")
    else:
        fig.update_yaxes(ticksuffix="x")
    return fig


def median_vs_p5_scatter(results: pd.DataFrame, variant_order: list[str], metric: str = "multiple") -> go.Figure:
    """One point per variant x rule: typical outcome (x) vs. bad-case outcome (y)."""
    g = results.groupby(["variant", "rule"], sort=False)[metric]
    pts = pd.DataFrame({"p50": g.median(), "p5": g.quantile(0.05)}).reset_index()
    fig = go.Figure()
    for rule in pts["rule"].drop_duplicates():
        sub = pts[pts["rule"] == rule]
        fig.add_trace(
            go.Scatter(
                x=sub["p50"], y=sub["p5"], name=rule_label(rule), mode="markers+text",
                text=sub["variant"], textposition="top center", textfont=dict(size=11),
                marker=dict(
                    size=12, color=rule_color(rule), line=dict(width=0),
                    symbol=[SYMBOLS[variant_order.index(v) % len(SYMBOLS)] if v in variant_order else "circle" for v in sub["variant"]],
                ),
                customdata=sub[["variant"]],
                hovertemplate="%{customdata[0]}<br>median %{x:.2f}x<br>5th pct %{y:.2f}x<extra>" + rule_label(rule) + "</extra>",
            )
        )
    # second legend: which symbol is which portfolio
    for v in [v for v in variant_order if v in set(pts["variant"])]:
        fig.add_trace(go.Scatter(
            x=[None], y=[None], mode="markers", name=v, legend="legend2", hoverinfo="skip",
            marker=dict(size=10, color=NEUTRAL, symbol=SYMBOLS[variant_order.index(v) % len(SYMBOLS)]),
        ))
    _layout(fig, "Median vs. 5th-percentile outcome (up and right is better)", "5th percentile (final ÷ contributed)",
            height=500, unified=False)
    fig.update_layout(
        legend=dict(title=dict(text="Colour = rule")),
        legend2=dict(title=dict(text="Symbol = portfolio"), orientation="v", x=1.01, xanchor="left", y=0, yanchor="bottom"),
        margin=dict(r=140),
    )
    def padded(lo, hi, frac=0.08):
        span = (hi - lo) or abs(hi) or 1.0
        return [lo - span * frac, hi + span * frac * 1.6]  # extra headroom for the labels above points

    fig.update_xaxes(title="Median (final ÷ contributed)", ticksuffix="x", showgrid=True, gridcolor=GRID,
                     range=padded(pts["p50"].min(), pts["p50"].max()))
    fig.update_yaxes(ticksuffix="x", range=padded(pts["p5"].min(), pts["p5"].max()))
    return fig


def peak_leverage_box(results: pd.DataFrame, variant: str) -> go.Figure:
    sub = results[results["variant"] == variant]
    fig = go.Figure()
    for rule in sub["rule"].drop_duplicates():
        r = sub[sub["rule"] == rule]
        fig.add_trace(
            go.Box(
                y=r["peak_leverage"], name=rule_label(rule), marker_color=rule_color(rule), boxpoints=False,
                line=dict(width=1.5), hovertemplate="%{y:.2f}x<extra>" + rule_label(rule) + "</extra>",
            )
        )
    _layout(fig, f"Peak effective leverage across rolling windows - {variant}", "Peak leverage",
            height=360, unified=False)
    fig.update_layout(showlegend=False)
    fig.update_yaxes(ticksuffix="x")
    return fig


# ---------------------------------------------------------------------------
# Data check
# ---------------------------------------------------------------------------
def spliced_chart(s: SplicedSeries) -> go.Figure:
    """Price index coloured by source segment, with dashed lines at each proxy boundary."""
    fig = go.Figure()
    sources = [seg[0] for seg in s.segments]
    for i, (src, start, end) in enumerate(s.segments):
        # include the previous point so segments connect visually
        seg = s.price[(s.price.index >= start) & (s.price.index <= end)]
        if i > 0:
            prev = s.price[s.price.index < start].iloc[-1:]
            seg = pd.concat([prev, seg])
        is_real = i == len(s.segments) - 1
        fig.add_trace(
            _line(seg.index, seg, f"{src}{'' if is_real else ' (proxy)'}", SERIES[i % len(SERIES)],
                  hover="%{y:,.2f}", width=1.5)
        )
    for b in s.boundaries:
        fig.add_vline(x=b.real_start, line=dict(color=NEUTRAL, width=1, dash="dot"))
        fig.add_annotation(x=b.real_start, y=1, yref="paper", text=f"{b.proxy} → {b.real}", showarrow=False,
                           xanchor="left", yanchor="top", font=dict(size=11))
    _layout(fig, f"{s.name}: spliced price history (log scale)", "Price (real fund's units)", height=420)
    _set_log_axis(fig, [s.price], lambda v: f"{v:g}")
    return fig


def tracking_chart(report) -> go.Figure:
    """Simulated vs. actual growth of $1 (log), single axis."""
    fig = go.Figure()
    fig.add_trace(_line(report.actual_level.index, report.actual_level, "Actual", SERIES[0], hover="%{y:,.2f}"))
    fig.add_trace(_line(report.sim_level.index, report.sim_level, "Simulated", SERIES[1], dash="dot", hover="%{y:,.2f}"))
    _layout(fig, "Growth of $1: simulated vs. actual (log scale)", "Growth of $1", height=400)
    _set_log_axis(fig, [report.actual_level, report.sim_level], lambda v: f"${v:g}")
    return fig


def tracking_ratio_chart(report) -> go.Figure:
    ratio = report.sim_level / report.actual_level
    fig = go.Figure(_line(ratio.index, ratio, "Simulated ÷ actual", NEUTRAL, hover="%{y:.3f}"))
    fig.add_hline(y=1.0, line=dict(color=AXIS, width=1))
    _layout(fig, "Cumulative ratio, simulated ÷ actual (above 1 = simulation ahead)", "Ratio", height=260)
    return fig


# ---------------------------------------------------------------------------
# Table formatting
# ---------------------------------------------------------------------------
def fmt_money(x: float) -> str:
    if not np.isfinite(x):
        return "-"
    for div, suf in [(1e9, "B"), (1e6, "M"), (1e3, "k")]:
        if abs(x) >= div:
            return f"${x / div:,.2f}{suf}"
    return f"${x:,.0f}"


FORMATTERS = {
    "final_value": fmt_money,
    "contributed": fmt_money,
    "multiple": lambda x: f"{x:.2f}x",
    "irr": lambda x: f"{x:.1%}",
    "twr_cagr": lambda x: f"{x:.1%}",
    "max_drawdown": lambda x: f"{x:.0%}",
    "max_drawdown_monthly": lambda x: f"{x:.0%}",
    "peak_leverage": lambda x: f"{x:.2f}x",
}
