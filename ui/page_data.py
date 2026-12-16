"""Data and assumptions: leveraged/inverse ETF costs, the simulation check, and how each fund's history is spliced."""
import pandas as pd
import streamlit as st

from bt import charts, glossary, narrative
from bt.config import public_mode
from ui import state as S

S.page_header(
    "Data and assumptions",
    "Where the price history comes from, the cost assumptions behind the simulated leveraged and inverse "
    "fund histories, what each trade costs, tax rates, and the inflation data behind real-dollar results. Changes here "
    "apply to every page.",
)

T = glossary.TERMS
PUBLIC = public_mode()  # visitors can't edit settings.yaml, so don't point them to it
RESET = "Reset to defaults" if PUBLIC else "Reset to settings.yaml"
st.subheader("Leveraged and inverse ETF simulations")
st.markdown(
    f'<p class="ep-subtitle">Before each leveraged or inverse fund existed, its history is simulated from its '
    f"index. The table checks each simulation against the real fund since launch. {T['daily_reset'].help}</p>",
    unsafe_allow_html=True,
)
reports = S.get_tracking(S.letf_key(), S.data_stamp())
letf_cfg = S.SETTINGS["letf"]
st.dataframe(
    pd.DataFrame([{
        "Fund": f, "Leverage": S.LEVERAGE[f],
        "Index": letf_cfg[f].get("underlying_fund") or letf_cfg[f]["underlying"],
        "Expense ratio": st.session_state[f"letf_er::{f}"] / 100,
        "Borrow spread": st.session_state[f"letf_spread::{f}"] / 100,
        "Since": r.start.date(), "Tracking difference": r.tracking_difference,
        "Tracking error": r.tracking_error, "Simulated CAGR": r.sim_cagr, "Actual CAGR": r.actual_cagr,
    } for f, r in reports.items()]),
    width="stretch", hide_index=True,
    column_config={
        "Leverage": st.column_config.NumberColumn(format="%g×"),
        "Index": st.column_config.TextColumn(help="What the simulation levers: a total-return index or a fund's "
                                                  "spliced history."),
        **{c: st.column_config.NumberColumn(format="percent", help=T[k].help) for c, k in [
            ("Expense ratio", "expense_ratio"), ("Borrow spread", "borrow_spread"),
            ("Tracking difference", "tracking_difference"), ("Tracking error", "tracking_error")]},
        "Simulated CAGR": st.column_config.NumberColumn(format="percent"),
        "Actual CAGR": st.column_config.NumberColumn(format="percent"),
    },
)
st.caption("Simulated daily return = L × index − ER/252 + (1 − L) × T-bill/252 − |1 − L| × spread/252, floored "
           "at −100%. A leveraged fund (L > 1) pays the T-bill rate on what it borrows; an inverse fund (L < 0) "
           "earns it on its cash. Each spread was calibrated so the tracking difference since launch is about zero.")

sim_fund = S.choose("Fund to inspect", S.LETF_FUNDS, key="data_sim_fund", default="TQQQ",
                    format_func=lambda f: f"{f}: {S.FUND_LABELS[f]}")
c1, c2, c3 = st.columns(3)
c1.number_input(f"{sim_fund} expense ratio (%)", 0.0, 5.0, step=0.01, format="%.2f", key=f"letf_er::{sim_fund}",
                help=T["expense_ratio"].help)
c2.number_input(f"{sim_fund} borrow spread over T-bill (%)", -5.0, 5.0, step=0.01, format="%.2f",
                key=f"letf_spread::{sim_fund}", help=T["borrow_spread"].help)
c3.number_input("Fallback borrow rate, all funds (%)", 0.0, 20.0, step=0.25, format="%.2f", key="letf_fallback",
                help=T["borrow_fallback"].help)

rep = reports[sim_fund]
S.takeaway(narrative.tracking(rep, sim_fund))
m1, m2, m3, m4 = st.columns(4)
m1.metric("Tracking difference", f"{rep.tracking_difference:+.2%}/yr", help=T["tracking_difference"].help)
m2.metric("Tracking error", f"{rep.tracking_error:.2%}/yr", help=T["tracking_error"].help)
m3.metric("Simulated CAGR", f"{rep.sim_cagr:.2%}", help="Yearly growth of the simulated series over the same dates.")
m4.metric("Actual CAGR", f"{rep.actual_cagr:.2%}", help=f"Yearly growth of the real {sim_fund}, dividends reinvested.")
st.caption(f"{rep.start:%d %b %Y} to {rep.end:%d %b %Y} ({rep.years:.1f} years). The one-year gap ranged from "
           f"{rep.gap_1y_min:+.1%} to {rep.gap_1y_max:+.1%}.")
S.plot(charts.tracking_chart(rep, sim_fund), width="stretch")
S.plot(charts.tracking_ratio_chart(rep), width="stretch")

st.subheader("Trading costs")
st.markdown(
    f'<p class="ep-subtitle">{T["trading_costs"].help} {T["bid_ask_spread"].help}</p>',
    unsafe_allow_html=True,
)
cost_cfg = S.SETTINGS["costs"]


def reset_costs() -> None:
    for key in ["costs_on", "cost_commission"] + [f"cost_spread::{f}" for f in S.FUND_ORDER]:
        st.session_state[key] = S.PERSISTED[key]


c1, c2, c3 = st.columns([1, 1.4, 1], vertical_alignment="bottom")
costs_on = c1.toggle("Charge trading costs", key="costs_on",
                     help="Off = free trading, which reproduces the results without costs exactly.")
c2.number_input("Commission, all funds (bp per $ traded)", 0.0, 100.0, step=0.5, format="%.2f",
                key="cost_commission", disabled=not costs_on, help=T["commission"].help)
c3.button(RESET, on_click=reset_costs, icon=":material/restart_alt:", width="stretch")

commission = st.session_state["cost_commission"]
order = S.funds_by_category(S.FUND_ORDER)
spread_col = "Half-spread (bp)"
table = pd.DataFrame([{
    "Fund": f, "Category": S.FUND_CATEGORY[f], "Description": S.FUND_LABELS[f],
    spread_col: float(st.session_state[f"cost_spread::{f}"]),
    "Cost per $ traded": (commission + st.session_state[f"cost_spread::{f}"]) / 1e4,
} for f in order])
edited = st.data_editor(
    table, hide_index=True, width="stretch",
    disabled=list(table.columns) if not costs_on else [c for c in table.columns if c != spread_col],
    column_config={
        spread_col: st.column_config.NumberColumn(min_value=0.0, max_value=500.0, step=0.1, format="%.2f",
                                                  help="Half the bid/ask spread, in basis points of the price."),
        "Cost per $ traded": st.column_config.NumberColumn(format="percent",
                                                           help="Commission plus half-spread, per dollar traded."),
    },
)
changed = False
for f, v in zip(edited["Fund"], edited[spread_col]):
    v = 0.0 if pd.isna(v) else float(v)
    if v != st.session_state[f"cost_spread::{f}"]:
        st.session_state[f"cost_spread::{f}"] = v
        changed = True
if changed:
    st.rerun()  # rebuild the table (and its cost column) from the new values
checked = cost_cfg.get("checked")
st.caption(
    "The same cost applies throughout, including the years filled by proxies, and on the start date's purchase. "
    + (f"Half-spreads checked against live quotes on {checked}." if checked else
       "These half-spreads are starting estimates (0.5 bp for large, liquid funds and 3 bp for smaller, "
       "leveraged and inverse ones), not yet checked against live quotes.")
    + ("" if PUBLIC else " Change the defaults under `costs` in settings.yaml.")
)

st.subheader("Taxes")
st.markdown(f'<p class="ep-subtitle">{T["account"].help}</p>', unsafe_allow_html=True)


def reset_taxes() -> None:
    for key in ["tax_dividend", "tax_gains", "tax_ordinary", "tax_interest_history"] + [
            f"{k}::{f}" for k in ("div_yield", "ord_share") for f in S.FUND_ORDER]:
        st.session_state[key] = S.PERSISTED[key]


c1, c2, c3 = st.columns(3)
c1.number_input("Dividend tax rate (%)", 0.0, 60.0, step=0.5, format="%.2f", key="tax_dividend",
                help="Tax on qualified dividends, paid each month.")
c2.number_input("Long-term gains tax rate (%)", 0.0, 60.0, step=0.5, format="%.2f", key="tax_gains",
                help=f"{T['realized_gain'].help} {T['cost_basis'].help}")
c3.number_input("Ordinary income tax rate (%)", 0.0, 60.0, step=0.5, format="%.2f", key="tax_ordinary",
                help=f"Your income tax bracket: the rate on bond interest and short-term gains. "
                     f"{T['short_term_gain'].help}")
history_funds = S.SETTINGS["tax"]["interest_history"]
c1, c2 = st.columns([2, 1], vertical_alignment="bottom")
c1.toggle(f"Use the interest bond funds actually paid ({', '.join(history_funds)})", key="tax_interest_history",
          help=T["interest_history"].help)
c2.button(RESET, on_click=reset_taxes, key="reset_taxes", icon=":material/restart_alt:",
          width="stretch")
yield_col, ord_col, drag_col = "Dividend yield (%)", "Taxed as ordinary income (%)", "Tax on payouts a year"
rate_mix = S.TaxPlan(st.session_state["tax_dividend"] / 100, ordinary_rate=st.session_state["tax_ordinary"] / 100)
tax_table = pd.DataFrame([{
    "Fund": f, "Category": S.FUND_CATEGORY[f], "Description": S.FUND_LABELS[f],
    yield_col: float(st.session_state[f"div_yield::{f}"]),
    ord_col: float(st.session_state[f"ord_share::{f}"]),
    drag_col: st.session_state[f"div_yield::{f}"] / 100 * rate_mix.payout_rate(st.session_state[f"ord_share::{f}"] / 100),
} for f in order])
edited = st.data_editor(
    tax_table, hide_index=True, width="stretch",
    disabled=[c for c in tax_table.columns if c not in (yield_col, ord_col)],
    column_config={
        yield_col: st.column_config.NumberColumn(min_value=0.0, max_value=20.0, step=0.1, format="%.2f",
                                                 help=T["dividend_yield"].help),
        ord_col: st.column_config.NumberColumn(min_value=0.0, max_value=100.0, step=5.0, format="%.0f",
                                               help=T["ordinary_income"].help),
        drag_col: st.column_config.NumberColumn(format="percent",
                                                help="Share of the fund's value lost to tax on its payouts "
                                                     "every year, at the yield in this table."),
    },
)
changed = False
for prefix, col in [("div_yield", yield_col), ("ord_share", ord_col)]:
    for f, v in zip(edited["Fund"], edited[col]):
        v = 0.0 if pd.isna(v) else float(v)
        if v != st.session_state[f"{prefix}::{f}"]:
            st.session_state[f"{prefix}::{f}"] = v
            changed = True
if changed:
    st.rerun()
st.caption(
    ("These apply now: **Account** in Your plan is Taxable. " if S.taxable() else
     "These aren't used now, because **Account** in Your plan is Tax-deferred. ")
    + "Yields are each fund's average since launch, held constant over time, including the years filled by "
    "proxies, except for bond funds' actual interest."
    + ("" if PUBLIC else " Change the defaults under `tax` in settings.yaml.")
)
interest = S.market().interest
if st.session_state["tax_interest_history"]:
    if interest is None:
        st.warning("The bond funds' past payouts couldn't be loaded, so their constant yields are used.",
                   icon=":material/cloud_off:")
    else:
        st.caption("Interest actually paid, including the older mutual funds used as proxies: " + "; ".join(
            f"{f} {y.max():.1%} at its highest ({y.idxmax():%Y}), {y.min():.1%} at its lowest ({y.idxmin():%Y}), "
            f"{y.iloc[-1]:.1%} now" for f, y in ((f, interest[f].dropna()) for f in interest)) + ".")

st.subheader("Spliced price history")
st.markdown(f'<p class="ep-subtitle">{T["proxy"].help} Each fund uses its real prices from launch and '
            "proxies before that; the dotted lines mark where one source hands over to the next.</p>",
            unsafe_allow_html=True)
fund = S.choose("Fund", S.funds_by_category(S.FUND_ORDER), key="data_fund", default="TQQQ",
                format_func=lambda f: f"{S.FUND_CATEGORY[f]} · {f}: {S.FUND_LABELS[f]}")
s = S.get_spliced(fund, S.letf_key(), S.data_stamp())
S.plot(charts.spliced_chart(s), width="stretch")
seg = pd.DataFrame(
    [(src, a.date(), b.date(), "real fund" if i == len(s.segments) - 1 else "proxy")
     for i, (src, a, b) in enumerate(s.segments)],
    columns=["Source", "From", "To", "Type"],
)
st.dataframe(seg, width="stretch", hide_index=True)
notes = [f"`{k}` adds an assumed {v['dividend_yield']:.1%} a year of dividends"
         for k, v in S.SETTINGS["sources"].items()
         if v["type"] == "yahoo_index" and k in [x[0] for x in s.segments]]
used = [x[0] for x in s.segments]
for k in used:
    src = S.SETTINGS["sources"][k]
    if src["type"] == "blend":
        notes.append(f"`{k}` mixes " + " and ".join(f"{w:.0%} {f}" for f, w in src["parts"].items())
                     + ", rebalanced daily")
    elif src["type"] == "fama_french" and "columns" in src:
        notes.append(f"`{k}` is the Ken French market return (excess return plus the T-bill rate)")
    elif src["type"] == "letf":
        notes.append(f"`{k}` is simulated from {letf_cfg[src['fund']].get('underlying_fund') or letf_cfg[src['fund']]['underlying']} "
                     "(see the table above)")
if notes:
    st.caption("Proxies: " + "; ".join(notes) + ".")

st.subheader("Inflation (CPI)")
mkt = S.market()
if mkt.inflation is None:
    st.warning("CPI data couldn't be loaded, so the Real (start-date $) mode is off.", icon=":material/cloud_off:")
else:
    infl = S.SETTINGS["inflation"]
    pi = mkt.inflation
    avg = float(((1 + pi).prod()) ** (12 / len(pi)) - 1)
    st.markdown(
        f'<p class="ep-subtitle">The Real (start-date $) setting in the sidebar takes each month\'s inflation out of '
        f'every return. {T["cpi"].help} FRED series <code>{infl["fred_series"]}</code>.</p>',
        unsafe_allow_html=True,
    )
    S.plot(charts.inflation_chart(pi, mkt.inflation_filled.union(mkt.inflation_interpolated)),
           width="stretch")
    st.caption(f"{pi.index[0]:%b %Y} to {pi.index[-1]:%b %Y}: prices rose {avg:.1%} a year on average. "
               "Gray bars are partial years or include estimated months.")
    notes = []
    if len(mkt.inflation_interpolated):
        notes.append(f"CPI has a gap in its history, so inflation for "
                     f"{', '.join(f'{d:%b %Y}' for d in mkt.inflation_interpolated)} is interpolated: the change "
                     "across the gap is known and is spread evenly over it.")
    if len(mkt.inflation_filled):
        notes.append(f"CPI isn't published yet for {', '.join(f'{d:%b %Y}' for d in mkt.inflation_filled)}, so "
                     f"the fallback rate of {infl['fallback']:.1%} a year is used"
                     + ("." if PUBLIC else " (`inflation.fallback` in settings.yaml)."))
    if notes:
        st.info("  \n".join(notes), icon=":material/schedule:")
