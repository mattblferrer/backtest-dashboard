"""How do all start dates compare? Rolling windows across every valid start month."""
import pandas as pd
import streamlit as st

from bt import charts, glossary, narrative
from bt.rolling import TAX_METRICS, percentile_table
from ui import state as S

S.page_header(
    "How do all start dates compare?",
    "Your plan, run from every start month with enough history, so you see the range of outcomes "
    "instead of one lucky or unlucky start.",
)
S.broken_portfolios_note()
ports = S.runnable()
if not ports:
    st.info("No portfolio is ready to run. Fix one on the Portfolios page.")
    st.stop()

if "roll_variants" not in st.session_state:
    st.session_state["roll_variants"] = list(ports)
else:
    st.session_state["roll_variants"] = [v for v in st.session_state["roll_variants"] if v in ports]
st.pills("Portfolios", list(ports), selection_mode="multi", key="roll_variants",
         help="Pick the portfolios to compare.")
specs = S.rule_picker()
window_years = S.window_picker()

variants = [v for v in ports if v in st.session_state["roll_variants"]]
if not variants or not specs:
    st.info("Pick at least one portfolio and one rebalancing rule above.")
    st.stop()

S.check_plan()
real = S.real_mode()
results, overlap = S.rolling_results({v: ports[v] for v in variants}, specs, window_years, real)
if results.empty:
    st.warning(f"None of these portfolios has {window_years} years of history.")
    st.stop()
shown = S.dedupe_single_fund(results)
order = S.variant_order()

S.takeaway(narrative.rolling(shown, window_years))

n = window_years * 12
st.warning(
    f"**These windows overlap heavily.** Neighbouring start months share {n - 1} of their {n} months, so "
    f"hundreds of windows hold only about {int(overlap['independent_windows'].min())}–"
    f"{int(overlap['independent_windows'].max())} independent stretches of history. The spread shows how much "
    "*when you started* mattered within one history, not the odds of future outcomes.",
    icon=":material/warning:",
)

st.subheader("Percentiles across windows")
metric_choices = ["multiple", "final_value", "irr", "max_drawdown", "peak_leverage", "peak_gross_leverage", "twr_cagr",
                  "costs_paid", "cost_share", "turnover"]
default_metrics = ["multiple", "irr", "max_drawdown", "peak_leverage", "costs_paid"]
if S.withdrawing():
    metric_choices = ["success", "years_lasted", "total_withdrawn", "lowest_value", "retire_value"] + metric_choices
    default_metrics = ["success", "years_lasted", "final_value", "total_withdrawn", "max_drawdown"]
if S.taxable():  # after-tax outcomes first
    metric_choices = TAX_METRICS + metric_choices
    default_metrics = [{"multiple": "multiple_after_tax", "irr": "irr_after_tax", "final_value": "final_after_tax",
                        "peak_leverage": "tax_drag", "costs_paid": "taxes_paid"}.get(m, m) for m in default_metrics]
metrics = st.multiselect("Metrics", metric_choices, default=default_metrics,
                         format_func=lambda m: glossary.metric(m, real).label,
                         key="roll_metrics" + ("_wd" if S.withdrawing() else "") + ("_tax" if S.taxable() else ""))
if metrics:
    tab = percentile_table(shown, metrics)
    tab.index = pd.MultiIndex.from_tuples([(v, charts.rule_label(r)) for v, r in tab.index], names=["Portfolio", "Rule"])
    for col in tab.columns:
        if col[0] in charts.FORMATTERS:
            tab[col] = tab[col].map(charts.FORMATTERS[col[0]])
    tab.columns = pd.MultiIndex.from_tuples(
        [("Windows" if m == "windows" else glossary.metric(m, real).label, p) for m, p in tab.columns]
    )
    st.dataframe(tab, width="stretch", height=35 * (len(tab) + 2) + 3)
    costs_on = bool(S.cost_key({f for v in variants for f in ports[v]}))
    st.caption(f"Amounts are in {glossary.dollars_phrase(real)}"
               + (", each window in its own start month's dollars" if real else "")
               + f", {S.costs_phrase(costs_on)}.")
    with st.expander("What these columns mean"):
        lines = [f"**{glossary.TERMS['percentiles'].label}**: {glossary.TERMS['percentiles'].help} "
                 "For max drawdown, p5 is the worst 5% of windows (the deepest losses)."
                 + (" Success rate is one number: the share of windows where the money lasted."
                    if "success" in metrics else "")]
        lines += [f"**{glossary.metric(m, real).label}**: {glossary.metric(m, real).help}" for m in metrics]
        st.markdown("\n\n".join(lines))

_, c2 = st.columns([4, 1])
box_log = c2.toggle("Log scale", value=True, key="box_log", help=glossary.TERMS["log_scale"].help)
outcome = "multiple_after_tax" if S.taxable() else "multiple"
st.plotly_chart(charts.multiple_box(shown, order, log=box_log, real=real, metric_key=outcome), width="stretch")
st.plotly_chart(charts.median_vs_p5_scatter(shown, order, outcome, real=real), width="stretch")

st.subheader("Windows per portfolio")
ov = overlap.copy()
crash_cols = list(S.SETTINGS["crashes"])
for c in crash_cols:
    ov[c] = [f"{k} ({k / w:.0%})" if w else "-" for k, w in zip(overlap[c], overlap["windows"])]
ov = ov.rename(columns={"windows": "Windows", "first_start": "First start", "last_start": "Last start",
                        "independent_windows": "≈ Independent"})
config = {
    "Windows": st.column_config.NumberColumn(help="Start months with enough history for this window length."),
    "≈ Independent": st.column_config.NumberColumn(help=glossary.TERMS["independent"].help),
}
config.update({c: st.column_config.TextColumn(help="Windows that include any part of this crash.") for c in crash_cols})
st.dataframe(ov, width="stretch", height=35 * (len(ov) + 1) + 3, column_config=config)

with st.expander("Download all window results"):
    st.download_button("Download CSV", results.to_csv(index=False).encode(),
                       f"rolling_{window_years}y_{'real' if real else 'nominal'}.csv",
                       "text/csv", icon=":material/download:")
