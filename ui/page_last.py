"""Will it last? The plan's withdrawals from every start month: how often the money lasted."""
import pandas as pd
import streamlit as st

from bt import charts, glossary, narrative
from bt.rolling import withdrawal_table
from ui import state as S

S.page_header(
    "Will it last?",
    "Your plan's withdrawals, run from every start month with enough history: how often the money lasted, "
    "how soon it ran out when it didn't, and how low it got.",
)
S.broken_portfolios_note()
ports = S.runnable()
if not ports:
    st.info("No portfolio is ready to run. Fix one on the Portfolios page.")
    st.stop()

if not S.withdrawing():
    st.info(
        "This page needs a withdrawal phase. Turn on **Then withdraw** in Your plan, or use the button below. "
        "It starts with the classic “4% rule”: withdraw 4% of the starting value a year, raised with inflation, "
        "for 30 years, straight from the initial lump sum.",
        icon=":material/savings:",
    )
    st.button("Turn on withdrawals", type="primary", on_click=lambda: st.session_state.update(withdraw_on=True))
    st.stop()

if "last_variants" not in st.session_state:
    st.session_state["last_variants"] = list(ports)
else:
    st.session_state["last_variants"] = [v for v in st.session_state["last_variants"] if v in ports]
st.pills("Portfolios", list(ports), selection_mode="multi", key="last_variants",
         help="Pick the portfolios to compare.")
specs = S.rule_picker()
window_years = S.window_picker()

variants = [v for v in ports if v in st.session_state["last_variants"]]
if not variants or not specs:
    st.info("Pick at least one portfolio and one rebalancing rule above.")
    st.stop()

S.check_plan()
real = S.real_mode()
chosen = {v: ports[v] for v in variants}
results, overlap = S.rolling_results(chosen, specs, window_years, real)
if results.empty:
    st.warning(f"None of these portfolios has {window_years} years of history.")
    st.stop()
shown = S.dedupe_single_fund(results)
order = S.variant_order()
costs_on = bool(S.cost_key({f for w in chosen.values() for f in w}))

S.takeaway(narrative.withdrawals(shown, S.withdraw_phrase()))

st.subheader("How often the money lasted")
tab = withdrawal_table(shown)
money = f"({glossary.dollars(real)})"
disp = pd.DataFrame({
    "Windows": tab["windows"],
    "Success rate": tab["success"].map(charts.FORMATTERS["success"]),
    "Ran out": tab["failures"],
    "Shortest": tab["shortest"].map(charts.FORMATTERS["years_lasted"]),
    f"Final value p50 {money}": tab["final_p50"].map(charts.fmt_money),
    f"Final value p5 {money}": tab["final_p5"].map(charts.fmt_money),
    "Worst start": tab["worst_start"].map(lambda d: f"{d:%b %Y}"),
})
disp.index = pd.MultiIndex.from_tuples([(v, charts.rule_label(r)) for v, r in tab.index], names=["Portfolio", "Rule"])
m = glossary.METRICS
st.dataframe(disp, width="stretch", height=35 * (len(disp) + 1) + 3, column_config={
    "Windows": st.column_config.NumberColumn(help="Start months with enough history for the whole plan."),
    "Success rate": st.column_config.TextColumn(help=m["success"].help),
    "Ran out": st.column_config.NumberColumn(help="Windows in which the money ran out. " + glossary.TERMS["depleted"].help),
    "Shortest": st.column_config.TextColumn(help="Fewest years of withdrawals paid in full, across windows."),
    f"Final value p50 {money}": st.column_config.TextColumn(help="Median value left at the end of the plan."),
    f"Final value p5 {money}": st.column_config.TextColumn(help="Value left at the end in the worst 5% of windows."),
    "Worst start": st.column_config.TextColumn(
        help="Start month of the window that ran out soonest, or, if none did, the one that ended lowest."),
})
n = window_years * 12
st.caption(
    f"Withdrawing {S.withdraw_phrase()}. Amounts are in {glossary.dollars_phrase(real)}"
    + (", each window in its own start month's dollars" if real else "") + f", {S.costs_phrase(costs_on)}. "
    f"Neighbouring windows share {n - 1} of their {n} months, so the windows hold only about "
    f"{int(overlap['independent_windows'].min())}–{int(overlap['independent_windows'].max())} independent stretches "
    "of history: read the success rate as how much the start month mattered, not as odds."
)

st.subheader("Success rate by withdrawal rate")
sweep = S.dedupe_single_fund(S.success_sweep(chosen, specs, window_years, real))
S.plot(charts.success_rate_chart(sweep, order, plan_rate=st.session_state["withdraw_rate"] / 100,
                                 cols=1 if S.on_phone() else 3), width="stretch")
strategy = glossary.WITHDRAW_STRATEGY_LABELS[st.session_state["withdraw_strategy"]]
st.caption(f"Each point reruns every start month at that withdrawal rate ({strategy.lower()}); the dashed "
           "line is your plan's rate.")

st.subheader("Every window's path")
c1, c2, c3 = st.columns([1.2, 1.6, 1], vertical_alignment="bottom")
with c1:
    variant = S.choose("Portfolio", variants, key="last_path_variant")
single_fund = len(ports[variant]) == 1
names = {S.rule_name(spec): spec for spec in (specs[:1] if single_fund else specs)}
with c2:
    rule = S.choose("Rule", list(names), key="last_path_rule",
                    format_func=lambda r: charts.rule_label(charts.ANY_RULE if single_fund else r))
log_scale = c3.toggle("Log scale", value=True, key="last_log", help=glossary.TERMS["log_scale"].help)
res = S.paths(ports[variant], names[rule], window_years, real)
S.plot(charts.value_paths_chart(res, charts.ANY_RULE if single_fund else rule, log=log_scale, real=real),
       width="stretch")
st.caption("Gray: windows where the money lasted. Red: windows where it ran out. For readability at most 250 "
           "windows of each kind are drawn, at quarterly points; the median uses every window and month.")

with st.expander("How each rule sells for a withdrawal"):
    kinds = [charts.rule_kind(S.rule_name(spec)) for spec in specs]
    st.markdown("\n".join(f"- **{glossary.RULE_NAMES[k]}**: {glossary.WITHDRAW_HINTS[k]}" for k in kinds)
                + "\n\nWith trading costs on, sales are grossed up so the amount you receive is the full withdrawal.")

with st.expander("Download all window results"):
    st.download_button("Download CSV", results.to_csv(index=False).encode(),
                       f"withdrawals_{window_years}y_{'real' if real else 'nominal'}.csv", "text/csv",
                       icon=":material/download:")
