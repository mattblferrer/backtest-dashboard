"""Offline tests for the real-dollar (inflation-adjusted) mode (Phase 8)."""
import numpy as np
import pandas as pd
import pytest

from bt.data import cpi_to_month_end, monthly_inflation, monthly_rate, price_to_returns, splice
from bt.engine import ContributionSchedule, MarketData, daily_path, month_end_label, prepare_market, run_single
from bt.metrics import summarize
from bt.rolling import run_rolling
from bt.rules import BuyOnly, Calendar, Hybrid, NoRebalance

SCHED = ContributionSchedule(1_000, 100, 10)
PORTFOLIOS = {"two": {"AAA": 60, "BBB": 40}, "lev": {"AAA": 50, "BBB": 30, "DDD": 20}}
RULES = [NoRebalance(), Calendar("yearly"), BuyOnly(), Hybrid(1.5)]


# ---------------------------------------------------------------------------
# CPI data
# ---------------------------------------------------------------------------
def test_fred_month_start_labels_map_to_month_ends():
    cpi = pd.Series([100.0, 101.0, 102.0], index=pd.to_datetime(["2020-01-01", "2020-02-01", "2020-03-01"]))
    out = cpi_to_month_end(cpi)
    assert list(out.index) == list(pd.to_datetime(["2020-01-31", "2020-02-29", "2020-03-31"]))
    assert out.to_numpy() == pytest.approx([100.0, 101.0, 102.0])


def test_monthly_inflation_values_and_fallback_fill(synthetic_cpi):
    index = pd.date_range("2008-12-31", "2009-11-30", freq="ME")
    pi, filled, interpolated = monthly_inflation(synthetic_cpi, index, 0.025)
    assert len(interpolated) == 0
    # published months: CPI[M] / CPI[M-1] - 1, on the month-end label
    assert pi["2009-03-31"] == pytest.approx(synthetic_cpi["2009-03-01"] / synthetic_cpi["2009-02-01"] - 1)
    assert pi["2009-06-30"] == pytest.approx(synthetic_cpi["2009-06-01"] / synthetic_cpi["2009-05-01"] - 1)
    # Jul-Nov 2009 aren't published: filled at the fallback and flagged
    assert list(filled) == list(pd.date_range("2009-07-31", "2009-11-30", freq="ME"))
    np.testing.assert_allclose(pi[filled].to_numpy(), monthly_rate(0.025))
    assert (1 + monthly_rate(0.025)) ** 12 == pytest.approx(1.025)
    assert not pi.isna().any()


def test_interior_cpi_gap_is_interpolated_not_filled():
    """A month missing inside the series (Oct 2025 was never published) keeps the known change across the gap."""
    idx = pd.to_datetime(["2025-08-01", "2025-09-01", "2025-11-01", "2025-12-01"])  # FRED drops the NaN month
    cpi = pd.Series([100.0, 101.0, 103.0, 103.5], index=idx)
    index = pd.date_range("2025-09-30", "2026-01-31", freq="ME")
    pi, filled, interpolated = monthly_inflation(cpi, index, 0.025)
    assert list(interpolated) == list(pd.to_datetime(["2025-10-31", "2025-11-30"]))
    assert list(filled) == [pd.Timestamp("2026-01-31")]  # trailing: not published yet
    assert pi["2025-10-31"] == pytest.approx(pi["2025-11-30"])  # spread evenly (geometric)
    assert (1 + pi["2025-10-31"]) * (1 + pi["2025-11-30"]) == pytest.approx(103.0 / 101.0)
    assert pi["2025-12-31"] == pytest.approx(103.5 / 103.0 - 1)


def test_market_carries_inflation_and_filled_months(market_cpi):
    assert market_cpi.inflation.index.equals(market_cpi.monthly.index)
    assert list(market_cpi.inflation_filled) == list(pd.date_range("2009-07-31", "2009-11-30", freq="ME"))


def test_market_without_cpi_has_no_real_mode(market):
    assert market.inflation is None
    with pytest.raises(ValueError, match="CPI"):
        market.real()


# ---------------------------------------------------------------------------
# Deflation
# ---------------------------------------------------------------------------
def test_real_monthly_returns_are_deflated(market_cpi):
    real = market_cpi.real()
    pi = market_cpi.inflation
    expected = (1 + market_cpi.monthly).div(1 + pi, axis=0) - 1
    np.testing.assert_allclose(real.monthly.to_numpy(), expected.to_numpy(), rtol=1e-12, atol=1e-15)
    assert real.is_real and not market_cpi.is_real
    assert market_cpi.real() is real  # built once
    assert real.real() is real


def test_deflated_daily_returns_compound_to_deflated_monthly(market_cpi):
    real = market_cpi.real()
    for fund in ["AAA", "BBB", "DDD"]:
        m = real.monthly[fund].dropna()
        d = real.daily[fund]
        from_daily = (1 + d).groupby(month_end_label(d.index)).prod() - 1
        np.testing.assert_allclose(m.to_numpy(), from_daily.reindex(m.index).to_numpy(), rtol=1e-10, atol=1e-13)


def test_valid_starts_do_not_change(market_cpi):
    real = market_cpi.real()
    for funds in [["AAA"], ["AAA", "DDD"]]:
        assert real.valid_starts(funds, 24).equals(market_cpi.valid_starts(funds, 24))
    assert real.daily.isna().equals(market_cpi.daily.isna())


def test_cumulative_inflation(market_cpi):
    starts = pd.to_datetime(["2001-01-31", "2005-06-30"])
    got = market_cpi.cumulative_inflation(starts, 36)
    pi = market_cpi.inflation
    for s, g in zip(starts, got):
        window = pi[(pi.index > s) & (pi.index <= s + pd.offsets.MonthEnd(36))]
        assert len(window) == 36
        assert g == pytest.approx(np.prod(1 + window) - 1)


# ---------------------------------------------------------------------------
# Zero inflation: real results equal nominal results exactly
# ---------------------------------------------------------------------------
@pytest.fixture
def zero_cpi_market(synthetic_universe):
    idx = pd.date_range("1999-12-01", "2010-06-01", freq="MS")
    return prepare_market(synthetic_universe, {"DDD": 3}, pd.Series(100.0, index=idx))


def test_zero_inflation_single_run_is_identical(zero_cpi_market):
    weights = {"AAA": 50, "BBB": 30, "DDD": 20}
    for rule in RULES:
        nom = run_single(zero_cpi_market, weights, "2004-03-31", 4, SCHED, rule)
        real = run_single(zero_cpi_market, weights, "2004-03-31", 4, SCHED, rule, real=True)
        assert real.real and not nom.real
        for attr in ["value", "holdings", "nav", "units", "effective_leverage", "contributed"]:
            np.testing.assert_array_equal(getattr(real, attr), getattr(nom, attr), err_msg=attr)
        pd.testing.assert_frame_equal(daily_path(zero_cpi_market, real), daily_path(zero_cpi_market, nom))
        pd.testing.assert_frame_equal(summarize(real, SCHED), summarize(nom, SCHED))


def test_zero_inflation_rolling_is_identical(zero_cpi_market):
    nom = run_rolling(zero_cpi_market, PORTFOLIOS, RULES, 3, SCHED)
    real = run_rolling(zero_cpi_market, PORTFOLIOS, RULES, 3, SCHED, real=True)
    assert (real["inflation"] == 0).all()
    pd.testing.assert_frame_equal(real.drop(columns="inflation"), nom)
    assert "inflation" not in nom


# ---------------------------------------------------------------------------
# Properties of real results
# ---------------------------------------------------------------------------
def test_asset_returning_inflation_has_flat_real_nav(synthetic_prices):
    """CPI built from the asset's own month-end prices: its real return is 0 every month."""
    p = synthetic_prices["BBB"]
    universe = {"BBB": splice("BBB", [("BBB", price_to_returns(p))], anchor_price=p)}
    level = universe["BBB"].price.groupby(month_end_label(universe["BBB"].price.index)).last()
    cpi = pd.Series(level.to_numpy(), index=level.index - pd.offsets.MonthBegin(1))  # FRED-style labels
    mkt = prepare_market(universe, cpi=cpi)
    res = run_single(mkt, {"BBB": 100}, "2001-01-31", 5, SCHED, NoRebalance(), real=True)
    np.testing.assert_allclose(res.nav[0], 1.0, rtol=1e-12)
    np.testing.assert_allclose(res.value[0, -1], res.contributed[-1], rtol=1e-10)  # money just keeps pace
    nominal = run_single(mkt, {"BBB": 100}, "2001-01-31", 5, SCHED, NoRebalance())
    assert abs(nominal.nav[0, -1] - 1) > 0.01  # whereas nominally it moved


def _constant_market(r: float, pi: float, years: int = 12) -> MarketData:
    idx = pd.date_range("2000-01-31", periods=years * 12 + 1, freq="ME")
    monthly = pd.DataFrame({"X": r}, index=idx)
    monthly.iloc[0] = np.nan
    days = pd.bdate_range(idx[0] - pd.offsets.MonthBegin(1), idx[-1])
    n_days = pd.Series(1, index=days).groupby(month_end_label(days)).transform("size").to_numpy()
    daily = pd.DataFrame({"X": (1 + r) ** (1 / n_days) - 1}, index=days)
    return MarketData(monthly=monthly, daily=daily, leverage=pd.Series({"X": 1.0}),
                      inflation=pd.Series(pi, index=idx))


def test_constant_series_real_irr_is_nominal_irr_deflated():
    r, pi = 0.008, 0.002
    mkt = _constant_market(r, pi)
    nom = summarize(run_single(mkt, {"X": 100}, "2000-01-31", 10, SCHED, NoRebalance()), SCHED).iloc[0]
    real = summarize(run_single(mkt, {"X": 100}, "2000-01-31", 10, SCHED, NoRebalance(), real=True), SCHED).iloc[0]
    annual_pi = (1 + pi) ** 12 - 1
    assert nom.irr == pytest.approx((1 + r) ** 12 - 1, rel=1e-9)
    assert real.irr == pytest.approx((1 + nom.irr) / (1 + annual_pi) - 1, rel=1e-9)
    assert real.twr_cagr == pytest.approx((1 + nom.twr_cagr) / (1 + annual_pi) - 1, rel=1e-9)


def test_real_daily_path_agrees_with_monthly_engine(market_cpi):
    res = run_single(market_cpi, {"AAA": 50, "BBB": 30, "DDD": 20}, "2004-03-31", 4, SCHED, Calendar("quarterly"),
                     real=True)
    path = daily_path(market_cpi, res)  # nominal market in, real path out (follows the result)
    last_day_nav = path["nav"].iloc[1:].groupby(month_end_label(path.index[1:])).last()
    np.testing.assert_allclose(last_day_nav.to_numpy(), res.nav[0, 1:], rtol=1e-10)


def test_real_value_is_nominal_value_deflated_for_buy_and_hold(market_cpi):
    """No contributions, one fund: real final value = nominal final value / cumulative CPI."""
    sched = ContributionSchedule(10_000, 0, 0)
    nom = run_single(market_cpi, {"BBB": 100}, "2001-06-30", 5, sched, NoRebalance())
    real = run_single(market_cpi, {"BBB": 100}, "2001-06-30", 5, sched, NoRebalance(), real=True)
    cum = market_cpi.cumulative_inflation(["2001-06-30"], 60)[0]
    assert real.value[0, -1] == pytest.approx(nom.value[0, -1] / (1 + cum), rel=1e-10)


def test_rolling_real_adds_inflation_and_lowers_outcomes(market_cpi):
    nom = run_rolling(market_cpi, PORTFOLIOS, RULES, 3, SCHED)
    real = run_rolling(market_cpi, PORTFOLIOS, RULES, 3, SCHED, real=True)
    assert len(real) == len(nom)
    np.testing.assert_allclose(real["inflation"], market_cpi.cumulative_inflation(real["start"], 36))
    assert (real["inflation"] > 0).mean() > 0.9  # synthetic CPI mostly rises
    assert real["final_value"].median() < nom["final_value"].median()
    assert (real["contributed"] == nom["contributed"]).all()  # amounts are start-date dollars


# ---------------------------------------------------------------------------
# Labels, takeaways and charts
# ---------------------------------------------------------------------------
def test_metric_labels_say_which_dollars():
    from bt import glossary

    assert glossary.metric("final_value").label == "Final value (nominal $)"
    assert glossary.metric("final_value", real=True).label == "Final value (start-date $)"
    assert "start month's prices" in glossary.metric("final_value", real=True).help
    assert glossary.metric("irr", real=True).label == "Real IRR"
    assert glossary.metric("irr").label == "IRR"
    assert glossary.metric("max_drawdown", real=True) == glossary.METRICS["max_drawdown"]
    for key in glossary.METRICS:
        for real in (False, True):
            t = glossary.metric(key, real)
            assert t.label and t.help.endswith("."), (key, real)
    for key in ["nominal", "real", "cpi", "start_date_dollars"]:
        assert key in glossary.TERMS


def test_single_run_takeaway_quotes_inflation_in_real_mode():
    from bt import narrative

    start, end = pd.Timestamp("1996-12-31"), pd.Timestamp("2016-12-31")
    sums = {"none": dict(final_value=500_000.0, contributed=300_000.0, multiple=5 / 3, irr=0.05,
                         max_drawdown=-0.5, peak_leverage=1.0, trough=pd.Timestamp("2009-03-09"))}
    nominal = narrative.single_run("100_voo", start, end, sums)
    real = narrative.single_run("100_voo", start, end, sums, inflation=0.552)
    assert "dollars" not in nominal
    assert real.startswith(nominal)
    assert "Dec 1996 dollars" in real and "rose 55%" in real
    assert "fell 2%" in narrative.single_run("100_voo", start, end, sums, inflation=-0.02)


def test_rolling_takeaway_quotes_inflation_range_in_real_mode():
    from bt import narrative

    starts = pd.date_range("1990-01-31", periods=3, freq="ME")
    rows = []
    for rule in ["none", "buy_only"]:
        for s, m, infl in zip(starts, [2.0, 3.0, 4.0], [0.60, 0.80, 1.00]):
            rows.append(dict(variant="v", rule=rule, start=s, multiple=m, inflation=infl))
    df = pd.DataFrame(rows)
    text = narrative.rolling(df, 20)
    assert "start-month dollars" in text and "between 60% and 100% (median 80%)" in text
    assert "dollars" not in narrative.rolling(df.drop(columns="inflation"), 20)


def test_yearly_inflation_and_chart(market_cpi):
    from bt import charts

    yr = charts.yearly_inflation(market_cpi.inflation, market_cpi.inflation_filled)
    pi = market_cpi.inflation
    assert yr.loc[2005, "inflation"] == pytest.approx(np.prod(1 + pi[pi.index.year == 2005]) - 1)
    assert yr.loc[2005, "months"] == 12 and yr.loc[2005, "estimated"] == 0
    assert yr.loc[2009, "months"] == 11 and yr.loc[2009, "estimated"] == 5  # Jul-Nov 2009 estimated
    fig = charts.inflation_chart(market_cpi.inflation, market_cpi.inflation_filled)
    colors = fig.data[0].marker.color
    assert colors[list(yr.index).index(2009)] == charts.NEUTRAL
    assert colors[list(yr.index).index(2005)] == charts.SERIES[1]
    assert "5 months estimated" in fig.data[0].customdata[list(yr.index).index(2009)]


def test_dollar_aware_chart_and_table_labels(market_cpi):
    from bt import charts

    res = run_single(market_cpi, {"AAA": 60, "BBB": 40}, "2004-03-31", 3, SCHED, NoRebalance(), real=True)
    frames = {"none": res.frame()}
    assert charts.value_chart(frames, real=True).layout.yaxis.title.text == "Value (start-date $)"
    assert charts.value_chart(frames).layout.yaxis.title.text == "Value (nominal $)"
    row = dict(name="None", hint="h", color="#000", **summarize(res, SCHED).iloc[0].to_dict())
    assert "Final value (start-date $)" in charts.results_table_html([row], ["final_value", "irr"], real=True)
    assert "Real IRR" in charts.results_table_html([row], ["final_value", "irr"], real=True)
    assert "Final value (nominal $)" in charts.results_table_html([row], ["final_value", "irr"])
