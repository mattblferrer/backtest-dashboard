"""Data and assumptions: leveraged-ETF costs, the TQQQ check, and how each fund's history is spliced."""
import pandas as pd
import streamlit as st

from bt import charts, glossary, narrative
from ui import state as S

S.page_header(
    "Data and assumptions",
    "Where the price history comes from, the cost assumptions behind the simulated TQQQ history, and the "
    "inflation data behind real-dollar results. Changes here apply to every page.",
)

st.subheader("Leveraged ETF costs")
c1, c2, c3 = st.columns(3)
T = glossary.TERMS
c1.number_input("TQQQ expense ratio (%)", 0.0, 5.0, step=0.01, format="%.2f", key="letf_er", help=T["expense_ratio"].help)
c2.number_input("Borrow spread over T-bill (%)", -5.0, 5.0, step=0.01, format="%.2f", key="letf_spread",
                help=T["borrow_spread"].help)
c3.number_input("Fallback borrow rate (%)", 0.0, 20.0, step=0.25, format="%.2f", key="letf_fallback",
                help=T["borrow_fallback"].help)
st.caption("Simulated daily return = L × index − ER/252 − (L−1) × (T-bill + spread)/252, with L = 3.")

st.subheader("Simulated vs. actual TQQQ")
rep = S.get_tracking(S.letf_key(), S.data_stamp())
S.takeaway(narrative.tracking(rep))
m1, m2, m3, m4 = st.columns(4)
m1.metric("Tracking difference", f"{rep.tracking_difference:+.2%}/yr", help=T["tracking_difference"].help)
m2.metric("Tracking error", f"{rep.tracking_error:.2%}/yr", help=T["tracking_error"].help)
m3.metric("Simulated CAGR", f"{rep.sim_cagr:.2%}", help="Yearly growth of the simulated series over the same dates.")
m4.metric("Actual CAGR", f"{rep.actual_cagr:.2%}", help="Yearly growth of the real TQQQ, dividends reinvested.")
st.caption(f"{rep.start:%d %b %Y} to {rep.end:%d %b %Y} ({rep.years:.1f} years). The one-year gap ranged from "
           f"{rep.gap_1y_min:+.1%} to {rep.gap_1y_max:+.1%}.")
st.plotly_chart(charts.tracking_chart(rep), width="stretch")
st.plotly_chart(charts.tracking_ratio_chart(rep), width="stretch")

st.subheader("Spliced price history")
st.markdown(f'<p class="ep-subtitle">{T["proxy"].help} Each fund uses its real prices from launch and '
            "proxies before that; the dotted lines mark where one source hands over to the next.</p>",
            unsafe_allow_html=True)
fund = st.selectbox("Fund", S.FUND_ORDER, index=S.FUND_ORDER.index("TQQQ"),
                    format_func=lambda f: f"{f}: {S.FUND_LABELS[f]}", key="data_fund")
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
if notes:
    st.caption("Price-only indexes: " + "; ".join(notes) + ".")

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
