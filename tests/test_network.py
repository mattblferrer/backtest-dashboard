"""Tests against real downloaded data. Run with `pytest -m network`."""
import numpy as np
import pytest

from bt.config import load_settings
from bt.data import build_universe, fund_chain, source_price
from bt.letf import validate_fund

pytestmark = pytest.mark.network


@pytest.fixture(scope="module")
def universe():
    return build_universe()


def test_tqqq_tracking_within_tolerance():
    rep = validate_fund("TQQQ")
    assert rep.years > 15
    assert abs(rep.tracking_difference) < 0.01, rep.summary()


def test_every_fund_builds_and_matches_its_real_price(universe):
    settings = load_settings()
    for fund, s in universe.items():
        real = source_price(fund_chain(fund, settings)[0], settings)
        common = real.index.intersection(s.price.index)
        np.testing.assert_allclose(s.price.reindex(common), real.reindex(common), rtol=1e-8, err_msg=fund)
        assert s.returns.index.is_unique and s.returns.index.is_monotonic_increasing, fund


def test_proxies_extend_history(universe):
    assert universe["VOO"].start.year <= 1930
    assert universe["QQQM"].start.year == 1985
    assert universe["TQQQ"].start.year == 1985
    assert universe["AVDV"].start.year == 1990
    assert universe["VOO"].boundaries[-1].real == "VOO"
    assert [b.proxy for b in universe["QQQM"].boundaries] == ["NDX", "QQQ"]


def test_engine_runs_every_portfolio_on_real_data():
    from bt.config import load_portfolios
    from bt.engine import ContributionSchedule, load_market, run_single
    from bt.metrics import summarize
    from bt.rules import make_rule

    market = load_market()
    sched = ContributionSchedule(1_000, 100, 10)
    for name, weights in load_portfolios().items():
        funds = list(weights)
        start = market.valid_starts(funds, 240)[0]
        for rule in [make_rule("none"), make_rule("calendar", freq="yearly")]:
            res = run_single(market, weights, start, 20, sched, rule)
            s = summarize(res, sched).iloc[0]
            assert s.contributed == sched.total(240)
            assert -1 < s.max_drawdown <= 0 and -0.5 < s.irr < 0.6, (name, rule)


def test_sp500_1997_2016_drawdown_is_historical():
    from bt.engine import ContributionSchedule, daily_path, load_market, run_single
    from bt.metrics import max_drawdown
    from bt.rules import make_rule

    market = load_market()
    res = run_single(market, {"VOO": 100}, "1996-12-31", 20, ContributionSchedule(10_000, 0, 0), make_rule("none"))
    dd = max_drawdown(daily_path(market, res)["nav"].to_numpy())
    assert -0.57 < dd < -0.53  # S&P 500 TR peak-to-trough 2007-2009 is about -55%


def test_60_40_voo_qqq_yearly_matches_independent_calculation():
    import pandas as pd

    from bt.engine import ContributionSchedule, load_market, run_single
    from bt.rules import make_rule
    from tests.test_rules import reference_yearly_rebalanced

    market = load_market()
    sched = ContributionSchedule(1_000, 100, 10)
    start, years = pd.Timestamp("1999-03-31"), 25
    res = run_single(market, {"VOO": 60, "QQQ": 40}, start, years, sched, make_rule("calendar", freq="yearly"))
    i = market.monthly.index.get_loc(start)
    R = market.monthly[["VOO", "QQQ"]].iloc[i + 1 : i + 1 + years * 12]
    expected = reference_yearly_rebalanced(R, {"VOO": 0.6, "QQQ": 0.4}, sched)
    assert res.value[0, -1] == pytest.approx(expected, rel=1e-6)


def test_rolling_all_variants_and_rules_within_budget():
    import time

    from bt.config import load_portfolios
    from bt.engine import ContributionSchedule, load_market
    from bt.rolling import default_rules, run_rolling

    settings = load_settings()
    market = load_market(settings)
    t0 = time.perf_counter()
    res = run_rolling(market, load_portfolios(), default_rules(settings), 20, ContributionSchedule(1_000, 100, 10))
    assert time.perf_counter() - t0 < 30
    assert res.groupby(["variant", "rule"]).size().min() > 150
    assert res[["final_value", "irr", "max_drawdown"]].notna().all().all()


def test_streamlit_app_runs_without_errors():
    """Headless run of app.py: every page renders, inputs persist across pages, edits flow through."""
    import datetime as dt

    from streamlit.testing.v1 import AppTest

    from bt.config import ROOT

    def ok(at, where):
        assert not at.exception, (where, [e.value for e in at.exception])

    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=300).run()
    ok(at, "default page")
    assert at.title[0].value == "What if I'd started in…?"
    assert any("Historical simulation, not a forecast or advice." in c.value for c in at.caption)
    assert len(at.get("plotly_chart")) == 3

    pages = {
        "ui/page_start_dates.py": "How do all start dates compare?",
        "ui/page_leverage.py": "Leverage creep",
        "ui/page_data.py": "Data and assumptions",
        "ui/page_portfolios.py": "Portfolios",
    }
    for path, title in pages.items():
        at.switch_page(path).run()
        ok(at, path)
        assert at.title[0].value == title
        if path != "ui/page_portfolios.py":
            assert len(at.get("plotly_chart")) >= 2, path

    # shared inputs survive page switches
    at.switch_page("ui/page_what_if.py").run()
    at.slider(key="horizon").set_value(25).run()
    at.slider(key="hybrid_k").set_value(1.25).run()
    at.switch_page("ui/page_leverage.py").run()
    ok(at, "leverage after edits")
    assert at.slider(key="horizon").value == 25 and at.slider(key="hybrid_k").value == 1.25

    at.switch_page("ui/page_start_dates.py").run()
    at.get("segmented_control")[0].set_value(30).run()  # 30-year windows
    ok(at, "30-year windows")

    # an unfinished edit on the Portfolios page leaves that portfolio out elsewhere
    at.switch_page("ui/page_portfolios.py").run()
    at.selectbox(key="builder_sel").set_value("100_tqqq").run()
    at.number_input(key="w::100_tqqq::TQQQ").set_value(25.0).run()
    at.switch_page("ui/page_start_dates.py").run()
    ok(at, "with a broken portfolio")
    assert any("100_tqqq" in w.value and "Portfolios page" in w.value for w in at.warning)
    assert "100_tqqq" not in at.session_state["roll_variants"]

    at.switch_page("ui/page_what_if.py").run()
    at.selectbox(key="single_variant").set_value("100_qqq").run()  # Nasdaq data starts in 1985
    at.date_input(key="start").set_value(dt.date(1980, 1, 1)).run()  # before most funds exist
    ok(at, "invalid start")
    assert any("can't start" in w.value for w in at.warning)
