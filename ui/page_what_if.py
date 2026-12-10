"""What if I'd started in…? One portfolio, one start month, every selected rule."""
import streamlit as st

from bt import charts, glossary, narrative
from bt.portfolios import effective_leverage
from ui import state as S

S.page_header("What if I'd started in…?", "One portfolio, one start month, every rebalancing rule side by side.")
S.broken_portfolios_note()
ports = S.runnable()
if not ports:
    st.info("No portfolio is ready to run. Fix one on the Portfolios page.")
    st.stop()

c1, c2, c3 = st.columns([1.2, 1, 1.6])
with c1:
    variant = S.choose("Portfolio", list(ports), key="single_variant")
start, horizon = S.start_horizon(c2, c3)
specs = S.rule_picker()
if not specs:
    st.info("Pick at least one rebalancing rule above.")
    st.stop()

weights = ports[variant]
S.check_plan()
real = S.real_mode()
single_fund = len(weights) == 1
if single_fund:  # every rule gives the same result: run one, label it "any rule"
    specs = specs[:1]
out = S.single_runs(variant, weights, start, horizon, specs, real)
if not out:
    st.stop()
frames, paths, sums = out
if single_fund:
    frames, paths, sums = ({charts.ANY_RULE: next(iter(d.values()))} for d in (frames, paths, sums))
end = next(iter(frames.values())).index[-1]
target_lev = effective_leverage(weights, S.LEVERAGE)

left, right = st.columns([3, 2], gap="large")
with left:
    inflation = S.run_inflation(start, horizon) if real else None
    withdraw = S.withdraw_phrase() if S.withdrawing() else None
    S.takeaway(narrative.single_run(variant, start, end, sums, target_lev, inflation, withdraw))
with right:
    st.html(f'<p class="ep-meta">{variant} target mix</p>')
    S.mix_summary(weights)



def hint(rule: str) -> str:
    if rule == charts.ANY_RULE:
        return "A single fund is always at its target weight, so every rule gives the same result."
    return glossary.rule_hint_from_name(rule)


rows = [dict(name=charts.rule_label(r), hint=hint(r), color=charts.rule_color(r), **sums[r]) for r in sums]
table_metrics = ["final_value", "multiple", "irr", "twr_cagr", "max_drawdown", "peak_leverage"]
if S.has_inverse(weights):  # gross exposure only differs from net leverage with an inverse fund
    table_metrics.append("peak_gross_leverage")
costs_on = bool(S.cost_key(weights))
if costs_on:
    table_metrics += ["costs_paid", "turnover"]
first = next(iter(sums.values()))
if S.withdrawing():  # what matters once you withdraw: did it last, what it paid, how low it got
    table_metrics = ["final_value", "depleted_at", "years_lasted", "total_withdrawn", "lowest_value", "irr",
                     "max_drawdown"] + (["costs_paid"] if costs_on else [])
st.html(charts.results_table_html(rows, table_metrics, real=real))
plan_note = (f" Withdrawals of {S.withdraw_phrase()} began in {first['withdraw_start']:%b %Y}."
             if S.withdrawing() else "")
st.caption(
    f"{start:%b %Y} to {end:%b %Y}. You put in {narrative.money(first['contributed'])} in total.{plan_note} Amounts "
    f"are in {glossary.dollars_phrase(real)}, {S.costs_phrase(costs_on)}. Hover a column name for what it means."
)

_, c2 = st.columns([4, 1])
log_scale = c2.toggle("Log scale", value=True, help=glossary.TERMS["log_scale"].help)
st.plotly_chart(charts.value_chart(frames, log=log_scale, real=real, withdraw_start=first.get("withdraw_start")),
                width="stretch")
st.plotly_chart(charts.drawdown_chart(paths), width="stretch")
wrule = st.segmented_control("Weights over time for", list(frames), format_func=charts.rule_label,
                             default=list(frames)[0], required=True, key="weights_rule")
st.plotly_chart(charts.weights_area(frames[wrule], list(weights), S.FUND_ORDER, wrule), width="stretch")
