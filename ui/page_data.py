"""Data and assumptions: leveraged/inverse ETF costs, the simulation check, and how each fund's history is spliced."""
import pandas as pd
import streamlit as st

from bt import charts, glossary, narrative
from ui import state as S

S.page_header(
    "Data and assumptions",
    "Where the price history comes from, the cost assumptions behind the simulated leveraged and inverse "
    "fund histories, and the inflation data behind real-dollar results. Changes here apply to every page.",
)

T = glossary.TERMS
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
st.plotly_chart(charts.tracking_chart(rep, sim_fund), width="stretch")
st.plotly_chart(charts.tracking_ratio_chart(rep), width="stretch")

st.subheader("Spliced price history")
st.markdown(f'<p class="ep-subtitle">{T["proxy"].help} Each fund uses its real prices from launch and '
            "proxies before that; the dotted lines mark where one source hands over to the next.</p>",
            unsafe_allow_html=True)
fund = S.choose("Fund", S.funds_by_category(S.FUND_ORDER), key="data_fund", default="TQQQ",
                format_func=lambda f: f"{S.FUND_CATEGORY[f]} · {f}: {S.FUND_LABELS[f]}")
s = S.get_spliced(fund, S.letf_key(), S.data_stamp())
st.plotly_chart(charts.spliced_chart(s), width="stretch")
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
    st.plotly_chart(charts.inflation_chart(pi, mkt.inflation_filled.union(mkt.inflation_interpolated)),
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
                     f"the fallback rate of {infl['fallback']:.1%} a year is used (`inflation.fallback` in "
                     "settings.yaml).")
    if notes:
        st.info("  \n".join(notes), icon=":material/schedule:")
