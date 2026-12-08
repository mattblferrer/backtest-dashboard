"""Headless test of the Portfolios page. It needs no market data, so it runs offline."""
import pytest
import yaml

from bt import portfolios as pf
from bt.config import ROOT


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
    assert at.selectbox(key="builder_sel").value == "100_voo"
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
