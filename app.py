"""Backtest Dashboard - Streamlit entry point.

Run:  streamlit run app.py
This file sets up the page, the shared sidebar ("Your plan") and navigation. Each page
lives in ui/page_*.py; shared state and cached computation are in ui/state.py. All
finance logic lives in bt/.
"""
import streamlit as st

from bt.config import public_mode
from ui import public
from ui import state as S

st.set_page_config(page_title="Backtest Dashboard", page_icon=":material/stacked_line_chart:", layout="wide",
                   menu_items=public.MENU if public_mode() else None)
st.html(f"<style>{S.CSS}</style>")
snapshot = S.use_snapshot() if public_mode() else None
if public_mode() and snapshot is None:
    st.title("Backtest Dashboard")
    st.error("The market data couldn't be loaded, so nothing can run right now. Please try again in a few minutes.",
             icon=":material/cloud_off:")
    st.stop()
S.init_state()

PAGES = [
    st.Page("ui/page_portfolios.py", title="Portfolios", url_path="portfolios"),
    st.Page("ui/page_what_if.py", title="What if I'd started in…?", url_path="what-if", default=True),
    st.Page("ui/page_start_dates.py", title="How do all start dates compare?", url_path="start-dates"),
    st.Page("ui/page_last.py", title="Will it last?", url_path="will-it-last"),
    st.Page("ui/page_might_happen.py", title="What might happen?", url_path="what-might-happen"),
    st.Page("ui/page_leverage.py", title="Leverage creep", url_path="leverage"),
    st.Page("ui/page_data.py", title="Data and assumptions", url_path="data"),
]
page = st.navigation(PAGES)

S.plan_sidebar()
st.sidebar.caption("Simulation based on historical data, not advice.")
if snapshot is not None:
    public.sidebar_footer(snapshot)
    public.introduction(opening_page=page.url_path == "")  # the default page's address is the site's root

page.run()
