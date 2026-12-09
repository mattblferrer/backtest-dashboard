"""Leverage creep: how far each rule lets a leveraged fund drift above its target."""
import streamlit as st

from bt import charts, narrative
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
    st.info("None of your portfolios holds a leveraged fund. Add one (for example TQQQ) on the Portfolios page.")
    st.stop()

c1, c2, c3 = st.columns([1.2, 1, 1.6])
with c1:
    variant = S.choose("Portfolio", list(lev_ports), key="lev_variant", help="Only portfolios with a leveraged fund.")
start, horizon = S.start_horizon(c2, c3)
specs = S.rule_picker()
if not specs:
    st.info("Pick at least one rebalancing rule above.")
    st.stop()

weights = lev_ports[variant]
funds = list(weights)
total = sum(weights.values())
target_lev = effective_leverage(weights, S.LEVERAGE)
lev_fund = max((f for f in funds if S.LEVERAGE.get(f, 1) > 1), key=lambda f: weights[f])
fund_target = weights[lev_fund] / total

real = S.real_mode()  # leverage doesn't depend on it, but sharing the mode reuses cached runs
out = S.single_runs(variant, weights, start, horizon, specs, real)
if out:
    frames, _, _ = out
    S.takeaway(narrative.leverage(variant, target_lev, frames, lev_fund, fund_target))
    st.plotly_chart(charts.leverage_chart(frames, target_lev), width="stretch")
    st.plotly_chart(charts.fund_weight_chart(frames, lev_fund, fund_target), width="stretch")

st.subheader("Across every start date")
window_years = S.window_picker()
results, _ = S.rolling_results({variant: weights}, specs, window_years, real)
if results.empty:
    st.info(f"{variant} doesn't have {window_years} years of history.")
else:
    st.plotly_chart(charts.peak_leverage_box(results, variant), width="stretch")
    st.caption("Each box is the spread of peak effective leverage across all windows: the box covers the middle "
               "half of windows and the whiskers the rest, up to 1.5 times the box height.")
