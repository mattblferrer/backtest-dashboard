"""Leverage creep: how far each rule lets a leveraged (or inverse) fund drift from its target."""
import streamlit as st

from bt import charts, glossary, narrative
from bt.portfolios import effective_leverage
from ui import state as S

S.page_header(
    "Leverage creep",
    "When a leveraged fund outruns the rest, rules that never sell let its share, and the whole "
    "portfolio's effective leverage, keep climbing. This page shows how far each rule lets that go.",
)
S.broken_portfolios_note()
lev_ports = {n: w for n, w in S.runnable().items() if S.is_leveraged(w)}
if not lev_ports:
    st.info("None of your portfolios holds a leveraged or inverse fund. Add one (for example TQQQ) on the "
            "Portfolios page.")
    st.stop()

c1, c2, c3 = st.columns([1.2, 1, 1.6])
with c1:
    variant = S.choose("Portfolio", list(lev_ports), key="lev_variant",
                       default=next((n for n, w in lev_ports.items() if len(w) > 1), None),  # a single fund can't drift
                       help="Only portfolios with a leveraged or inverse fund.")
start, horizon = S.start_horizon(c2, c3)
specs = S.rule_picker()
if not specs:
    st.info("Pick at least one rebalancing rule above.")
    st.stop()

weights = lev_ports[variant]
funds = list(weights)
total = sum(weights.values())
target_lev = effective_leverage(weights, S.LEVERAGE)
lev_fund = max((f for f in funds if S.LEVERAGE.get(f, 1) != 1), key=lambda f: weights[f])
fund_target = weights[lev_fund] / total
inverse = S.has_inverse(weights)
gross_target = S.gross_exposure(weights) if inverse else None
if inverse:
    g, inv = glossary.TERMS["gross_exposure"], glossary.TERMS["inverse_fund"]
    st.info(f"**{variant} holds an inverse fund**, so its net leverage ({target_lev:.2f}×) understates how much "
            f"market exposure it carries. Gross exposure is {gross_target:.2f}×. {g.help} {inv.help}",
            icon=":material/swap_vert:")

S.check_plan(weights)
real = S.real_mode()  # leverage doesn't depend on it, but sharing the mode reuses cached runs
out = S.single_runs(variant, weights, start, horizon, specs, real)
if out:
    frames = out[0]
    S.takeaway(narrative.leverage(variant, target_lev, frames, lev_fund, fund_target, gross_target))
    S.plot(charts.leverage_chart(frames, target_lev, gross_target), width="stretch")
    S.plot(charts.fund_weight_chart(frames, lev_fund, fund_target), width="stretch")

st.subheader("Across every start date")
window_years = S.window_picker()
results, overlap = S.rolling_results({variant: weights}, specs, window_years, real)
S.short_history_note({variant: weights}, overlap, window_years)
if not results.empty:
    results = S.dedupe_single_fund(results)
    S.plot(charts.peak_leverage_box(results, variant), width="stretch")
    if inverse:
        S.plot(charts.peak_leverage_box(results, variant, "peak_gross_leverage"), width="stretch")
    st.caption("Each box is the spread of peak effective leverage across all windows: the box covers the middle "
               "half of windows and the whiskers the rest, up to 1.5 times the box height.")
