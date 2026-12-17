"""Tests against real downloaded data. Run with `pytest -m network`."""
import re

import numpy as np
import pytest

from bt.config import load_settings
from bt.data import build_universe, fund_chain, source_price
from bt.letf import letf_funds, validate_letf

pytestmark = pytest.mark.network


@pytest.fixture(scope="module")
def universe():
    return build_universe()


def test_tqqq_tracking_within_tolerance():
    rep = validate_letf("TQQQ")
    assert rep.years > 15
    assert abs(rep.tracking_difference) < 0.01, rep.summary()


@pytest.mark.parametrize("fund", letf_funds(load_settings()))
def test_every_simulated_fund_tracks_its_real_fund(fund):
    """After calibration, each leveraged/inverse simulation is within ~1%/yr of the real fund since launch."""
    rep = validate_letf(fund)
    assert rep.years > 15, fund
    assert abs(rep.tracking_difference) < 0.01, rep.summary()


def test_borrow_rate_reaches_back_to_1934():
    import pandas as pd

    from bt.data import load_borrow_rate, load_fred

    rate = load_borrow_rate()
    dtb3 = load_fred("DTB3")
    assert rate.index[0] == pd.Timestamp("1934-01-01")
    before = rate[rate.index < dtb3.index[0]]
    months = pd.date_range("1934-01-01", dtb3.index[0] - pd.Timedelta(days=1), freq="MS")
    assert before.index.equals(pd.DatetimeIndex(months)), "monthly TB3MS points only, every month, none after DTB3 starts"
    assert rate.index.is_unique and rate.index.is_monotonic_increasing
    assert (before.between(0, 0.05)).all()  # 1934-53 T-bills were 0-2%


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
    # Phase 9 funds (decision D16)
    starts = {f: universe[f].start.year for f in ["VTI", "VT", "VXUS", "VEA", "VWO", "BND", "TLT"]}
    assert starts == {"VTI": 1926, "VT": 1990, "VXUS": 1990, "VEA": 1990, "VWO": 1994, "BND": 1986, "TLT": 1986}
    assert [b.proxy for b in universe["VTI"].boundaries] == ["FF_US_MARKET", "VTSMX"]
    assert [b.proxy for b in universe["VT"].boundaries] == ["VT_BLEND"]
    for fund in ["SSO", "UPRO", "SH", "SPXU"]:  # simulated on the VOO chain
        assert universe[fund].start == universe["VOO"].start, fund
    for fund in ["QLD", "PSQ", "SQQQ"]:
        assert universe[fund].start.year == 1985, fund
    assert universe["TMF"].start == universe["TLT"].start


def test_proxy_mutual_funds_track_their_etfs():
    """Each Vanguard mutual-fund proxy grows within 0.5%/yr of the ETF over their overlap."""
    from bt.data import source_returns
    from bt.letf import tracking_report

    for etf, proxy in [("VTI", "VTSMX"), ("VXUS", "VGTSX"), ("VEA", "VTMGX"), ("VWO", "VEIEX"),
                       ("BND", "VBMFX"), ("TLT", "VUSTX")]:
        rep = tracking_report(source_returns(proxy), source_returns(etf))
        assert rep.years > 10, etf
        assert abs(rep.tracking_difference) < 0.005, (etf, proxy, rep.summary())


def test_cpi_downloads_from_1913():
    import pandas as pd

    from bt.data import load_cpi

    cpi = load_cpi()
    assert cpi.index[0] == pd.Timestamp("1913-01-31")  # FRED's 1913-01-01, relabeled to month-end
    assert cpi.index.is_unique and cpi.index.is_monotonic_increasing and (cpi > 0).all()
    assert cpi.index[-1] > pd.Timestamp.today() - pd.DateOffset(months=4)
    yoy = cpi.pct_change(12).dropna()
    assert -0.17 < yoy.min() < -0.14  # 1921 deflation: about -16%
    assert 0.20 < yoy.max() < 0.25  # 1920 peak: about +24%


def test_real_mode_on_real_data():
    import pandas as pd

    from bt.engine import ContributionSchedule, load_market, run_single
    from bt.metrics import summarize
    from bt.rules import make_rule

    market = load_market()
    assert market.inflation is not None and not market.inflation.isna().any()
    assert len(market.inflation_filled) <= 3  # only the latest, unpublished months
    filled = market.inflation_filled  # empty right after a CPI release covers the last market month
    assert len(filled) == 0 or filled.min() > pd.Timestamp.today() - pd.DateOffset(months=4)
    assert pd.Timestamp("2025-10-31") in market.inflation_interpolated  # never published (shutdown)
    sched = ContributionSchedule(10_000, 0, 0)
    nom = run_single(market, {"VOO": 100}, "1996-12-31", 20, sched, make_rule("none"))
    real = run_single(market, {"VOO": 100}, "1996-12-31", 20, sched, make_rule("none"), real=True)
    cum = market.cumulative_inflation(["1996-12-31"], 240)[0]
    assert 0.45 < cum < 0.65  # CPI-U Dec 1996 -> Dec 2016 is about +54%
    assert real.value[0, -1] == pytest.approx(nom.value[0, -1] / (1 + cum), rel=1e-9)
    assert summarize(real, sched).twr_cagr.iloc[0] < summarize(nom, sched).twr_cagr.iloc[0] - 0.015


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
    assert any("Simulation based on historical data, not advice." in c.value for c in at.caption)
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
    next(w for w in at.get("segmented_control") if w.key == "window_years").set_value(30).run()  # 30-year windows
    ok(at, "30-year windows")

    # an unfinished edit on the Portfolios page leaves that portfolio out elsewhere
    at.switch_page("ui/page_portfolios.py").run()
    at.selectbox(key="builder_sel").set_value("100_tqqq").run()
    at.number_input(key="w::100_tqqq::TQQQ").set_value(25.0).run()
    at.switch_page("ui/page_start_dates.py").run()
    ok(at, "with a broken portfolio")
    assert any("100_tqqq" in w.value and "Portfolios page" in w.value for w in at.warning)
    assert "100_tqqq" not in at.session_state["roll_variants"]

    # real (start-date) dollars: every results page renders and says so
    at.switch_page("ui/page_what_if.py").run()
    dollars = lambda: next(w for w in at.get("segmented_control") if w.key == "dollars")  # noqa: E731
    dollars().set_value("real").run()  # the sidebar's Dollars toggle
    ok(at, "real mode, what if")
    assert at.session_state["dollars"] == "real"
    assert any("start-date dollars" in c.value for c in at.caption)
    for path in ["ui/page_start_dates.py", "ui/page_leverage.py", "ui/page_data.py"]:
        at.switch_page(path).run()
        ok(at, f"real mode, {path}")
        assert at.session_state["dollars"] == "real", path
    at.switch_page("ui/page_what_if.py").run()
    dollars().set_value("nominal").run()
    ok(at, "back to nominal")

    # an inverse fund: gross exposure appears next to net leverage
    at.switch_page("ui/page_portfolios.py").run()
    next(b for b in at.button if b.label == "New").click().run()
    at.selectbox(key="add_fund").set_value("VOO").run()
    at.selectbox(key="add_fund").set_value("SH").run()  # starts at 0%: what's left
    at.number_input(key="w::new portfolio::VOO").set_value(80.0).run()
    at.number_input(key="w::new portfolio::SH").set_value(20.0).run()
    ok(at, "inverse portfolio built")
    assert any("Gross exposure" in h.value for h in at.get("html"))
    at.switch_page("ui/page_leverage.py").run()
    at.selectbox(key="lev_variant").set_value("new portfolio").run()
    ok(at, "leverage page, inverse")
    assert any("holds an inverse fund" in i.value for i in at.info)
    assert len(at.get("plotly_chart")) >= 4  # net/gross line, weight, peak net box, peak gross box

    # every simulated fund's assumptions can be edited on the Data page
    at.switch_page("ui/page_data.py").run()
    at.selectbox(key="data_sim_fund").set_value("SQQQ").run()
    at.number_input(key="letf_spread::SQQQ").set_value(0.5).run()
    ok(at, "data page, SQQQ spread edited")
    assert at.session_state["letf_spread::SQQQ"] == 0.5
    at.selectbox(key="data_fund").set_value("VT").run()
    ok(at, "data page, VT splice")

    # trading costs: on by default (a "Costs paid" column), switched off on the Data page for every page
    at.number_input(key="cost_commission").set_value(1.0).run()
    ok(at, "data page, commission edited")
    at.switch_page("ui/page_what_if.py").run()
    assert any("Costs paid" in h.value for h in at.get("html"))
    assert any("after trading costs" in c.value for c in at.caption)
    at.switch_page("ui/page_data.py").run()
    at.toggle(key="costs_on").set_value(False).run()
    ok(at, "costs off")
    at.switch_page("ui/page_what_if.py").run()
    ok(at, "what if, costs off")
    assert at.session_state["costs_on"] is False and at.session_state["cost_commission"] == 1.0
    assert not any("Costs paid" in h.value for h in at.get("html"))
    assert any("free trading" in c.value for c in at.caption)
    at.switch_page("ui/page_data.py").run()
    at.toggle(key="costs_on").set_value(True).run()
    ok(at, "costs back on")

    at.switch_page("ui/page_what_if.py").run()
    at.selectbox(key="single_variant").set_value("100_qqq").run()  # Nasdaq data starts in 1985
    at.date_input(key="start").set_value(dt.date(1980, 1, 1)).run()  # before most funds exist
    ok(at, "invalid start")
    assert any("can't start" in w.value for w in at.warning)


def test_four_percent_rule_on_real_data():
    """30-year 4% rule from a lump sum: S&P 500 fails only in the known bad start years (1929, mid-1960s),
    and real-dollar mode gives the same answer as nominal (it only restates the dollars)."""
    import pandas as pd

    from bt.config import load_settings
    from bt.engine import ContributionSchedule, load_market
    from bt.rolling import run_rolling
    from bt.rules import make_rule

    market = load_market(load_settings())
    sched = ContributionSchedule(1_000_000, 0, 0, withdraw_years=30, withdraw_rate=0.04)
    nominal = run_rolling(market, {"voo": {"VOO": 100}}, [make_rule("none")], 30, sched)
    real = run_rolling(market, {"voo": {"VOO": 100}}, [make_rule("none")], 30, sched, real=True)
    assert len(nominal) > 700 and 0.8 < nominal["success"].mean() < 1.0
    failed_years = set(nominal.loc[nominal["success"] == 0, "start"].dt.year)
    assert {1929, 1966} <= failed_years and not failed_years & set(range(1975, 1997))
    assert (real["success"] == nominal["success"]).all()
    assert (real["depleted_at"].fillna(pd.Timestamp(0)) == nominal["depleted_at"].fillna(pd.Timestamp(0))).all()


def test_withdrawal_pages_run_without_errors():
    """Headless run of the withdrawal flow: turn it on from 'Will it last?', then every page uses the plan."""
    import datetime as dt

    from streamlit.testing.v1 import AppTest

    from bt.config import ROOT

    def ok(at, where):
        assert not at.exception, (where, [e.value for e in at.exception])

    def takeaway(at):
        return next(h.value for h in at.get("html") if 'class="ep-takeaway"' in h.value)

    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=300).run()
    at.switch_page("ui/page_last.py").run()
    ok(at, "will it last, off")
    assert at.title[0].value == "Will it last?"
    assert any("Then withdraw" in i.value for i in at.info)
    next(b for b in at.button if b.label == "Turn on withdrawals").click().run()
    ok(at, "will it last, on")
    assert at.session_state["withdraw_on"] is True
    assert len(at.get("plotly_chart")) == 2  # success rate by withdrawal rate, every window's path
    assert "lasted" in takeaway(at) and len(at.dataframe) == 1

    at.switch_page("ui/page_what_if.py").run()
    at.selectbox(key="single_variant").set_value("100_voo").run()
    at.date_input(key="start").set_value(dt.date(1966, 1, 31)).run()
    ok(at, "what if 1966")
    assert any("0 contributing + 30 withdrawing" in m.value for m in at.markdown)
    assert any("Ran out" in h.value and "Total withdrawn" in h.value for h in at.get("html"))
    assert "It ran out in" in takeaway(at)

    at.number_input(key="plan_accumulate").set_value(10).run()
    at.selectbox(key="withdraw_strategy").set_value("percent_of_value").run()
    next(w for w in at.get("segmented_control") if w.key == "dollars").set_value("real").run()
    ok(at, "contribute 10 years, % of value, real")
    for path in ["ui/page_start_dates.py", "ui/page_leverage.py", "ui/page_last.py", "ui/page_data.py"]:
        at.switch_page(path).run()
        ok(at, path)
    at.switch_page("ui/page_start_dates.py").run()
    assert "ep-takeaway\">With withdrawals," in takeaway(at)

    at.number_input(key="plan_accumulate").set_value(0).run()
    at.number_input(key="plan_initial").set_value(0).run()
    ok(at, "nothing to withdraw from")
    assert any("initial lump sum" in w.value for w in at.warning)

    at.number_input(key="plan_initial").set_value(1000).run()
    at.toggle(key="withdraw_on").set_value(False).run()
    at.switch_page("ui/page_what_if.py").run()
    ok(at, "withdrawals off")
    assert at.slider(key="horizon").value == 20  # the page's own horizon is back


def test_contribution_day_pages_run_without_errors():
    """Headless run with a contribution day: the What if page compares days, every page uses the plan's day."""
    import datetime as dt

    from streamlit.testing.v1 import AppTest

    from bt.config import ROOT

    def ok(at, where):
        assert not at.exception, (where, [e.value for e in at.exception])

    def day_table(at):
        return next((h.value for h in at.get("html") if ">Contribution day</th>" in h.value), None)

    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=300).run()
    ok(at, "default page")
    table = day_table(at)  # the comparison sits in an expander, rendered either way
    assert table and "Month-end" in table and "Day 1" in table and "Day 15" in table and "your plan" in table
    assert any("Changing only the contribution day" in h.value or "almost no difference" in h.value
               for h in at.get("html"))

    at.selectbox(key="contribution_day").set_value(10).run()
    ok(at, "day 10")
    assert at.session_state["contribution_day"] == 10
    assert any("on or after the 10th of each month" in c.value for c in at.caption)
    table = day_table(at)
    assert "Day 10" in table and "Day 1<" in table  # the plan's day joins month-end, day 1 and day 15

    # a multi-fund portfolio: the comparison runs one rule, picked next to the table
    at.switch_page("ui/page_portfolios.py").run()
    next(b for b in at.button if b.label == "New").click().run()
    at.selectbox(key="add_fund").set_value("VOO").run()
    at.selectbox(key="add_fund").set_value("TQQQ").run()
    at.number_input(key="w::new portfolio::VOO").set_value(85.0).run()
    at.number_input(key="w::new portfolio::TQQQ").set_value(15.0).run()
    at.switch_page("ui/page_what_if.py").run()
    at.selectbox(key="single_variant").set_value("new portfolio").run()
    ok(at, "what if, two funds, day 10")
    next(w for w in at.get("segmented_control") if w.key == "timing_rule").set_value("buy_only").run()
    ok(at, "comparison for buy-only")
    assert any("rule (Buy-only)" in c.value for c in at.caption)
    for path in ["ui/page_start_dates.py", "ui/page_leverage.py", "ui/page_last.py", "ui/page_data.py"]:
        at.switch_page(path).run()
        ok(at, f"day 10, {path}")
        assert at.session_state["contribution_day"] == 10, path

    # withdrawals and real dollars on a contribution day
    at.switch_page("ui/page_last.py").run()
    next(b for b in at.button if b.label == "Turn on withdrawals").click().run()
    next(w for w in at.get("segmented_control") if w.key == "dollars").set_value("real").run()
    ok(at, "will it last, day 10, real")
    at.switch_page("ui/page_what_if.py").run()
    assert at.selectbox(key="single_variant").value == "new portfolio"  # remembered across all those pages
    at.selectbox(key="single_variant").set_value("100_voo")  # the only one with a history back to 1972
    at.date_input(key="start").set_value(dt.date(1972, 5, 20)).run()
    ok(at, "what if, withdrawals on day 10")
    assert "Years lasted" in day_table(at)


def test_bond_payout_history():
    """Bond funds' interest goes back to the 1980s through their proxies, without capital-gain spikes."""
    from bt.data import load_interest

    y = load_interest()
    assert list(y.columns) == ["BND", "TLT"]
    assert y["BND"].dropna().index[0].year == 1987 and y["TLT"].dropna().index[0].year == 1986
    for fund in y:
        year = y[fund].dropna().groupby(y[fund].dropna().index.year).mean()
        assert 0.06 < year[1990] < 0.10 and 0.01 < year[2021] < 0.03, fund
        assert y[fund].max() < 0.10  # VUSTX paid out 14% in 1992, mostly capital gains
        assert (y[fund].dropna().pct_change().dropna().abs() < 0.25).all(), fund  # no jump where the proxy hands over


def test_taxable_account_pages_run_without_errors():
    """Headless run in a taxable account: after-tax columns and takeaways on every page, and the Data page's inputs."""
    from streamlit.testing.v1 import AppTest

    from bt.config import ROOT

    def ok(at, where):
        assert not at.exception, (where, [e.value for e in at.exception])

    def control(at, key):
        return next(w for w in at.get("segmented_control") if w.key == key)

    def html(at):
        return " ".join(h.value for h in at.get("html"))

    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=300).run()
    ok(at, "default page")
    assert at.session_state["account"] == "tax_deferred" and "After-tax" not in html(at)
    assert any("tax-deferred account (no taxes)" in c.value for c in at.caption)

    at.switch_page("ui/page_portfolios.py").run()
    next(b for b in at.button if b.label == "New").click().run()
    at.selectbox(key="add_fund").set_value("UPRO").run()
    at.selectbox(key="add_fund").set_value("TMF").run()
    at.number_input(key="w::new portfolio::UPRO").set_value(55.0).run()
    at.number_input(key="w::new portfolio::TMF").set_value(45.0).run()
    at.switch_page("ui/page_what_if.py").run()
    at.selectbox(key="single_variant").set_value("new portfolio").run()
    control(at, "account").set_value("taxable").run()
    ok(at, "taxable, what if")
    for label in ["After-tax final value", "Tax drag", "Taxes paid", "Tax to cash out"]:
        assert label in html(at), label
    assert "triggered the most tax on sales" in html(at)
    assert any("in a taxable account" in c.value for c in at.caption)
    control(at, "dollars").set_value("real").run()
    ok(at, "taxable, real")
    for path in ["ui/page_start_dates.py", "ui/page_leverage.py", "ui/page_last.py", "ui/page_data.py"]:
        at.switch_page(path).run()
        ok(at, f"taxable, {path}")
        assert at.session_state["account"] == "taxable", path

    before = at.session_state["div_yield::VOO"]
    at.number_input(key="tax_gains").set_value(25.0).run()
    ok(at, "gains rate edited")
    assert any("These apply now" in c.value for c in at.caption)
    assert any("Interest actually paid" in c.value and "BND" in c.value and "TLT" in c.value for c in at.caption)
    at.number_input(key="tax_ordinary").set_value(35.0).run()
    at.toggle(key="tax_interest_history").set_value(False).run()
    ok(at, "ordinary rate and interest history edited")
    assert not any("Interest actually paid" in c.value for c in at.caption)
    at.switch_page("ui/page_start_dates.py").run()
    ok(at, "start dates after the edit")
    assert at.session_state["tax_gains"] == 25.0 and at.session_state["div_yield::VOO"] == before
    assert "after selling everything and paying the taxes" in html(at)
    assert at.multiselect(key="roll_metrics_tax").value[0] == "multiple_after_tax"
    at.switch_page("ui/page_data.py").run()
    at.button(key="reset_taxes").click().run()
    ok(at, "taxes reset")
    assert at.session_state["tax_gains"] == 15.0 and at.session_state["tax_ordinary"] == 22.0
    assert at.session_state["tax_interest_history"] is True

    at.switch_page("ui/page_last.py").run()
    next(b for b in at.button if b.label == "Turn on withdrawals").click().run()
    ok(at, "will it last, taxable")
    at.number_input(key="plan_initial").set_value(100_000).run()
    for path in ["ui/page_what_if.py", "ui/page_start_dates.py"]:
        at.switch_page(path).run()
        ok(at, f"withdrawing, taxable, {path}")
    control(at, "account").set_value("tax_deferred").run()
    ok(at, "back to tax-deferred")
    assert "after selling everything" not in html(at)


def test_montecarlo_on_real_data():
    """Resampled S&P 500 history lands near the rolling windows' middle, with wider tails, on budget."""
    import time

    from bt.engine import ContributionSchedule, load_market
    from bt.montecarlo import Sampling, pool_table, run_montecarlo
    from bt.rolling import RollingTimings, default_rules, run_rolling

    settings = load_settings()
    market = load_market(settings)
    sched, rules = ContributionSchedule(1_000, 100, 10), default_rules(settings)
    ports = {"voo": {"VOO": 100}, "mix": {"VOO": 40, "AVUV": 15, "TLT": 15, "TQQQ": 30}}
    assert pool_table(market, ports).loc["voo", "months"] > 1150
    t0 = time.perf_counter()
    mc = run_montecarlo(market, {"mix": ports["mix"]}, rules, 30, sched, Sampling(), timings=RollingTimings())
    assert time.perf_counter() - t0 < 10
    assert len(mc) == 2000 * len(rules) and mc[["final_value", "irr", "max_drawdown"]].notna().all().all()
    mc = run_montecarlo(market, {"voo": ports["voo"]}, rules[:1], 30, sched)
    rolling = run_rolling(market, {"voo": ports["voo"]}, rules[:1], 30, sched)
    assert abs(mc["irr"].median() - rolling["irr"].median()) < 0.02
    assert mc["irr"].quantile(0.05) < rolling["irr"].quantile(0.05)
    assert mc["irr"].quantile(0.95) > rolling["irr"].quantile(0.95)


def test_montecarlo_page_runs_without_errors():
    """Headless run of 'What might happen?': settings persist, and every feature flows through."""
    from streamlit.testing.v1 import AppTest

    from bt.config import ROOT

    def ok(at, where):
        assert not at.exception, (where, [e.value for e in at.exception])

    def takeaway(at):
        return next(h.value for h in at.get("html") if 'class="ep-takeaway"' in h.value)

    def control(at, key):
        return next(w for w in at.get("segmented_control") if w.key == key)

    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=300).run()
    at.switch_page("ui/page_might_happen.py").run()
    ok(at, "default")
    assert at.title[0].value == "What might happen?"
    assert any("Resampled history, not a forecast." in w.value for w in at.warning)
    assert "Across 2,000 resampled 20-year paths" in takeaway(at)
    assert len(at.get("plotly_chart")) == 1 and len(at.dataframe) == 3  # chances, percentiles, pools
    note = next(i.value for i in at.info if "replay different stretches of history" in i.value)
    assert all(v in note for v in at.session_state["portfolios"])
    first = takeaway(at)

    at.number_input(key="mc_from_year").set_value(int(re.search(r"\*\* to (\d{4})", note)[1])).run()
    ok(at, "from the year it suggests")
    assert not any("different stretches" in i.value for i in at.info)
    assert takeaway(at) != first
    at.number_input(key="mc_seed").set_value(1).run()
    at.number_input(key="mc_paths").set_value(500).run()
    at.number_input(key="mc_block").set_value(1).run()
    at.number_input(key="mc_target").set_value(250_000).run()
    ok(at, "sampling settings")
    assert "Across 500 resampled" in takeaway(at) and "reached $250,000" in takeaway(at)
    assert any("one month at a time" in w.value for w in at.warning)

    # a leveraged mix: every rule, in the fan chart too
    at.switch_page("ui/page_portfolios.py").run()
    next(b for b in at.button if b.label == "New").click().run()
    at.selectbox(key="add_fund").set_value("UPRO").run()
    at.selectbox(key="add_fund").set_value("TMF").run()
    at.number_input(key="w::new portfolio::UPRO").set_value(55.0).run()
    at.number_input(key="w::new portfolio::TMF").set_value(45.0).run()
    at.switch_page("ui/page_might_happen.py").run()
    ok(at, "back, with a new portfolio")
    assert at.number_input(key="mc_paths").value == 500 and at.number_input(key="mc_seed").value == 1
    at.selectbox(key="mc_fan_variant").set_value("new portfolio").run()
    at.selectbox(key="mc_fan_rule").set_value("buy_only").run()
    ok(at, "fan for buy-only")

    # taxable, real dollars, a contribution day, then withdrawals
    control(at, "account").set_value("taxable").run()
    control(at, "dollars").set_value("real").run()
    at.selectbox(key="contribution_day").set_value(15).run()
    ok(at, "taxable, real, day 15")
    assert "after selling everything and paying the taxes" in takeaway(at) and "start-date dollars" in takeaway(at)
    assert at.multiselect(key="mc_metrics_tax").value[0] == "multiple_after_tax"
    at.number_input(key="plan_initial").set_value(100_000).run()
    at.toggle(key="withdraw_on").set_value(True).run()
    ok(at, "withdrawing")
    assert 'ep-takeaway">With withdrawals,' in takeaway(at) and "of paths" in takeaway(at)
    assert list(at.dataframe[0].value.columns)[0] == "Success rate"
    at.toggle(key="withdraw_on").set_value(False).run()
    at.switch_page("ui/page_start_dates.py").run()
    ok(at, "start dates still fine")


def test_contribution_schedule_pages_run_without_errors():
    """Headless run with weekly and daily contributions: the What if comparison, and every page on the plan's schedule."""
    from streamlit.testing.v1 import AppTest

    from bt.config import ROOT

    def ok(at, where):
        assert not at.exception, (where, [e.value for e in at.exception])

    def control(at, key):
        return next(w for w in at.get("segmented_control") if w.key == key)

    def table(at):
        return next((h.value for h in at.get("html") if ">How often</th>" in h.value), None)

    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=300).run()
    ok(at, "default")
    assert at.selectbox(key="contribution_day").label == "Contribution day"
    assert all(word in table(at) for word in ("Monthly", "Twice a month", "Weekly", "Daily"))
    assert any("Going in sooner accounts for" in h.value for h in at.get("html"))

    at.selectbox(key="frequency").set_value("weekly").run()
    ok(at, "weekly")
    assert at.selectbox(key="contribution_day").label == "Monthly check day"
    assert any("About $23 a week" in c.value for c in at.sidebar.caption)
    assert any("weekly, on each week's last trading day" in c.value for c in at.caption)

    at.switch_page("ui/page_portfolios.py").run()
    next(b for b in at.button if b.label == "New").click().run()
    at.selectbox(key="add_fund").set_value("UPRO").run()
    at.selectbox(key="add_fund").set_value("TMF").run()
    at.number_input(key="w::new portfolio::UPRO").set_value(55.0).run()
    at.number_input(key="w::new portfolio::TMF").set_value(45.0).run()
    at.selectbox(key="frequency").set_value("daily").run()
    for path in ("start_dates", "last", "might_happen", "leverage", "data", "what_if"):
        at.switch_page(f"ui/page_{path}.py").run()
        ok(at, path)
        assert at.session_state["frequency"] == "daily", path

    at.selectbox(key="single_variant").set_value("new portfolio").run()
    control(at, "timing_rule").set_value("hybrid_k1.5").run()
    ok(at, "a threshold rule")
    assert any("crosses a limit" in h.value for h in at.get("html"))

    # taxable, real dollars, day 15, then withdrawals with and without contribution years
    control(at, "account").set_value("taxable").run()
    control(at, "dollars").set_value("real").run()
    at.selectbox(key="contribution_day").set_value(15).run()
    ok(at, "taxable, real, day 15")
    at.toggle(key="withdraw_on").set_value(True).run()
    ok(at, "withdrawing only")
    assert table(at) is None  # nothing is contributed after the start
    at.number_input(key="plan_accumulate").set_value(5).run()
    at.number_input(key="plan_withdraw_years").set_value(10).run()
    ok(at, "contribute, then withdraw")
    assert table(at) is not None
    for path in ("last", "might_happen", "start_dates"):
        at.switch_page(f"ui/page_{path}.py").run()
        ok(at, path)


def test_forecast_track_record_on_real_data():
    """The evidence behind Phase 16's starting numbers (decision D40) still holds."""
    from bt.config import load_settings
    from bt.engine import load_market
    from bt.forecast import track_record

    settings = load_settings()
    rec = track_record(load_market(settings), settings)
    assert (rec["bonds"]["guide"] < rec["bonds"]["average"]).all()  # yields beat the average so far
    assert rec["bonds"].loc["BND", "guide"] < 0.01
    stocks = rec["stocks"]
    assert stocks["guide"].iloc[0] < stocks["average"].iloc[0] and stocks["guide"].iloc[1] > stocks["average"].iloc[1]
    assert (rec["range"]["inside"] > 0.9).all()


def test_assumed_returns_page_runs_without_errors():
    """Headless run of "My assumptions": presets, a fund of its own, leveraged funds, real, taxable, withdrawals."""
    from streamlit.testing.v1 import AppTest

    from bt.config import ROOT

    def ok(at, where):
        assert not at.exception, (where, [e.value for e in at.exception])

    def control(at, key):
        return next(w for w in at.get("segmented_control") if w.key == key)

    def takeaway(at):
        return next(h.value for h in at.get("html") if "ep-takeaway" in h.value)

    def press(at, label):
        next(b for b in at.button if b.label == label).click().run()
        ok(at, label)

    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=300).run()
    at.switch_page("ui/page_might_happen.py").run()
    ok(at, "default")
    before = takeaway(at)
    control(at, "returns_mode").set_value("assumed").run()
    ok(at, "assumed")
    assert any("A forecast built on the returns you assumed" in w.value for w in at.warning)
    assert not any("not a forecast" in w.value for w in at.warning)
    assert "not a prediction" in takeaway(at)
    start = at.number_input(key="fc_stocks").value
    assert 5 < start < 12 and any("FRED" in c.value for c in at.caption)
    assert any("as in history" in " ".join(map(str, d.value.columns)) for d in at.dataframe)
    assert any(s.value == "What if I'm wrong?" for s in at.subheader)

    press(at, "Valuation-based")
    assert at.number_input(key="fc_stocks").value < start
    press(at, "History's averages")
    assert at.number_input(key="fc_stocks").value > start
    press(at, "Starting numbers")
    assert at.number_input(key="fc_stocks").value == start
    at.multiselect(key="fc_own").set_value(["QQQ"]).run()
    at.number_input(key="fc_rate::QQQ").set_value(12.0).run()
    ok(at, "QQQ on its own")
    at.toggle(key="fc_check").set_value(True).run()
    ok(at, "track record")

    # it survives a page switch
    at.switch_page("ui/page_start_dates.py").run()
    ok(at, "start dates")
    at.switch_page("ui/page_might_happen.py").run()
    assert at.session_state["returns_mode"] == "assumed" and at.number_input(key="fc_rate::QQQ").value == 12.0

    at.selectbox(key="mc_fan_variant").set_value("100_tqqq").run()
    at.selectbox(key="frequency").set_value("weekly").run()
    control(at, "account").set_value("taxable").run()
    control(at, "dollars").set_value("real").run()
    ok(at, "taxable, real, weekly")
    at.number_input(key="plan_initial").set_value(100_000).run()
    at.toggle(key="withdraw_on").set_value(True).run()
    ok(at, "withdrawing")
    assert "the money lasted in" in takeaway(at)

    at.toggle(key="withdraw_on").set_value(False).run()
    at.number_input(key="plan_initial").set_value(1_000).run()
    at.selectbox(key="frequency").set_value("monthly").run()
    control(at, "account").set_value("tax_deferred").run()
    control(at, "dollars").set_value("nominal").run()
    control(at, "returns_mode").set_value("history").run()
    ok(at, "back to history")
    assert takeaway(at) == before
