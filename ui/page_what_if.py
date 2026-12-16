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
if S.taxable():  # what you keep, and what taxes took
    table_metrics = ["final_value", "final_after_tax", "irr_after_tax", "tax_drag", "taxes_paid", "final_tax",
                     "max_drawdown", "peak_leverage"]
if S.has_inverse(weights):  # gross exposure only differs from net leverage with an inverse fund
    table_metrics.append("peak_gross_leverage")
costs_on = bool(S.cost_key(weights))
if costs_on:
    table_metrics += ["costs_paid"] if S.taxable() else ["costs_paid", "turnover"]
first = next(iter(sums.values()))
if S.withdrawing():  # what matters once you withdraw: did it last, what it paid, how low it got
    table_metrics = (["final_value"] + (["final_after_tax"] if S.taxable() else [])
                     + ["depleted_at", "years_lasted", "total_withdrawn", "lowest_value"]
                     + (["irr_after_tax", "taxes_paid"] if S.taxable() else ["irr"])
                     + ["max_drawdown"] + (["costs_paid"] if costs_on else []))
st.html(charts.results_table_html(rows, table_metrics, real=real))
plan_note = (f" Withdrawals of {S.withdraw_phrase()} began in {first['withdraw_start']:%b %Y}."
             if S.withdrawing() else "")
plan_day = S.contribution_day()
plan_freq = st.session_state["frequency"]
day_note = ""
if S.contributes() and (plan_day is not None or plan_freq != "monthly"):
    day_note = f" Contributions go in {glossary.frequency_phrase(plan_freq, plan_day)}."
st.caption(
    f"{start:%b %Y} to {end:%b %Y}. You put in {narrative.money(first['contributed'])} in total.{plan_note}{day_note} "
    f"Amounts are in {glossary.dollars_phrase(real)}, {S.costs_phrase(costs_on)}. Hover a column name for what it "
    f"means."
)


def day_hint(day: int | None) -> str:
    return glossary.contribution_day_hint(day) + (" (your plan)" if day == plan_day else "")


with st.expander("Does the contribution day or schedule matter?", icon=":material/event_repeat:"):
    names = list(sums)
    rule = names[0]
    if len(names) > 1:
        rule = st.segmented_control("For rule", names, format_func=charts.rule_label, default=names[0],
                                    required=True, key="timing_rule")
    spec = specs[names.index(rule)]
    runs, missing = {}, []
    for day in S.compare_days():
        out = S.single_runs(variant, weights, start, horizon, (spec,), real, day=day, warn=False)
        if out:
            runs[day] = next(iter(out[2].values()))
        else:
            missing.append(glossary.contribution_day_label(day))
    base = runs.get(None, {}).get("final_value")
    day_rows = [dict(name=glossary.contribution_day_label(d), hint=day_hint(d), **r,
                     vs_month_end=(r["final_value"] / base - 1) if base else float("nan")) for d, r in runs.items()]
    day_metrics = (["final_value", "vs_month_end", "years_lasted", "total_withdrawn", "irr"] if S.withdrawing()
                   else ["final_value", "vs_month_end", "irr", "max_drawdown"])
    if base is None:
        day_metrics.remove("vs_month_end")
    if len(runs) > 1:
        S.takeaway(narrative.contribution_days({glossary.contribution_day_label(d): r for d, r in runs.items()}))
    st.html(charts.results_table_html(day_rows, day_metrics, real=real, first_col="Contribution day"))
    same = "plan and start month" if single_fund else f"plan, start month and rule ({charts.rule_label(rule)})"
    st.caption(
        f"The same {same}; only the day of the month the "
        f"contribution, any withdrawal and the rebalancing happen changes. Day N is the first trading day on or "
        f"after the Nth, so a weekend or holiday pushes it later. Pick your plan's day under **Your plan**."
        + (f" Left out: {', '.join(missing)}, which can't start in {start:%b %Y} for {horizon} years."
           if missing else "")
    )

    if S.contributes():
        freqs = {f: next(iter(S.single_runs(variant, weights, start, horizon, (spec,), real, frequency=f)[2].values()))
                 for f in S.FREQUENCIES}
        monthly = freqs["monthly"]["final_value"]
        freq_rows = [dict(name=glossary.FREQUENCY_LABELS[f],
                          hint=glossary.frequency_hint(f, plan_day) + (" (your plan)" if f == plan_freq else ""),
                          **{**r, "vs_monthly": r["final_value"] / monthly - 1 if monthly else float("nan"),
                             "head_start": r["head_start"] / monthly if monthly else float("nan")})
                     for f, r in freqs.items()]
        freq_metrics = ["final_value", "vs_monthly", "head_start"] + (
            ["years_lasted", "total_withdrawn"] if S.withdrawing() else ["irr", "max_drawdown"])
        S.takeaway(narrative.frequencies({glossary.FREQUENCY_LABELS[f]: r for f, r in freqs.items()},
                                         threshold_rule=not single_fund and spec[0] in ("band", "hybrid")))
        st.html(charts.results_table_html(freq_rows, freq_metrics, real=real, first_col="How often"))
        st.caption(f"The same {same}, with the same total put in by each monthly check "
                   f"({glossary.contribution_day_label(plan_day).lower()}); only how often the money goes in changes. "
                   "Rebalancing checks stay monthly.")

_, c2 = st.columns([4, 1])
log_scale = c2.toggle("Log scale", value=True, help=glossary.TERMS["log_scale"].help)
st.plotly_chart(charts.value_chart(frames, log=log_scale, real=real, withdraw_start=first.get("withdraw_start")),
                width="stretch")
st.plotly_chart(charts.drawdown_chart(paths), width="stretch")
wrule = st.segmented_control("Weights over time for", list(frames), format_func=charts.rule_label,
                             default=list(frames)[0], required=True, key="weights_rule")
st.plotly_chart(charts.weights_area(frames[wrule], list(weights), S.FUND_ORDER, wrule), width="stretch")
