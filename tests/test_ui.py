"""Headless test of the Portfolios page. It needs no market data, so it runs offline."""
import pytest
import yaml

from bt import portfolios as pf
from bt.config import ROOT, load_portfolios


@pytest.fixture()
def builder(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    target = tmp_path / "portfolios.yaml"
    monkeypatch.setattr(pf, "PORTFOLIOS_FILE", target)  # never touch the real config
    # app.py opens on a page that loads market data, so mount the Portfolios page on its own,
    # with the same setup app.py does (shared state, styles).
    harness = f"""
import streamlit as st
from ui import state as S
st.html(f"<style>{{S.CSS}}</style>")
S.init_state()
st.navigation([st.Page({str(ROOT / "ui" / "page_portfolios.py")!r}, default=True)]).run()
"""
    at = AppTest.from_string(harness, default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    return at, target


def button(at, label):
    return next(b for b in at.button if b.label == label)


def test_builder_edits_scales_and_saves(builder):
    at, target = builder
    assert at.selectbox(key="builder_sel").value == next(iter(load_portfolios()))
    assert "Everything is saved." in [c.value for c in at.caption]

    at.selectbox(key="builder_sel").set_value("100_qqq").run()
    assert at.text_input(key="builder_name").value == "100_qqq"
    at.selectbox(key="add_fund").set_value("TQQQ").run()  # nothing left over, so it starts at 0%
    at.number_input(key="w::100_qqq::TQQQ").set_value(5.0).run()
    assert any("add up to 105%" in w.value for w in at.warning)
    assert button(at, "Save to portfolios.yaml").disabled  # can't save an invalid portfolio

    button(at, "Scale to 100% (now 105%)").click().run()
    weights = at.session_state["portfolios"]["100_qqq"]
    assert sum(weights.values()) == pytest.approx(100.0)
    assert weights["TQQQ"] == pytest.approx(5 / 1.05, abs=0.01)
    assert not at.warning

    at.text_input(key="builder_name").set_value("qqq tilt").run()
    assert "qqq tilt" in at.session_state["portfolios"] and "100_qqq" not in at.session_state["portfolios"]
    assert "Unsaved changes. The other pages already use them." in [c.value for c in at.caption]

    button(at, "Save to portfolios.yaml").click().run()
    assert not at.exception, [e.value for e in at.exception]
    saved = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert "qqq tilt" in saved and sum(saved["qqq tilt"].values()) == pytest.approx(100.0)
    assert isinstance(next(iter(saved)), str)


def test_builder_new_portfolio_needs_funds(builder):
    at, _ = builder
    button(at, "New").click().run()
    assert at.selectbox(key="builder_sel").value == "new portfolio"
    assert any("Add at least one fund" in w.value for w in at.warning)

    at.selectbox(key="add_fund").set_value("VOO").run()
    assert at.session_state["portfolios"]["new portfolio"] == {"VOO": 100.0}
    at.selectbox(key="add_fund").set_value("TQQQ").run()  # nothing left over, so it starts at 0%
    assert any("above 0%" in w.value for w in at.warning)

    button(at, "Discard changes").click().run()
    assert "new portfolio" not in at.session_state["portfolios"]


def test_duplicate_name_is_rejected(builder):
    at, _ = builder
    at.text_input(key="builder_name").set_value("100_qqq").run()
    assert any("already exists" in e.value for e in at.error)
    assert "100_voo" in at.session_state["portfolios"]


# ---------------------------------------------------------------------------
# Shared helpers: choices that outlive a page, notes about the data
# ---------------------------------------------------------------------------
PAGES = """
import streamlit as st
from bt import charts
from ui import state as S
S.init_state()
if st.sidebar.toggle("Another page", key="away"):
    st.stop()
ports = S.ready_portfolios()
chosen = S.pick_portfolios(ports, key="p")
variant = S.choose("Portfolio", list(ports), key="one")
log = S.log_toggle(st, "log")
rule = st.segmented_control("Rule", ["none", "buy_only"], key=S.remember_choice("rule", ["none", "buy_only"]), required=True)
st.text(f"{list(chosen)}|{variant}|{log}|{rule}")
"""


@pytest.fixture()
def pages():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_string(PAGES, default_timeout=60)
    at.session_state["portfolios"] = {"a": {"VOO": 100.0}, "b": {"QQQ": 100.0}, "c": {"VOO": 50.0, "QQQ": 50.0}}
    return at.run()


def widget(at, kind, key):
    return next(w for w in at.get(kind) if w.key == key)


def visit_another_page(at):
    at.sidebar.toggle(key="away").set_value(True).run()
    assert not at.text
    return at.sidebar.toggle(key="away").set_value(False).run()


def test_choices_survive_a_visit_to_another_page(pages):
    at = pages
    assert at.text[0].value == "['a', 'b', 'c']|a|True|none"
    widget(at, "pills", "p").set_value(["b"])
    at.selectbox(key="one").set_value("c")
    at.toggle(key="log").set_value(False)
    widget(at, "segmented_control", "rule").set_value("buy_only").run()
    want = "['b']|c|False|buy_only"
    assert at.text[0].value == want
    for _ in range(2):
        assert visit_another_page(at).text[0].value == want
    assert not at.exception


def test_picked_portfolios_follow_the_portfolio_list(pages):
    at = pages
    widget(at, "pills", "p").set_value(["b"]).run()
    at.session_state["portfolios"] = {"b": {"QQQ": 100.0}, "new": {"VOO": 100.0}}  # a and c deleted, one added
    assert at.run().text[0].value == "['b', 'new']|b|True|none"
    assert widget(at, "pills", "p").set_value([]).run().text[0].value.startswith("[]|"), "unpicking everything stays that way"


NOTES = """
from ui import state as S
S.init_state()
S.check_plan(["BBB"])
S.check_plan(["AAA"])
"""


def test_out_of_date_prices_are_named_on_pages_that_use_them(monkeypatch, synthetic_universe, synthetic_cpi):
    from streamlit.testing.v1 import AppTest

    from bt.engine import prepare_market
    from ui import state

    s = synthetic_universe["BBB"]
    s.returns, s.price = s.returns[:"2009-09-15"], s.price[:"2009-09-15"]
    market = prepare_market(synthetic_universe, {"DDD": 3}, synthetic_cpi)
    monkeypatch.setattr(state, "market", lambda: market)
    at = AppTest.from_string(NOTES, default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    assert len(at.warning) == 1, "only the page that holds the fund says so"
    assert "BBB (last price 15 Sep 2009)" in at.warning[0].value


SHORT = """
import pandas as pd
from bt.rolling import crash_overlap
from ui import state as S
S.init_state()
ports = {"long": {"AAA": 100.0}, "short": {"AAA": 50.0, "DDD": 50.0}}
S.short_history_note(ports, crash_overlap(S.market(), ports, 9, {}), 9)
"""


def test_portfolios_with_too_little_history_are_named(monkeypatch, market):
    from streamlit.testing.v1 import AppTest

    from ui import state

    monkeypatch.setattr(state, "market", lambda: market)
    first = market.monthly["DDD"].first_valid_index()
    assert first > market.monthly["AAA"].first_valid_index()
    at = AppTest.from_string(SHORT, default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    assert [w.value.split(":** ")[1].split(".")[0] for w in at.warning] == [f"short (history from {first:%b %Y})"]
