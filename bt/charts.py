"""Plotly figure builders for the dashboard (no Streamlit imports here).

Color rules: each entity (rule kind, portfolio, fund) keeps a fixed slot in the
categorical palette regardless of what's selected, so filtering never repaints.
"""
from __future__ import annotations

import textwrap
from html import escape

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from bt.data import SplicedSeries
from bt.glossary import RULE_NAMES, dollars, metric

# Categorical palette ("Engineering paper"), fixed order. Every color has at least 3:1
# contrast on both the paper surface (#F6F9F9) and the blueprint dark surface (#10242C),
# so charts need no separate light/dark colors. The first 8 are the hand-picked originals
# (rules use slots 0-4); the rest give every configured fund its own slot. They were chosen
# greedily for the largest OKLab distance from the colors before them, inside the contrast band.
SERIES = [
    "#2E86AB", "#CC6A1F", "#3A925A", "#8A6ACD", "#D0607F", "#9E7C16", "#238F88", "#D2513F",
    "#206CE7", "#D25BCB", "#946283", "#C63895", "#6D734A", "#2C90E8", "#AB77AE", "#AC47C2",
    "#A46041", "#AF6AF2", "#B87A6F", "#6774FC", "#6B6FA3", "#519C03",
]
NEUTRAL = "#8c8c8c"  # mid-gray: legible on light and dark surfaces
RAN_OUT = SERIES[7]  # red: windows where the money ran out
GRID = "rgba(46,134,171,0.20)"  # drafting-blue gridlines
AXIS = "rgba(46,134,171,0.50)"

RULE_KINDS = ["none", "calendar", "band", "buy_only", "hybrid"]
RULE_LABELS = RULE_NAMES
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
        paper_bgcolor="rgba(0,0,0,0)",  # transparent: the page's graph-paper texture shows through
        plot_bgcolor="rgba(0,0,0,0)",
    )
    fig.update_xaxes(showgrid=False, showline=True, linecolor=AXIS)
    fig.update_yaxes(title=ytitle, gridcolor=GRID, zeroline=False)
    return fig


def for_phone(fig: go.Figure) -> go.Figure:
    """Rearrange a chart for a narrow screen: the title wraps on lines of its own and the legend goes below
    the plot, where its rows can't cover the title. Changes and returns `fig`."""
    title = "<br>".join(textwrap.wrap(fig.layout.title.text or "", 46))
    lines = title.count("<br>") + 1
    fig.update_traces(showlegend=False, selector=dict(legend="legend2"))  # only repeats the labels on the points
    entries = sum(t.showlegend is not False and bool(t.name) for t in fig.data)
    has_legend = fig.layout.showlegend is not False and entries > 1
    fig.update_layout(
        title=dict(text=title, font=dict(size=14), y=1, yref="container", yanchor="top", pad=dict(t=12)),
        margin=dict(l=5, r=5, t=28 + 18 * lines + (22 if fig.layout.annotations else 0)),
        height=(fig.layout.height or 420) + (22 * ((entries + 1) // 2) if has_legend else 0),
        legend=dict(orientation="h", yref="container", y=0, yanchor="bottom", x=0, xanchor="left"),
    )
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
def value_chart(frames: dict[str, pd.DataFrame], log: bool = False, real: bool = False,
                withdraw_start=None) -> go.Figure:
    """Portfolio value per rule, plus cumulative contributions, in nominal or start-date dollars.

    withdraw_start: the date withdrawals begin (a dashed marker); a run that runs out drops to 0,
    which a log axis can't show, so its line ends there.
    """
    fig = go.Figure()
    first = next(iter(frames.values()))
    for rule, f in frames.items():
        y = f["value"].where(f["value"] > 0) if log else f["value"]
        fig.add_trace(_line(f.index, y, rule_label(rule), rule_color(rule), hover="$%{y:,.0f}"))
    fig.add_trace(_line(first.index, first["contributed"], "Contributed", NEUTRAL, dash="dash", hover="$%{y:,.0f}"))
    _layout(fig, "Portfolio value, inflation-adjusted" if real else "Portfolio value", f"Value ({dollars(real)})")
    if withdraw_start is not None and withdraw_start > first.index[0]:
        fig.add_vline(x=withdraw_start, line=dict(color=NEUTRAL, width=1, dash="dot"))
        fig.add_annotation(x=withdraw_start, y=1, yref="paper", text="withdrawals begin", showarrow=False,
                           xanchor="left", yanchor="top", font=dict(size=11))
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


def leverage_chart(frames: dict[str, pd.DataFrame], target: float, gross_target: float | None = None) -> go.Figure:
    """Net effective leverage per rule. With `gross_target` (portfolios holding an inverse fund),
    gross exposure is drawn too, dotted, on the same axis."""
    fig = go.Figure()
    for rule, f in frames.items():
        fig.add_trace(_line(f.index, f["effective_leverage"], rule_label(rule), rule_color(rule), hover="%{y:.2f}×",
                            legendgroup=rule))
        if gross_target is not None:
            fig.add_trace(_line(f.index, f["gross_leverage"], f"{rule_label(rule)}, gross", rule_color(rule),
                                dash="dot", width=1.5, hover="%{y:.2f}×", legendgroup=rule))
    fig.add_hline(y=target, line=dict(color=NEUTRAL, width=1, dash="dash"),
                  annotation_text=f"target {target:.2f}×", annotation_position="bottom right")
    title = "Effective leverage (Σ weight × leverage)"
    if gross_target is not None:
        fig.add_hline(y=gross_target, line=dict(color=NEUTRAL, width=1, dash="dot"),
                      annotation_text=f"gross target {gross_target:.2f}×", annotation_position="top right")
        title = "Net leverage (solid) and gross exposure (dotted)"
        fig.add_hline(y=0, line=dict(color=AXIS, width=1))
    _layout(fig, title, "Leverage", height=380)
    fig.update_yaxes(ticksuffix="×")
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
def _multiple_words(metric_key: str) -> str:
    return "After-tax final value" if metric_key == "multiple_after_tax" else "Final value"


def multiple_box(results: pd.DataFrame, variant_order: list[str], log: bool = True, real: bool = False,
                 metric_key: str = "multiple") -> go.Figure:
    """Distribution of final value / contributed (or `multiple_after_tax`), grouped by variant, one box per rule."""
    fig = go.Figure()
    variants = [v for v in variant_order if v in set(results["variant"])]
    for rule in results["rule"].drop_duplicates():
        sub = results[results["rule"] == rule]
        fig.add_trace(
            go.Box(
                x=sub["variant"], y=sub[metric_key], name=rule_label(rule), marker_color=rule_color(rule),
                line=dict(width=1.5), boxpoints=False, whiskerwidth=0.4,
                hovertemplate="%{y:.2f}×<extra>" + rule_label(rule) + "</extra>",
            )
        )
    _layout(fig, f"{_multiple_words(metric_key)} ÷ total contributed across all windows, {dollars(real)} "
                 "(box = p25-p75, whiskers = 1.5 IQR)", "Multiple", height=440, unified=False)
    fig.update_layout(boxmode="group", boxgap=0.25, boxgroupgap=0.1)
    fig.update_xaxes(categoryorder="array", categoryarray=variants)
    if log:
        _set_log_axis(fig, [results[metric_key]], lambda v: f"{v:g}×")
    else:
        fig.update_yaxes(ticksuffix="×")
    return fig


def median_vs_p5_scatter(
    results: pd.DataFrame, variant_order: list[str], metric_key: str = "multiple", real: bool = False
) -> go.Figure:
    """One point per variant x rule: typical outcome (x) vs. bad-case outcome (y)."""
    g = results.groupby(["variant", "rule"], sort=False)[metric_key]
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
                hovertemplate="%{customdata[0]}<br>median %{x:.2f}×<br>5th pct %{y:.2f}×<extra>" + rule_label(rule) + "</extra>",
            )
        )
    # second legend: which symbol is which portfolio
    for v in [v for v in variant_order if v in set(pts["variant"])]:
        fig.add_trace(go.Scatter(
            x=[None], y=[None], mode="markers", name=v, legend="legend2", hoverinfo="skip",
            marker=dict(size=10, color=NEUTRAL, symbol=SYMBOLS[variant_order.index(v) % len(SYMBOLS)]),
        ))
    title = "Median vs. 5th-percentile outcome (up and right is better)"
    ratio = f"{_multiple_words(metric_key).lower()} ÷ contributed"
    _layout(fig, title + (", inflation-adjusted" if real else ""), f"5th percentile ({ratio})",
            height=500, unified=False)
    fig.update_layout(
        legend=dict(title=dict(text="Colour = rule")),
        legend2=dict(title=dict(text="Symbol = portfolio"), orientation="v", x=1.01, xanchor="left", y=0, yanchor="bottom"),
        margin=dict(r=140),
    )
    def padded(lo, hi, frac=0.08):
        span = (hi - lo) or abs(hi) or 1.0
        return [lo - span * frac, hi + span * frac * 1.6]  # extra headroom for the labels above points

    fig.update_xaxes(title=f"Median ({ratio})", ticksuffix="×", showgrid=True, gridcolor=GRID,
                     range=padded(pts["p50"].min(), pts["p50"].max()))
    fig.update_yaxes(ticksuffix="×", range=padded(pts["p5"].min(), pts["p5"].max()))
    return fig


def peak_leverage_box(results: pd.DataFrame, variant: str, metric_key: str = "peak_leverage") -> go.Figure:
    """Spread of peak net leverage (or `peak_gross_leverage`) across windows, one box per rule."""
    sub = results[results["variant"] == variant]
    fig = go.Figure()
    for rule in sub["rule"].drop_duplicates():
        r = sub[sub["rule"] == rule]
        fig.add_trace(
            go.Box(
                y=r[metric_key], name=rule_label(rule), marker_color=rule_color(rule), boxpoints=False,
                line=dict(width=1.5), hovertemplate="%{y:.2f}×<extra>" + rule_label(rule) + "</extra>",
            )
        )
    what = "gross exposure" if metric_key == "peak_gross_leverage" else "effective leverage"
    _layout(fig, f"Peak {what} across rolling windows - {variant}", "Peak gross" if "gross" in metric_key
            else "Peak leverage", height=360, unified=False)
    fig.update_layout(showlegend=False)
    fig.update_yaxes(ticksuffix="×")
    return fig


# ---------------------------------------------------------------------------
# Withdrawals
# ---------------------------------------------------------------------------
def success_rate_chart(sweep: pd.DataFrame, variant_order: list[str], plan_rate: float | None = None,
                       cols: int = 3) -> go.Figure:
    """Success rate (y) against the withdrawal rate (x): one panel per portfolio, one line per rule.

    sweep: rows of variant, rule, rate (decimal) and success (share of windows that lasted).
    plan_rate (decimal) is marked on every panel.
    """
    variants = [v for v in variant_order if v in set(sweep["variant"])]
    cols = max(1, min(cols, len(variants)))
    rows = -(-len(variants) // cols)
    fig = make_subplots(rows=rows, cols=cols, subplot_titles=variants, shared_yaxes=True,
                        horizontal_spacing=0.04, vertical_spacing=0.18 / max(rows, 1))
    shown = set()
    for i, v in enumerate(variants):
        r, c = divmod(i, cols)
        sub = sweep[sweep["variant"] == v]
        for rule in sub["rule"].drop_duplicates():
            pts = sub[sub["rule"] == rule].sort_values("rate")
            label = rule_label(rule)
            fig.add_trace(go.Scatter(
                x=pts["rate"], y=pts["success"], name=label, mode="lines+markers", legendgroup=rule,
                showlegend=rule not in shown, line=dict(color=rule_color(rule), width=2), marker=dict(size=5),
                hovertemplate=f"%{{x:.1%}} a year: %{{y:.0%}} lasted<extra>{v}, {label}</extra>",
            ), row=r + 1, col=c + 1)
            shown.add(rule)
        if plan_rate is not None:
            fig.add_vline(x=plan_rate, line=dict(color=NEUTRAL, width=1, dash="dash"), row=r + 1, col=c + 1)
    _layout(fig, "Success rate by withdrawal rate (share of start months where the money lasted)", "",
            height=300 * rows + 90, unified=False)
    # legend on the right, so it can't collide with the panel titles along the top
    fig.update_layout(legend=dict(orientation="v", x=1.01, xanchor="left", y=1, yanchor="top",
                                  title=dict(text="Rule")), margin=dict(r=170, t=80))
    fig.update_xaxes(tickformat=".1%", showgrid=True, gridcolor=GRID, title="Withdrawal rate (a year)")
    fig.update_yaxes(tickformat=".0%", range=[-0.03, 1.03])
    if cols == 1:  # stacked panels: one axis title at the bottom, clear of the next panel's title
        for r in range(1, rows):
            fig.update_xaxes(title=None, row=r)
    fig.update_yaxes(title="Lasted", col=1)
    fig.update_annotations(font=dict(size=13))
    return fig


def value_paths_chart(result, rule: str, log: bool = True, real: bool = False, max_paths: int = 250,
                      step: int = 3) -> go.Figure:
    """Every window's portfolio value by years since its start: windows that lasted in gray, windows
    that ran out highlighted, and the median across windows in the rule's color.

    result: a batched RunResult (one run per start date) with a withdrawal phase. For readability at
    most `max_paths` windows of each kind are drawn (evenly spaced) at every `step`-th month; the
    median uses every window and month.
    """
    value = result.value
    n = result.n_months
    years = np.arange(n + 1) / 12.0
    pts = np.unique(np.r_[np.arange(0, n + 1, step), n])
    ran_out = result.depleted
    fig = go.Figure()
    for mask, name, color, opacity in [(~ran_out, "Lasted", NEUTRAL, 0.25), (ran_out, "Ran out", RAN_OUT, 0.55)]:
        idx = np.flatnonzero(mask)
        if not len(idx):
            continue
        keep = idx[np.unique(np.linspace(0, len(idx) - 1, min(max_paths, len(idx))).round().astype(int))]
        y = value[keep][:, pts]
        if log:
            y = np.where(y > 0, y, np.nan)
        x = np.tile(np.r_[years[pts], np.nan], len(keep))
        y = np.c_[y, np.full(len(keep), np.nan)].ravel()
        fig.add_trace(go.Scattergl(x=x, y=y, mode="lines", name=f"{name} ({mask.sum():,})", opacity=opacity,
                                   line=dict(color=color, width=1), hoverinfo="skip"))
    med = np.median(value, axis=0)
    fig.add_trace(_line(years, np.where(med > 0, med, np.nan) if log else med, f"Median, {rule_label(rule)}",
                        rule_color(rule), width=2.5, hover="$%{y:,.0f}"))
    s = result.withdraw_start
    if s:
        fig.add_vline(x=s / 12, line=dict(color=NEUTRAL, width=1, dash="dot"))
        fig.add_annotation(x=s / 12, y=1, yref="paper", text="withdrawals begin", showarrow=False,
                           xanchor="left", yanchor="top", font=dict(size=11))
    _layout(fig, "Portfolio value in every window" + (", inflation-adjusted" if real else ""),
            f"Value ({dollars(real)})", height=460, unified=False)
    fig.update_xaxes(title="Years since the start", showgrid=True, gridcolor=GRID)
    if log:
        _set_log_axis(fig, [value[value > 0]], _money_tick)
    else:
        fig.update_yaxes(tickprefix="$", tickformat="~s", rangemode="tozero")
    return fig


# ---------------------------------------------------------------------------
# Monte Carlo
# ---------------------------------------------------------------------------
def _rgba(color: str, alpha: float) -> str:
    r, g, b = (int(color.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
    return f"rgba({r},{g},{b},{alpha:g})"


def fan_chart(fan: pd.DataFrame, title: str, color: str, log: bool = True, real: bool = False,
              withdraw_start: int | None = None) -> go.Figure:
    """Value percentiles across resampled paths by years since the start: nested bands for the middle 90%
    and 50% of paths, the median, and what was put in.

    fan: `bt.montecarlo.fan_percentiles` (columns p5, p25, p50, p75, p95 and contributed, by month).
    color: one hue for the bands and the median. withdraw_start: the step withdrawals begin at.
    A log axis can't show 0 (paths that ran out), so those are drawn at its bottom edge, which is never
    lower than 1% of the money put in on the start date; the hover box keeps the real values.
    """
    years = fan.index.to_numpy() / 12.0
    cols = ["p5", "p25", "p50", "p75", "p95"]
    floor = 0.0
    if log:
        shown = fan[cols + ["contributed"]].to_numpy()
        low = float(shown[shown > 0].min())
        if (shown <= 0).any():
            low /= 2  # so running out shows as a drop
        floor = max(low, 0.01 * float(fan["contributed"].iloc[0]))
    fig = go.Figure()

    def edge(col, name, fill=None, alpha=0.0):
        fig.add_trace(go.Scatter(
            x=years, y=fan[col].clip(lower=floor), name=name, mode="lines", hoverinfo="skip",
            line=dict(color=_rgba(color, 0.55), width=0.75), fill=fill, fillcolor=_rgba(color, alpha) if fill else None,
            legendgroup=name, showlegend=bool(fill)))

    for lo_col, hi_col, name, alpha in [("p5", "p95", "Middle 90% of paths", 0.14),
                                        ("p25", "p75", "Middle 50% of paths", 0.24)]:
        edge(hi_col, name)  # the band's top edge, then its bottom edge filled up to it
        edge(lo_col, name, fill="tonexty", alpha=alpha)
    fig.add_trace(go.Scatter(x=years, y=fan["contributed"], name="Contributed", mode="lines", hoverinfo="skip",
                             line=dict(color=NEUTRAL, width=2, dash="dash")))
    # One hover label holds every value, highest percentile first (separate ones come out in trace order).
    words = {"p95": "95th percentile", "p75": "75th percentile", "p50": "<b>Median</b>", "p25": "25th percentile",
             "p5": "5th percentile", "contributed": "Contributed"}
    fig.add_trace(_line(years, fan["p50"].clip(lower=floor), "Median", color, width=2.5, customdata=fan[list(words)]))
    fig.data[-1].hovertemplate = "<br>".join(
        f"{w}: $%{{customdata[{i}]:,.0f}}" for i, w in enumerate(words.values())) + "<extra></extra>"
    if withdraw_start:
        fig.add_vline(x=withdraw_start / 12, line=dict(color=NEUTRAL, width=1, dash="dot"))
        fig.add_annotation(x=withdraw_start / 12, y=1, yref="paper", text="withdrawals begin", showarrow=False,
                           xanchor="left", yanchor="top", font=dict(size=11))
    _layout(fig, title, f"Value ({dollars(real)})", height=480)
    fig.update_xaxes(title="Years since the start", showgrid=True, gridcolor=GRID, range=[0, years[-1]],
                     unifiedhovertitle=dict(text="Year %{x:.1f}"))
    if log:
        shown = fan[cols + ["contributed"]].clip(lower=floor)
        _set_log_axis(fig, [shown], _money_tick)
        lo, hi = np.log10(floor), np.log10(shown.to_numpy().max())
        fig.update_yaxes(range=[lo - 0.02 * (hi - lo), hi + 0.04 * (hi - lo)])
    else:
        fig.update_yaxes(tickprefix="$", tickformat="~s", rangemode="tozero")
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


def tracking_chart(report, fund: str | None = None) -> go.Figure:
    """Simulated vs. actual growth of $1 (log), single axis."""
    fig = go.Figure()
    fig.add_trace(_line(report.actual_level.index, report.actual_level, "Actual", SERIES[0], hover="%{y:,.2f}"))
    fig.add_trace(_line(report.sim_level.index, report.sim_level, "Simulated", SERIES[1], dash="dot", hover="%{y:,.2f}"))
    _layout(fig, f"{fund + ' growth' if fund else 'Growth'} of $1: simulated vs. actual (log scale)", "Growth of $1",
            height=400)
    _set_log_axis(fig, [report.actual_level, report.sim_level], lambda v: f"${v:g}")
    return fig


def yearly_inflation(inflation: pd.Series, estimated: pd.DatetimeIndex | None = None) -> pd.DataFrame:
    """Calendar-year CPI inflation from monthly changes.

    Columns: `inflation` (compounded over the year's months), `months` (months with data)
    and `estimated` (months filled at the fallback rate or interpolated).
    """
    pi = inflation.dropna()
    g = (1.0 + pi).groupby(pi.index.year)
    out = pd.DataFrame({"inflation": g.prod() - 1.0, "months": g.size()})
    years = pd.Series(pd.DatetimeIndex(estimated if estimated is not None else []).year)
    out["estimated"] = years.value_counts().reindex(out.index).fillna(0).astype(int)
    out.index.name = "year"
    return out


def _year_note(months: int, estimated: int) -> str:
    parts = []
    if months < 12:
        parts.append(f"{months} months so far")
    if estimated:
        parts.append(f"{estimated} month{'s' if estimated > 1 else ''} estimated")
    return f" ({', '.join(parts)})" if parts else ""


def inflation_chart(inflation: pd.Series, estimated: pd.DatetimeIndex | None = None) -> go.Figure:
    """Yearly CPI inflation as bars. Partial years and years with estimated months are gray."""
    yr = yearly_inflation(inflation, estimated)
    gray = (yr["months"] < 12) | (yr["estimated"] > 0)
    fig = go.Figure(go.Bar(
        x=yr.index, y=yr["inflation"], name="CPI inflation",
        marker=dict(color=[NEUTRAL if g else SERIES[1] for g in gray], line=dict(width=0)),
        customdata=[_year_note(m, e) for m, e in zip(yr["months"], yr["estimated"])],
        hovertemplate="%{x}: %{y:.1%}%{customdata}<extra></extra>",
    ))
    fig.add_hline(y=0, line=dict(color=AXIS, width=1))
    _layout(fig, "Yearly inflation (CPI-U, December to December)", "Inflation", height=340, unified=False)
    fig.update_layout(showlegend=False, bargap=0.15)
    fig.update_yaxes(tickformat=".0%")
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


def fmt_chance(x: float) -> str:
    """A share of paths: '63%', and '<1%' / '>99%' instead of a rounded 0% or 100%."""
    if not np.isfinite(x):
        return "-"
    if 0 < x < 0.005:
        return "<1%"
    return ">99%" if 0.995 < x < 1 else f"{x:.0%}"


FORMATTERS = {
    "final_value": fmt_money,
    "contributed": fmt_money,
    "multiple": lambda x: f"{x:.2f}×",
    "irr": lambda x: f"{x:.1%}",
    "twr_cagr": lambda x: f"{x:.1%}",
    "max_drawdown": lambda x: f"{x:.0%}",
    "max_drawdown_monthly": lambda x: f"{x:.0%}",
    "peak_leverage": lambda x: f"{x:.2f}×",
    "peak_gross_leverage": lambda x: f"{x:.2f}×",
    "costs_paid": fmt_money,
    "cost_share": lambda x: f"{x:.2%}",
    "turnover": lambda x: f"{x:.1%}",
    "success": lambda x: f"{x:.0%}",
    "years_lasted": lambda x: f"{x:.1f} yrs",
    "retire_value": fmt_money,
    "lowest_value": fmt_money,
    "total_withdrawn": fmt_money,
    "depleted_at": lambda d: "-" if pd.isna(d) else f"{pd.Timestamp(d):%b %Y}",
    "final_after_tax": fmt_money,
    "multiple_after_tax": lambda x: f"{x:.2f}×",
    "irr_after_tax": lambda x: f"{x:.1%}",
    "taxes_paid": fmt_money,
    "final_tax": fmt_money,
    "tax_drag": lambda x: "-" if pd.isna(x) else f"{x:.2%}",
    "reach_target": fmt_chance,
    "end_below": fmt_chance,
    "vs_month_end": lambda x: "-" if pd.isna(x) else ("same" if abs(x) < 5e-4 else f"{x:+.1%}"),
    "vs_monthly": lambda x: "-" if pd.isna(x) else ("same" if abs(x) < 5e-4 else f"{x:+.1%}"),
    "head_start": lambda x: "-" if pd.isna(x) else ("none" if abs(x) < 5e-5 else f"{x:+.2%}"),
}


# ---------------------------------------------------------------------------
# HTML pieces (styled by ui/style.css; colors are palette slots or derived from
# the page's text color, so they work in light and dark themes)
# ---------------------------------------------------------------------------
def term_html(label: str, help_text: str, *, align: str = "left") -> str:
    """A technical term with a dotted underline; its plain-language help shows on hover or focus."""
    return (f'<span class="ep-term ep-tip-{align}" tabindex="0" data-tip="{escape(help_text, quote=True)}">'
            f"{escape(label)}</span>")


def mix_bar_html(weights: dict[str, float], fund_order: list[str], labels: dict[str, str]) -> str:
    """Stacked bar of a portfolio's target mix with a legend; each fund's description on hover."""
    total = sum(weights.values()) or 1.0
    segs, keys = [], []
    for f, w in weights.items():
        pct = 100.0 * w / total
        color = slot_color(f, fund_order)
        tip = escape(f"{f}: {labels.get(f, '')} ({w:g}%)", quote=True)
        segs.append(f'<div class="ep-seg" style="flex:{pct:.6f};background:{color}" title="{tip}"></div>')
        keys.append(f'<span class="ep-key" title="{escape(labels.get(f, ""), quote=True)}">'
                    f'<span class="ep-dot" style="background:{color}"></span>{escape(f)} '
                    f'<span class="ep-num">{w:g}%</span></span>')
    alt = escape(", ".join(f"{f} {w:g}%" for f, w in weights.items()), quote=True)
    return (f'<div class="ep-mix"><div class="ep-bar" role="img" aria-label="{alt}">{"".join(segs)}</div>'
            f'<div class="ep-keys">{"".join(keys)}</div></div>')


def results_table_html(rows: list[dict], metrics: list[str], real: bool = False, first_col: str = "Rule") -> str:
    """Rule-by-rule results: name, plain hint and color swatch, then large tabular numerals.

    rows: dicts with "name", "hint", optionally "color" (no swatch without it) and one value per metric key.
    Column headers keep the technical term and say which dollars they show (`real`);
    the plain explanation is the hover tip. `first_col` heads the name column.
    """
    head = [f'<th class="ep-rule-col" scope="col">{escape(first_col)}</th>']
    for i, m in enumerate(metrics):
        t = metric(m, real)
        head.append(f'<th scope="col">{term_html(t.label, t.help, align="right" if i >= len(metrics) - 2 else "center")}</th>')
    body = []
    for r in rows:
        cells = [
            '<th scope="row" class="ep-rule-col"><span class="ep-rule-cell">'
            + (f'<span class="ep-swatch" style="background:{r["color"]}"></span>' if r.get("color") else "")
            + f'<span><span class="ep-rule-name">{escape(r["name"])}</span>'
            f'<span class="ep-hint">{escape(r["hint"])}</span></span></span></th>'
        ]
        for m in metrics:
            v = r[m]
            cls = "ep-num ep-loss" if m.startswith("max_drawdown") and v < 0 else "ep-num"
            cells.append(f'<td class="{cls}">{FORMATTERS[m](v)}</td>')
        body.append(f"<tr>{''.join(cells)}</tr>")
    return (f'<div class="ep-table-wrap"><table class="ep-results"><thead><tr>{"".join(head)}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></div>')


def takeaway_html(text: str) -> str:
    return f'<p class="ep-takeaway">{escape(text)}</p>'
