"""What only the public site shows (BT_PUBLIC=1): an introduction, the data's date, credits and a privacy note."""
from __future__ import annotations

import streamlit as st

from bt.snapshot import Snapshot
from ui import state as S

SOURCE = S.LIMITS["source_url"]

INTRO = """
This site shows how a mix of US-listed funds would have done in the past if you had invested a fixed amount
regularly. It also covers leveraged and inverse funds, and different rules for rebalancing.

**Three things to try**
1. On this page, pick a portfolio and a start month to see what your plan would have grown to.
2. Open **How do all start dates compare?** to see how much of that was the luck of when you started.
3. Build your own mix on the **Portfolios** page. Every page then uses it.

Your amounts are under **Your plan** in the sidebar (on a phone, tap **»** at the top left). Words with a dotted
underline and the **?** icons explain themselves when you hover over or tap them.

**What it can't tell you**
- What markets will do next. Even the pages that look ahead only rearrange the past or use returns you assume.
- What to buy. It knows nothing about your situation, and it is not advice.
- Exactly what happened before a fund existed. Those years are filled in from similar funds and indexes, or simulated;
  **Data and assumptions** shows where.
"""

ABOUT = f"""
A free tool for exploring how fund portfolios would have done in the past. It is a simulation based on historical
data, not advice, and it can contain mistakes. [Source code]({SOURCE})

**Data** comes from Yahoo Finance (fund and index prices), the Kenneth R. French Data Library (older market returns),
FRED at the Federal Reserve Bank of St. Louis (interest rates and inflation) and Robert Shiller (stock returns since
1871). None of them is connected to this site or endorses it.

**Privacy.** There are no accounts, and what you enter isn't saved to a file or a database. It goes to the server to
run the calculations, and results can stay in the server's memory for a while to save time. The site runs on
Streamlit Community Cloud, which collects its own usage statistics, and its fonts load from Google.
"""

MENU = {"Get help": None, "Report a bug": f"{SOURCE}/issues", "About": ABOUT}


def introduction(opening_page: bool) -> None:
    """A short guide on the opening page: open on arrival, folded once the visitor has looked at another page."""
    if not opening_page:
        st.session_state["intro_seen"] = True
        return
    with st.expander("New here? Start with this", icon=":material/waving_hand:",
                     expanded=not st.session_state.get("intro_seen", False)):
        st.markdown(INTRO)


def sidebar_footer(snap: Snapshot) -> None:
    sb, d = st.sidebar, snap.prices_through
    sb.caption(f"Prices through {d.day} {d:%b %Y} · [Source code]({SOURCE})")
    if snap.age_days() > S.LIMITS["stale_days"]:
        sb.warning("Newer prices haven't loaded for a while, so recent results are out of date.",
                   icon=":material/schedule:")
    with sb.expander("About, data credits and privacy"):
        st.markdown(ABOUT)
