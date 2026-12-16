"""What might happen? Monte Carlo: the plan run through resampled history (decisions D29, D30)."""
import datetime as dt

import pandas as pd
import streamlit as st

from bt import charts, glossary, narrative
from bt.montecarlo import outcome_table, sampling_margin
from ui import state as S

S.page_header(
    "What might happen?",
    "Your plan, run through thousands of possible futures made by replaying past months in a new order.",
)
S.broken_portfolios_note()
ports = S.runnable()
if not ports:
    st.info("No portfolio is ready to run. Fix one on the Portfolios page.")
    st.stop()

if "mc_variants" not in st.session_state:
    st.session_state["mc_variants"] = list(ports)
else:
    st.session_state["mc_variants"] = [v for v in st.session_state["mc_variants"] if v in ports]
st.pills("Portfolios", list(ports), selection_mode="multi", key="mc_variants", help="Pick the portfolios to compare.")
specs = S.rule_picker()
t = glossary.TERMS
c1, c2, c3, c4 = st.columns([1.6, 1, 1, 1], vertical_alignment="bottom")
years = S.horizon_picker(c1)
c2.number_input("Target ($)", 0, 1_000_000_000, step=10_000, key="mc_target", help=t["target_value"].help)
c3.number_input("Use history from (year)", S.FIRST_YEAR, dt.date.today().year - 10, step=1, key="mc_from_year",
                help=f"{t['history_from'].help} {S.FIRST_YEAR} uses everything.")
with c4.popover("Sampling settings", icon=":material/shuffle:", width="stretch"):
    st.number_input("Paths", 200, 5000, step=500, key="mc_paths",
                    help="How many possible futures to run. More paths make the percentages steadier, and slower.")
    st.number_input(t["block_length"].label, 1, 120, step=1, key="mc_block", help=t["block_length"].help)
    st.number_input(t["seed"].label, 0, 1_000_000, step=1, key="mc_seed", help=t["seed"].help)

variants = [v for v in ports if v in st.session_state["mc_variants"]]
if not variants or not specs:
    st.info("Pick at least one portfolio and one rebalancing rule above.")
    st.stop()

S.check_plan()
real = S.real_mode()
pools = S.montecarlo_pools({v: ports[v] for v in variants})
empty = list(pools.index[pools["months"] == 0])
if empty:
    st.warning(f"Left out, with no history to replay: {', '.join(empty)}.", icon=":material/event_busy:")
variants = [v for v in variants if v not in empty]
if not variants:
    st.stop()
pools = pools.loc[variants]
chosen = {v: ports[v] for v in variants}
results = S.montecarlo_results(chosen, specs, years, real)
shown = S.dedupe_single_fund(results)
target = float(st.session_state["mc_target"])
block, n_paths = int(st.session_state["mc_block"]), int(st.session_state["mc_paths"])
outcomes = outcome_table(shown, target)

S.takeaway(narrative.montecarlo(shown, outcomes, years, target))

how = (f"about {block} months at a time" if block > 1 else "one month at a time")
st.warning(
    f"**Resampled history, not a forecast.** Each path replays past months in a random order, {how}. It only "
    "reuses months that really happened, and it can't tell which kind of months come next.",
    icon=":material/warning:",
)
first = pools["first"]
if first.nunique() > 1:
    late = first.max()
    same_year = late.year if late.month == 1 else late.year + 1
    note = ", ".join(f"{v} from {d:%Y}" for v, d in first.items())
    st.info(
        f"**These portfolios replay different stretches of history**: {note}. Some of the gap between them is the years, "
        f"not the funds. Set **Use history from** to {same_year} to replay the same months for all of them.",
        icon=":material/info:",
    )

st.subheader("Range of portfolio values")
c1, c2, c3 = st.columns([1.2, 1.6, 1], vertical_alignment="bottom")
with c1:
    variant = S.choose("Portfolio", variants, key="mc_fan_variant")
weights = chosen[variant]
single_fund = len(weights) == 1
names = {S.rule_name(spec): spec for spec in (specs[:1] if single_fund else specs)}
with c2:
    rule = S.choose("Rule", list(names), key="mc_fan_rule",
                    format_func=lambda r: charts.rule_label(charts.ANY_RULE if single_fund else r))
log_scale = c3.toggle("Log scale", value=True, key="mc_log", help=t["log_scale"].help)
fan, withdraw_start = S.montecarlo_fan(weights, names[rule], years, real)
# every rule gives a single fund the same result, so its chart takes the fund's color
color = charts.slot_color(next(iter(weights)), S.FUND_ORDER) if single_fund else charts.rule_color(rule)
st.plotly_chart(
    charts.fan_chart(fan, f"{variant}: {n_paths:,} resampled paths" + (", inflation-adjusted" if real else ""), color,
                     log=log_scale, real=real, withdraw_start=withdraw_start),
    width="stretch",
)
st.caption(
    t["fan_chart"].help + (" Values are before the tax due on cashing out." if S.taxable() else "")
    + (" On the log scale, paths that have run out sit at the bottom edge." if log_scale and S.withdrawing() else "")
)

st.subheader("Chances")
money = narrative.money(target).replace("$", "\\$")
m = glossary.METRICS
columns = {"reach_target": f"Reaches {narrative.money(target)}"}
if S.withdrawing():  # whether the money lasts comes first
    columns = {"success": m["success"].label, **columns}
else:
    columns["end_below"] = m["end_below"].label
disp = pd.DataFrame({label: outcomes[k].map(charts.fmt_chance) for k, label in columns.items()})
disp.index = pd.MultiIndex.from_tuples([(v, charts.rule_label(r)) for v, r in outcomes.index], names=["Portfolio", "Rule"])
st.dataframe(disp, width="stretch", height=35 * (len(disp) + 1) + 3, column_config={
    label: st.column_config.TextColumn(help=m[k].help) for k, label in columns.items()})
st.caption(
    f"Share of the {n_paths:,} paths after {years} years, against {money} in {glossary.dollars_phrase(real)}"
    + (", after selling everything and paying the tax" if S.taxable() else "")
    + f". Drawing {n_paths:,} paths leaves up to ±{100 * sampling_margin(n_paths):.0f} points of luck in each "
    "percentage; that the future may not resemble the past is a much bigger unknown."
)

st.subheader("Percentiles across paths")
S.percentile_section(shown, real, {f for w in chosen.values() for f in w}, key="mc_metrics", unit="path")

with st.expander("How the paths are made"):
    st.markdown(
        "- **Start** at a random month in the past, and replay the months after it.\n"
        + (f"- **Jump** to another random month after {block} months on average (the length varies at random), "
           "again and again until the plan is over.\n" if block > 1 else
           "- **Jump** to another random month every month, until the plan is over.\n")
        + "- **Every fund and inflation** replay the same month together, so they move together the way they did. "
        "Every rule runs on the same paths.\n"
        "- **Your plan** (contribution schedule, costs, taxes, withdrawals) then runs as on the other pages, with daily "
        "drawdowns.\n\n"
        "What this can't do: patterns slower than a stretch get cut up, such as a crash and the recovery that followed "
        "over many years, or a decade of high inflation. That tends to widen the range; try a longer average "
        "stretch under **Sampling settings** to see how much. Leveraged funds are the most affected: a few lucky "
        "stretches chained together compound to values that no real stretch of history produced."
    )
    st.dataframe(pd.DataFrame({
        "First month": pools["first"].map(lambda d: f"{d:%b %Y}"), "Last month": pools["last"].map(lambda d: f"{d:%b %Y}"),
        "Months to draw from": pools["months"]}), width="stretch")

with st.expander("Download all path results"):
    st.download_button("Download CSV", lambda: results.to_csv(index=False).encode(),
                       f"resampled_{years}y_{'real' if real else 'nominal'}.csv", "text/csv",
                       icon=":material/download:")
