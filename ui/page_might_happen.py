"""What might happen? Monte Carlo: the plan run through resampled history (D29, D30), as it was or shifted to
returns you assume (D38-D42)."""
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
    st.number_input("Paths", 200, S.max_paths(), step=500, key="mc_paths",
                    help="How many possible futures to run. More paths make the percentages steadier, and slower.")
    st.number_input(t["block_length"].label, 1, 120, step=1, key="mc_block", help=t["block_length"].help)
    st.number_input(t["seed"].label, 0, 1_000_000, step=1, key="mc_seed", help=t["seed"].help)

variants = [v for v in ports if v in st.session_state["mc_variants"]]
if not variants or not specs:
    st.info("Pick at least one portfolio and one rebalancing rule above.")
    st.stop()

st.segmented_control(t["returns_mode"].label, ["history", "assumed"], key="returns_mode", required=True,
                     format_func={"history": "As in history", "assumed": "My assumptions"}.get,
                     help=t["returns_mode"].help)
assumed = st.session_state["returns_mode"] == "assumed"
if assumed:
    if not st.session_state["fc_source"]:
        S.fill_assumptions("start")
    held = tuple(dict.fromkeys(f for v in variants for f in ports[v]))
    with st.container(border=True):
        st.markdown("**Assumed yearly returns**, in actual dollars", help=t["assumed_return"].help)
        labels = {**S.GROUP_LABELS, "tbills": t["assumed_tbills"].label, "inflation": "Inflation"}
        helps = {"tbills": t["assumed_tbills"].help, "inflation": t["assumed_inflation"].help}
        for col, k in zip(st.columns(len(S.NUMBERS)), S.NUMBERS):
            col.number_input(f"{labels[k]} (%)", -20.0, 40.0, step=0.25, format="%.2f", key=f"fc_{k}",
                             help=helps.get(k, t["assumed_return"].help))
        b1, b2, b3, b4 = st.columns([1, 1, 1, 2], vertical_alignment="bottom")
        b1.button("Starting numbers", on_click=S.fill_assumptions, args=("start",), width="stretch",
                  help="Today's bond yields, and stocks at their long-run return after inflation.")
        b2.button("Valuation-based", on_click=S.fill_assumptions, args=("valuation",), width="stretch",
                  help="The same, but stocks return 1 / CAPE (earnings over price) after inflation. Lower when stocks "
                       "are expensive. Its record is mixed: see the check at the bottom of the page.")
        b3.button("History's averages", on_click=S.fill_assumptions, args=("history", held), width="stretch",
                  help="What each group returned in the past. Every stock fund gets VOO's average, so this isn't the "
                       "same as As in history.")
        b4.multiselect("Set a fund on its own", list(S.SETTINGS["forecast"]["fund_group"]), key="fc_own",
                       help="Give a fund its own number instead of its group's. Leveraged and inverse funds follow "
                            "the fund they track.")
        own = st.session_state["fc_own"]
        for col, f in zip(st.columns(max(len(own), 5)), own):
            col.number_input(f"{f} (%)", -20.0, 40.0, step=0.25, format="%.2f", key=f"fc_rate::{f}")
        st.caption(f"Last filled in from {st.session_state['fc_source']} You can change any number.")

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
assume = S.assume_key()
results = S.montecarlo_results(chosen, specs, years, real, assume)
shown = S.dedupe_single_fund(results)
target = float(st.session_state["mc_target"])
block, n_paths = int(st.session_state["mc_block"]), int(st.session_state["mc_paths"])
outcomes = outcome_table(shown, target)

past = None
if assumed:  # the same plan with returns as they were
    past = outcome_table(S.dedupe_single_fund(S.montecarlo_results(chosen, specs, years, real)), target)
S.takeaway(narrative.montecarlo(shown, outcomes, years, target)
           + (narrative.assumed_note(outcomes, past, target) if assumed else ""))

how = (f"about {block} months at a time" if block > 1 else "one month at a time")
if assumed:
    st.warning(
        f"**A forecast built on the returns you assumed.** Each path replays past months in a random order, {how}, with "
        "every month moved by a constant so the average matches your numbers. If the numbers are wrong, so are the "
        "chances. The crashes and the ups and downs are still history's.",
        icon=":material/warning:",
    )
else:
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
        f"not the funds{' (your assumed returns even out the averages, not the swings)' if assumed else ''}. Set "
        f"**Use history from** to {same_year} to replay the same months for all of them.",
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
fan, withdraw_start = S.montecarlo_fan(weights, names[rule], years, real, assume)
# every rule gives a single fund the same result, so its chart takes the fund's color
color = charts.slot_color(next(iter(weights)), S.FUND_ORDER) if single_fund else charts.rule_color(rule)
st.plotly_chart(
    charts.fan_chart(fan, f"{variant}: {n_paths:,} resampled paths" + (", your assumed returns" if assumed else "")
                     + (", inflation-adjusted" if real else ""), color,
                     log=log_scale, real=real, withdraw_start=withdraw_start),
    width="stretch",
)
st.caption(
    t["fan_chart"].help + (" Values are before the tax due on cashing out." if S.taxable() else "")
    + (" On the log scale, paths that have run out sit at the bottom edge." if log_scale and S.withdrawing() else "")
)

if assumed:
    table = S.assumed_returns(weights, assume)
    st.markdown(f"**What is assumed for {variant}**", help=t["assumed_return"].help)
    st.dataframe(pd.DataFrame({"In its history": table["history"].map("{:.1%}".format),
                               "Assumed": table["assumed"].map("{:.1%}".format)}), width="stretch",
                 height=35 * (len(table) + 1) + 3)
    st.caption(f"Compound return a year in actual dollars, before costs and taxes, over the "
               f"{pools.loc[variant, 'months']:,} months this portfolio replays.")

st.subheader("Chances")
money = narrative.money(target).replace("$", "\\$")
m = glossary.METRICS
columns = {"reach_target": f"Reaches {narrative.money(target)}"}
if S.withdrawing():  # whether the money lasts comes first
    columns = {"success": m["success"].label, **columns}
else:
    columns["end_below"] = m["end_below"].label
disp = pd.DataFrame({label: outcomes[k].map(charts.fmt_chance) for k, label in columns.items()})
if assumed:  # each chance next to the same one with history as it was
    disp = pd.DataFrame({name: frame[k].map(charts.fmt_chance) for k, label in columns.items()
                         for name, frame in ((label, outcomes), (f"{label} (as in history)", past.loc[outcomes.index]))})
disp.index = pd.MultiIndex.from_tuples([(v, charts.rule_label(r)) for v, r in outcomes.index], names=["Portfolio", "Rule"])
st.dataframe(disp, width="stretch", height=35 * (len(disp) + 1) + 3, column_config={
    label: st.column_config.TextColumn(help=m[k].help) for k, label in columns.items()})
st.caption(
    f"Share of the {n_paths:,} paths after {years} years, against {money} in {glossary.dollars_phrase(real)}"
    + (", after selling everything and paying the tax" if S.taxable() else "")
    + f". Drawing {n_paths:,} paths leaves up to ±{100 * sampling_margin(n_paths):.0f} points of luck in each "
    "percentage; that the future may not resemble the past is a much bigger unknown."
)

if assumed and S.holds_stocks(weights):
    points = float(S.SETTINGS["forecast"]["what_if_points"])
    st.subheader("What if I'm wrong?")
    rows = {}
    for label, move in ((f"Stocks {points:g} points a year lower", -points), ("Your assumptions", 0.0),
                        (f"Stocks {points:g} points a year higher", points)):
        moved = S.move_stocks(assume, move) if move else assume
        one = outcome_table(S.montecarlo_results({variant: weights}, (names[rule],), years, real, moved), target)
        rows[label] = {name: charts.fmt_chance(one[k].iloc[0]) for k, name in columns.items()}
    st.dataframe(pd.DataFrame.from_dict(rows, orient="index"), width="stretch", height=35 * 4 + 3)
    st.caption(f"{variant}, {charts.rule_label(charts.ANY_RULE if single_fund else rule)}. Only the stock funds' "
               "returns move" + (", and any leveraged or inverse fund tracking them moves by its multiple"
                                 if S.is_leveraged(weights) else "") + ".")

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

if assumed:
    with st.expander("How good would this have been?"):
        st.markdown("The same kind of forecast, made from every past start with only what was known then, against what "
                    "happened next.")
        if st.toggle("Run the check", key="fc_check"):
            rec = S.get_track_record(S.letf_key(), S.data_stamp())
            stocks = rec["stocks"].rename(index=lambda x: f"S&P 500: {x[0].lower()}{x[1:]}")  # none if it couldn't load
            miss = pd.concat([d for d in (rec["bonds"].assign(years=10), stocks.assign(years=20)) if len(d)])
            st.markdown("**Typical miss, in points a year** (smaller is better)")
            st.dataframe(pd.DataFrame({
                "Looking ahead": [f"{y} years" for y in miss["years"]],
                "Guide": ["Starting yield"] * len(rec["bonds"]) + ["1 / CAPE, after inflation"] * len(stocks),
                "The guide's miss": [f"{100 * x:.1f}" for x in miss["guide"]],
                "Miss of the average so far": [f"{100 * x:.1f}" for x in miss["average"]],
                "Starts": [f"{int(n)}" for n in miss["starts"]]}, index=list(miss.index)), width="stretch")
            st.markdown("**Did what happened land in the range?** 100% VOO after inflation, as in history, starts from "
                        "1948 on")
            rng = rec["range"]
            st.dataframe(pd.DataFrame({
                "Inside the 5th–95th percentile range": [f"{x:.0%}" for x in rng["inside"]],
                "Below it": [f"{x:.1%}" for x in rng["below"]], "Above it": [f"{x:.1%}" for x in rng["above"]],
                "Separate periods": [f"about {x:.0f}" for x in rng["separate"]]},
                index=[f"{int(y)} years" for y in rng.index]), width="stretch")
            st.caption("90% would be a perfect score for the range; more means it was on the wide side. Don't read much "
                       "into it: the starts overlap, so there are only a few separate periods, all from one country "
                       "that did well.")

with st.expander("Download all path results"):
    st.download_button("Download CSV", lambda: results.to_csv(index=False).encode(),
                       f"resampled_{years}y_{'real' if real else 'nominal'}{'_assumed' if assumed else ''}.csv", "text/csv",
                       icon=":material/download:")
