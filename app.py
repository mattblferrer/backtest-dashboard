"""Backtest Dashboard - Streamlit UI.

Run:  streamlit run app.py
All finance logic lives in bt/; this file only wires inputs to it and renders results.
"""
from __future__ import annotations

import copy
import datetime as dt

import pandas as pd
import streamlit as st

from bt import charts
from bt.config import cache_dir, load_portfolios, load_settings
from bt.data import build_fund
from bt.engine import ContributionSchedule, daily_path, load_market, month_end_label, normalize_targets, run_single
from bt.letf import actual_returns, simulate_fund, tracking_report
from bt.metrics import max_drawdown, summarize
from bt.rolling import METRIC_LABELS, crash_overlap, percentile_table, run_rolling
from bt.rules import make_rule

st.set_page_config(page_title="Backtest Dashboard", page_icon="📈", layout="wide")

SETTINGS = load_settings()
PORTFOLIOS = load_portfolios()
VARIANT_ORDER = list(PORTFOLIOS)
FUND_ORDER = list(SETTINGS["funds"])
DEFAULTS = SETTINGS["defaults"]


# ---------------------------------------------------------------------------
# Cached computation
# ---------------------------------------------------------------------------
def letf_settings(er: float, spread: float, fallback: float) -> dict:
    s = copy.deepcopy(SETTINGS)
    s["letf"]["TQQQ"]["expense_ratio"] = er
    s["letf"]["TQQQ"]["borrow_spread"] = spread
    s["letf"]["borrow_rate"]["fallback"] = fallback
    return s


def data_stamp() -> float:
    """Latest cache-file modification time: part of every cache key so refreshed data recomputes."""
    files = list(cache_dir(SETTINGS).glob("*.parquet"))
    return max((f.stat().st_mtime for f in files), default=0.0)


@st.cache_resource(show_spinner="Loading and splicing price data...", max_entries=4)
def get_market(letf_key: tuple, stamp: float):
    return load_market(letf_settings(*letf_key))


@st.cache_resource(show_spinner=False, max_entries=8)
def get_spliced(fund: str, letf_key: tuple, stamp: float):
    return build_fund(fund, letf_settings(*letf_key))


@st.cache_data(show_spinner="Validating the TQQQ simulation...", max_entries=4)
def get_tracking(letf_key: tuple, stamp: float):
    s = letf_settings(*letf_key)
    sim = simulate_fund("TQQQ", s)
    act = actual_returns("TQQQ", s)
    return tracking_report(sim[sim.index >= act.index[0]], act)


def build_rule(spec: tuple):
    kind, params = spec
    return make_rule(kind, **dict(params))


@st.cache_data(show_spinner="Running rolling windows...", max_entries=8)
def get_rolling(letf_key: tuple, stamp: float, variants: tuple, rule_specs: tuple, years: int, sched: tuple):
    market = get_market(letf_key, stamp)
    ports = {v: PORTFOLIOS[v] for v in variants}
    rules = [build_rule(r) for r in rule_specs]
    res = run_rolling(market, ports, rules, years, ContributionSchedule(*sched))
    overlap = crash_overlap(market, ports, years, SETTINGS["crashes"])
    return res, overlap


@st.cache_data(show_spinner="Simulating...", max_entries=64)
def get_single(letf_key: tuple, stamp: float, variant: str, rule_spec: tuple, start: pd.Timestamp, years: int, sched: tuple):
    market = get_market(letf_key, stamp)
    schedule = ContributionSchedule(*sched)
    res = run_single(market, PORTFOLIOS[variant], start, years, schedule, build_rule(rule_spec))
    frame = res.frame()
    path = daily_path(market, res)
    summary = summarize(res, schedule).iloc[0].to_dict()
    summary["max_drawdown_monthly"] = summary["max_drawdown"]
    summary["max_drawdown"] = float(max_drawdown(path["nav"].to_numpy()))
    return frame, path, summary


def dedupe_single_fund(results: pd.DataFrame) -> pd.DataFrame:
    """Single-fund variants give identical results under every rule: keep one row, labelled 'any rule'."""
    single = [v for v in results["variant"].unique() if len(PORTFOLIOS[v]) == 1]
    if not single:
        return results
    keep = ~results["variant"].isin(single) | (results["rule"] == results["rule"].iloc[0])
    out = results[keep].copy()
    out.loc[out["variant"].isin(single), "rule"] = charts.ANY_RULE
    return out


def format_table(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    for col in out.columns:
        metric = col[0] if isinstance(col, tuple) else col
        if metric in charts.FORMATTERS:
            out[col] = out[col].map(charts.FORMATTERS[metric])
    return out


def nice_rule(name: str) -> str:
    return charts.rule_label(name)


def table_height(n_rows: int, header_rows: int = 1) -> int:
    return 35 * (n_rows + header_rows) + 3


# ---------------------------------------------------------------------------
# Sidebar
# ---------------------------------------------------------------------------
sb = st.sidebar
sb.title("Inputs")

variants = sb.multiselect("Portfolios", VARIANT_ORDER, default=VARIANT_ORDER)
with sb.expander("Allocations", expanded=False):
    alloc = pd.DataFrame(PORTFOLIOS).fillna(0).reindex(FUND_ORDER).loc[lambda d: d.sum(axis=1) > 0]
    st.dataframe(alloc.map(lambda x: f"{x:g}%" if x else ""), width="stretch")
    st.caption("Edit config/portfolios.yaml to add or change portfolios.")

sb.subheader("Rebalancing rules")
rule_kinds = sb.multiselect(
    "Rules", charts.RULE_KINDS, default=charts.RULE_KINDS, format_func=lambda k: charts.RULE_LABELS[k]
)
rd = DEFAULTS["rules"]
freq = sb.selectbox("Calendar frequency", ["monthly", "quarterly", "yearly"],
                    index=["monthly", "quarterly", "yearly"].index(rd["calendar"]["freq"]), disabled="calendar" not in rule_kinds)
c1, c2 = sb.columns(2)
band_abs = c1.number_input("Band ± pp", 0.0, 50.0, float((rd["band"]["abs_band"] or 0) * 100), 1.0,
                           disabled="band" not in rule_kinds, help="Absolute drift in percentage points. 0 = off.")
band_rel = c2.number_input("Band ± % of target", 0.0, 500.0, float((rd["band"]["rel_band"] or 0) * 100), 5.0,
                           disabled="band" not in rule_kinds, help="Drift relative to the fund's target. 0 = off.")
hyb_k = sb.slider("Hybrid k (sell above k × target)", 1.0, 3.0, float(rd["hybrid"]["k"]), 0.05,
                  disabled="hybrid" not in rule_kinds)
if "band" in rule_kinds and band_abs == 0 and band_rel == 0:
    sb.warning("Band rule needs at least one band; using ±5pp.")
    band_abs = 5.0

rule_specs = []
for kind in rule_kinds:
    params = {
        "calendar": {"freq": freq},
        "band": {"abs_band": band_abs / 100 if band_abs else None, "rel_band": band_rel / 100 if band_rel else None},
        "hybrid": {"k": hyb_k},
    }.get(kind, {})
    rule_specs.append((kind, tuple(sorted(params.items()))))
rule_specs = tuple(rule_specs)

sb.subheader("Contributions")
initial = sb.number_input("Initial lump sum ($)", 0, 10_000_000, int(DEFAULTS["initial"]), 1000)
monthly = sb.number_input("Monthly contribution ($)", 0, 1_000_000, int(DEFAULTS["monthly"]), 50)
step = sb.number_input("Yearly increase in monthly ($)", 0, 100_000, int(DEFAULTS["yearly_step"]), 25)
sched = (float(initial), float(monthly), float(step))

sb.subheader("Single run")
start_input = sb.date_input("Start month", dt.date(1996, 12, 31), min_value=dt.date(1926, 8, 1),
                            max_value=dt.date.today(), help="Snapped to the month-end.")
horizon = sb.slider("Horizon (years)", 1, 60, 20)
start = month_end_label([start_input])[0]

sb.subheader("Rolling windows")
window_years = sb.radio("Window length (years)", DEFAULTS["window_years"], horizontal=True)

with sb.expander("Leveraged ETF assumptions"):
    tq = SETTINGS["letf"]["TQQQ"]
    er = st.number_input("TQQQ expense ratio (%)", 0.0, 5.0, tq["expense_ratio"] * 100, 0.01, format="%.2f")
    spread = st.number_input("Borrow spread over T-bill (%)", -5.0, 5.0, tq["borrow_spread"] * 100, 0.01, format="%.2f")
    fallback = st.number_input("Fallback borrow rate (%)", 0.0, 20.0, SETTINGS["letf"]["borrow_rate"]["fallback"] * 100, 0.25,
                               format="%.2f", help="Used only where FRED DTB3 has no data.")
    st.caption("Simulated daily return = L × index − ER/252 − (L−1) × (T-bill + spread)/252")
letf_key = (er / 100, spread / 100, fallback / 100)

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
stamp = data_stamp()
market = get_market(letf_key, stamp)

st.title("Backtest Dashboard")
st.caption(
    f"Monthly data {market.monthly.index[0]:%b %Y} - {market.monthly.index[-1]:%b %Y}. "
    "Pre-launch history uses proxies (see Data check). Nominal dollars, no taxes or trading costs."
)

if not variants or not rule_specs:
    st.info("Pick at least one portfolio and one rule in the sidebar.")
    st.stop()

# key + on_change="rerun" enables tab.open, so only the visible tab computes anything.
tab_single, tab_rolling, tab_lev, tab_data = st.tabs(
    ["Single run", "Rolling", "Leverage drift", "Data check"], key="main_tab", on_change="rerun"
)


def single_runs(variant: str):
    """Run every selected rule for one variant; returns (frames, paths, summaries) or None if the start is invalid."""
    funds = list(PORTFOLIOS[variant])
    valid = market.valid_starts(funds, horizon * 12)
    if start not in valid:
        if len(valid):
            st.warning(
                f"**{variant}** can't start at {start:%b %Y} for {horizon} years. "
                f"Valid start months: {valid[0]:%b %Y} - {valid[-1]:%b %Y}."
            )
        else:
            st.warning(f"Not enough data for a {horizon}-year run of **{variant}**.")
        return None
    frames, paths, sums = {}, {}, {}
    for spec in rule_specs:
        name = repr(build_rule(spec))
        frames[name], paths[name], sums[name] = get_single(letf_key, stamp, variant, spec, start, horizon, sched)
    return frames, paths, sums


# ---------------------------------------------------------------------------
# Tab 1: single run
# ---------------------------------------------------------------------------
with tab_single:
    if tab_single.open:
        c1, c2 = st.columns([2, 1])
        variant = c1.selectbox("Portfolio", variants, key="single_variant",
                               index=0)
        log_scale = c2.toggle("Log scale", value=True)
        out = single_runs(variant)
        if out:
            frames, paths, sums = out
            table = pd.DataFrame(sums).T[["final_value", "contributed", "multiple", "irr", "twr_cagr", "max_drawdown", "peak_leverage"]]
            table.index = [charts.rule_label(r) for r in table.index]
            table.columns = ["Final value", "Contributed", "Final ÷ contributed", "IRR", "TWR CAGR", "Max drawdown (daily)", "Peak leverage"]
            fmt = dict(zip(table.columns, ["final_value", "contributed", "multiple", "irr", "twr_cagr", "max_drawdown", "peak_leverage"]))
            st.dataframe(table.apply(lambda col: col.map(charts.FORMATTERS[fmt[col.name]])), width="stretch")
            if len(PORTFOLIOS[variant]) == 1:
                st.info("Single-fund portfolio: every rule gives the same result.")
            st.caption(f"{start:%b %Y} → {frames[next(iter(frames))].index[-1]:%b %Y}. "
                       "IRR is money-weighted (your actual return on contributions); TWR CAGR ignores contribution timing.")

            st.plotly_chart(charts.value_chart(frames, log=log_scale), width="stretch")
            st.plotly_chart(charts.drawdown_chart(paths), width="stretch")
            wrule = st.radio("Weights for rule", list(frames), horizontal=True, format_func=charts.rule_label)
            st.plotly_chart(charts.weights_area(frames[wrule], list(PORTFOLIOS[variant]), FUND_ORDER, wrule), width="stretch")

# ---------------------------------------------------------------------------
# Tab 2: rolling
# ---------------------------------------------------------------------------
with tab_rolling:
    if tab_rolling.open:
        results, overlap = get_rolling(letf_key, stamp, tuple(variants), rule_specs, int(window_years), sched)
        if results.empty:
            st.warning(f"No portfolio has {window_years} years of data.")
        else:
            shown = dedupe_single_fund(results)

            st.subheader(f"{window_years}-year windows, every monthly start")
            min_ind = int(overlap["independent_windows"].min())
            st.warning(
                f"**These windows overlap heavily.** Consecutive start months share {window_years * 12 - 1} of "
                f"{window_years * 12} months, so hundreds of windows hold only about {min_ind}-"
                f"{int(overlap['independent_windows'].max())} independent stretches of history. "
                "Percentiles describe *where you entered* one shared history, not independent outcomes.",
                icon="⚠️",
            )
            ov = overlap.copy()
            crash_cols = list(SETTINGS["crashes"])
            for c in crash_cols:
                ov[c] = [f"{n} ({n / w:.0%})" if w else "-" for n, w in zip(overlap[c], overlap["windows"])]
            ov = ov.rename(columns={"windows": "Windows", "first_start": "First start", "last_start": "Last start",
                                    "independent_windows": "≈ Independent"})
            st.caption("Windows per portfolio and how many include each crash:")
            st.dataframe(ov, width="stretch", height=table_height(len(ov)))

            st.subheader("Percentiles across windows")
            metric_choices = ["multiple", "final_value", "irr", "max_drawdown", "peak_leverage", "twr_cagr"]
            metrics = st.multiselect("Metrics", metric_choices, default=["multiple", "irr", "max_drawdown", "peak_leverage"],
                                     format_func=METRIC_LABELS.get)
            if metrics:
                tab = percentile_table(shown, metrics)
                tab.index = pd.MultiIndex.from_tuples([(v, nice_rule(r)) for v, r in tab.index], names=["Portfolio", "Rule"])
                tab = format_table(tab)
                tab.columns = pd.MultiIndex.from_tuples(
                    [("Windows" if m == "windows" else METRIC_LABELS.get(m, m), p) for m, p in tab.columns]
                )
                st.dataframe(tab, width="stretch", height=table_height(len(tab), 2))
                st.caption("For max drawdown, p5 is the worst 5% of windows (most negative). Final value is in nominal dollars.")

            _, c2 = st.columns([3, 1])
            box_log = c2.toggle("Log scale ", value=True, key="box_log")
            st.plotly_chart(charts.multiple_box(shown, VARIANT_ORDER, log=box_log), width="stretch")
            st.plotly_chart(charts.median_vs_p5_scatter(shown, VARIANT_ORDER), width="stretch")

            with st.expander("Download all window results"):
                st.download_button("CSV", results.to_csv(index=False).encode(), f"rolling_{window_years}y.csv", "text/csv")

# ---------------------------------------------------------------------------
# Tab 3: leverage drift
# ---------------------------------------------------------------------------
with tab_lev:
    if tab_lev.open:
        lev_variants = [v for v in variants if any(market.leverage.get(f, 1) > 1 for f in PORTFOLIOS[v])]
        if not lev_variants:
            st.info("None of the selected portfolios holds a leveraged fund.")
        else:
            variant_l = st.selectbox("Portfolio", lev_variants, key="lev_variant")
            funds, targets = normalize_targets(PORTFOLIOS[variant_l])
            lev = market.leverage[funds].to_numpy()
            target_lev = float(targets @ lev)
            lev_fund = next(f for f in funds if market.leverage[f] > 1)
            st.caption(
                f"Target effective leverage {target_lev:.2f}x. Buy-only never sells, so when {lev_fund} outruns the rest "
                "its weight (and the portfolio's leverage) keeps climbing; only contributions pull it back."
            )
            out = single_runs(variant_l)
            if out:
                frames, _, _ = out
                st.plotly_chart(charts.leverage_chart(frames, target_lev), width="stretch")
                st.plotly_chart(charts.fund_weight_chart(frames, lev_fund, float(targets[funds.index(lev_fund)])), width="stretch")
            results_l, _ = get_rolling(letf_key, stamp, tuple(variants), rule_specs, int(window_years), sched)
            if not results_l.empty and variant_l in set(results_l["variant"]):
                st.plotly_chart(charts.peak_leverage_box(results_l, variant_l), width="stretch")

# ---------------------------------------------------------------------------
# Tab 4: data check
# ---------------------------------------------------------------------------
with tab_data:
    if tab_data.open:
        st.subheader("Spliced series")
        fund = st.selectbox("Fund", FUND_ORDER, index=FUND_ORDER.index("TQQQ"))
        s = get_spliced(fund, letf_key, stamp)
        st.plotly_chart(charts.spliced_chart(s), width="stretch")
        seg = pd.DataFrame(
            [(src, a.date(), b.date(), "real fund" if i == len(s.segments) - 1 else "proxy")
             for i, (src, a, b) in enumerate(s.segments)],
            columns=["Source", "From", "To", "Type"],
        )
        st.dataframe(seg, width="stretch", hide_index=True)
        src_cfg = SETTINGS["sources"]
        notes = [f"`{k}`: {v['dividend_yield']:.1%}/yr assumed dividends added" for k, v in src_cfg.items()
                 if v["type"] == "yahoo_index" and k in [x[0] for x in s.segments]]
        if notes:
            st.caption("Price-only index links: " + "; ".join(notes))

        st.subheader("TQQQ: simulated vs. actual")
        rep = get_tracking(letf_key, stamp)
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Tracking difference", f"{rep.tracking_difference:+.2%}/yr", help="Simulated CAGR minus actual CAGR")
        m2.metric("Tracking error", f"{rep.tracking_error:.2%}/yr")
        m3.metric("Simulated CAGR", f"{rep.sim_cagr:.2%}")
        m4.metric("Actual CAGR", f"{rep.actual_cagr:.2%}")
        st.caption(f"{rep.start:%d %b %Y} - {rep.end:%d %b %Y} ({rep.years:.1f} yrs). Rolling 1-year gap "
                   f"{rep.gap_1y_min:+.1%} to {rep.gap_1y_max:+.1%}. Change assumptions in the sidebar to recalibrate.")
        st.plotly_chart(charts.tracking_chart(rep), width="stretch")
        st.plotly_chart(charts.tracking_ratio_chart(rep), width="stretch")

st.divider()
st.caption("Historical simulation, not a forecast or advice.")
