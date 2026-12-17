"""How do all start dates compare? Rolling windows across every valid start month."""
import streamlit as st

from bt import charts, glossary, narrative
from ui import state as S

S.page_header(
    "How do all start dates compare?",
    "Your plan, run from every start month with enough history, so you see the range of outcomes "
    "instead of one lucky or unlucky start.",
)
chosen = S.pick_portfolios(S.ready_portfolios(), key="roll_variants")
specs = S.rule_picker()
window_years = S.window_picker()
if not chosen or not specs:
    st.info("Pick at least one portfolio and one rebalancing rule above.")
    st.stop()

S.check_plan(S.held_funds(chosen))
real = S.real_mode()
results, overlap = S.rolling_results(chosen, specs, window_years, real)
S.short_history_note(chosen, overlap, window_years)
if results.empty:
    st.stop()
overlap = overlap[overlap["windows"] > 0]
shown = S.dedupe_single_fund(results)
order = S.variant_order()

S.takeaway(narrative.rolling(shown, window_years))

n = window_years * 12
st.warning(
    f"**These windows overlap heavily.** Neighboring start months share {n - 1} of their {n} months, so "
    f"hundreds of windows hold only about {narrative.independent_stretches(overlap['independent_windows'])}. "
    "The spread shows how much "
    "*when you started* mattered within one history, not the odds of future outcomes.",
    icon=":material/warning:",
)

st.subheader("Percentiles across windows")
S.percentile_section(shown, real, S.held_funds(chosen), key="roll_metrics",
                     dollars_note=", each window in its own start month's dollars" if real else "")

_, c2 = st.columns([4, 1])
box_log = S.log_toggle(c2, "box_log")
outcome = "multiple_after_tax" if S.taxable() else "multiple"
S.plot(charts.multiple_box(shown, order, log=box_log, real=real, metric_key=outcome), width="stretch")
S.plot(charts.median_vs_p5_scatter(shown, order, outcome, real=real), width="stretch")

st.subheader("Windows per portfolio")
ov = overlap.copy()
crash_cols = list(S.SETTINGS["crashes"])
for c in crash_cols:
    ov[c] = [f"{k} ({k / w:.0%})" for k, w in zip(overlap[c], overlap["windows"])]
ov = ov.rename(columns={"windows": "Windows", "first_start": "First start", "last_start": "Last start",
                        "independent_windows": "≈ Independent"})
config = {
    "Windows": st.column_config.NumberColumn(help="Start months with enough history for this window length."),
    "≈ Independent": st.column_config.NumberColumn(help=glossary.TERMS["independent"].help),
}
config.update({c: st.column_config.TextColumn(help="Windows that include any part of this crash.") for c in crash_cols})
S.table(ov, column_config=config)

S.download_results("window", results, f"rolling_{window_years}y_{'real' if real else 'nominal'}.csv")
