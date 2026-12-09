"""Offline tests for Phase 9: more funds, the generalized leveraged/inverse simulation, blends,
the older T-bill series, and net vs. gross exposure."""
import copy

import numpy as np
import pandas as pd
import pytest

from bt import charts, glossary, narrative
from bt import data as bd
from bt.data import TRADING_DAYS, blend_returns, price_to_returns, splice, splice_rates
from bt.engine import ContributionSchedule, prepare_market, simulate
from bt.letf import floor_wipeout, leverage_cost_factor, letf_funds, simulate_letf, tracking_table
from bt.rules import Band, BuyOnly, Calendar, Hybrid, NoRebalance

SCHED = ContributionSchedule(initial=1_000, monthly=100, yearly_step=10)


def old_formula(r, L, er, b, spread):
    """The Phase 1 formula, valid for L >= 1."""
    return L * r - er / TRADING_DAYS - (L - 1) * (b + spread) / TRADING_DAYS


# ---------------------------------------------------------------------------
# Generalized LETF formula (D17)
# ---------------------------------------------------------------------------
def test_inverse_one_with_zero_costs_is_exactly_the_negative_index(synthetic_prices):
    r = price_to_returns(synthetic_prices["CCC"])
    sim = simulate_letf(r, leverage=-1)
    np.testing.assert_array_equal(sim.to_numpy(), -r.to_numpy())


@pytest.mark.parametrize("L", [2.0, 3.0])
def test_generalized_formula_equals_old_formula_for_long_leverage(synthetic_prices, L):
    r = price_to_returns(synthetic_prices["BBB"])
    rate = pd.Series(np.linspace(0.0, 0.06, len(r)), index=r.index)
    sim = simulate_letf(r, leverage=L, expense_ratio=0.0084, borrow_rate=rate, borrow_spread=0.0032)
    np.testing.assert_allclose(sim.to_numpy(), old_formula(r, L, 0.0084, rate, 0.0032).to_numpy(), rtol=0, atol=1e-15)


@pytest.mark.parametrize("L", [-1.0, -3.0])
def test_inverse_fund_earns_t_bill_on_collateral_minus_spread(L):
    idx = pd.bdate_range("2020-01-01", periods=4)
    sim = simulate_letf(pd.Series(0.0, index=idx), leverage=L, expense_ratio=0.009, borrow_rate=0.04,
                        borrow_spread=0.002)
    expected = -0.009 / 252 + (1 - L) * 0.04 / 252 - abs(1 - L) * 0.002 / 252
    assert sim.to_numpy() == pytest.approx([expected] * 4)
    assert expected > 0  # with no index move, the T-bill income beats the fees here


def test_leverage_cost_factor():
    assert [leverage_cost_factor(L) for L in (3, 2, 1, -1, -3)] == [2, 1, 0, 2, 4]


def test_minus_100_floor_and_wiped_out_fund_stays_at_zero():
    idx = pd.bdate_range("2020-01-01", periods=6)
    r = pd.Series([0.01, 0.40, 0.02, -0.05, 0.10, 0.0], index=idx)
    sim = simulate_letf(r, leverage=-3)  # +40% index day: -120% before the floor
    assert sim.iloc[1] == -1.0
    assert (sim.iloc[2:] == 0.0).all()
    level = (1 + sim).cumprod()
    assert (level.iloc[1:] == 0.0).all()
    assert sim.min() >= -1.0


def test_floor_leaves_ordinary_returns_alone(synthetic_prices):
    r = price_to_returns(synthetic_prices["DDD"])
    pd.testing.assert_series_equal(floor_wipeout(r), r)


def test_simulate_fund_with_a_fund_chain_underlying(monkeypatch, settings):
    """`underlying_fund` levers the fund's spliced chain; `underlying` a source."""
    idx = pd.bdate_range("2020-01-01", periods=30)
    rng = np.random.default_rng(3)
    chain = splice("VOO", [("VOO", pd.Series(rng.normal(0, 0.01, 30), index=idx))])
    monkeypatch.setattr("bt.letf.build_fund", lambda fund, s, refresh=False: chain)
    monkeypatch.setattr("bt.letf.load_borrow_rate", lambda s, refresh=False: pd.Series(0.03, index=idx))
    from bt.letf import simulate_fund

    sim = simulate_fund("SH", settings)
    spec = settings["letf"]["SH"]
    expected = (-chain.returns - spec["expense_ratio"] / 252 + 2 * 0.03 / 252 - 2 * spec["borrow_spread"] / 252)
    np.testing.assert_allclose(sim.to_numpy(), expected.to_numpy(), atol=1e-15)
    with pytest.raises(ValueError):
        simulate_fund("SH", settings, include_dividends=False)  # a fund chain is always total return


def test_letf_funds_lists_every_simulated_fund(settings):
    funds = letf_funds(settings)
    assert "borrow_rate" not in funds
    assert {"TQQQ", "SSO", "UPRO", "QLD", "TMF", "SH", "SPXU", "PSQ", "SQQQ"} <= set(funds)


def test_tracking_table_has_one_row_per_report(synthetic_prices, settings):
    from bt.letf import tracking_report

    act = price_to_returns(synthetic_prices["DDD"])
    reports = {"TQQQ": tracking_report(act, act), "SH": tracking_report(act - 0.0001, act)}
    tab = tracking_table(reports, settings)
    assert list(tab.index) == ["TQQQ", "SH"]
    assert tab.loc["SH", "leverage"] == -1 and tab.loc["SH", "underlying"] == "VOO"
    assert tab.loc["TQQQ", "tracking_difference"] == pytest.approx(0.0, abs=1e-12)
    assert tab.loc["SH", "tracking_difference"] < 0


# ---------------------------------------------------------------------------
# Blend source (VT before launch)
# ---------------------------------------------------------------------------
def test_blend_equals_weighted_sum_of_parts_each_day():
    idx = pd.bdate_range("2001-01-01", periods=50)
    rng = np.random.default_rng(1)
    a = pd.Series(rng.normal(0, 0.01, 50), index=idx)
    b = pd.Series(rng.normal(0, 0.02, 50), index=idx)
    out = blend_returns({"A": a, "B": b}, {"A": 0.6, "B": 0.4})
    np.testing.assert_allclose(out.to_numpy(), (0.6 * a + 0.4 * b).to_numpy(), rtol=0, atol=1e-15)


def test_blend_covers_common_span_and_treats_missing_days_as_flat():
    idx = pd.bdate_range("2001-01-01", periods=20)
    a = pd.Series(0.01, index=idx)
    b = pd.Series(0.02, index=idx[5:15]).drop(idx[8])  # starts later, ends earlier, one gap
    out = blend_returns({"A": a, "B": b}, {"A": 0.5, "B": 0.5})
    assert out.index[0] == idx[5] and out.index[-1] == idx[14]
    assert out.loc[idx[8]] == pytest.approx(0.005)  # B missing that day: counted as unchanged
    assert out.loc[idx[9]] == pytest.approx(0.015)


def test_blend_weights_must_sum_to_one():
    idx = pd.bdate_range("2001-01-01", periods=5)
    with pytest.raises(ValueError):
        blend_returns({"A": pd.Series(0.0, idx), "B": pd.Series(0.0, idx)}, {"A": 0.6, "B": 0.5})


def test_blend_source_builds_from_fund_chains(monkeypatch, settings):
    idx = pd.bdate_range("2001-01-01", periods=10)
    fake = {"VTI": pd.Series(0.01, index=idx), "VXUS": pd.Series(-0.02, index=idx)}
    monkeypatch.setattr(bd, "build_fund", lambda f, s=None, refresh=False: splice(f, [(f, fake[f])]))
    r = bd.source_returns("VT_BLEND", settings)
    assert r.name == "VT_BLEND"
    np.testing.assert_allclose(r.to_numpy(), 0.6 * 0.01 + 0.4 * -0.02)


def test_fama_french_columns_are_added(monkeypatch, settings):
    idx = pd.bdate_range("1990-07-02", periods=4)
    cols = {"Mkt-RF": pd.Series([0.01, -0.02, 0.0, 0.005], index=idx),
            "RF": pd.Series(0.0001, index=idx)}
    monkeypatch.setattr(bd, "load_fama_french", lambda dataset, column, refresh=False: cols[column])
    r = bd.source_returns("FF_DEVXUS_MARKET", settings)
    np.testing.assert_allclose(r.to_numpy(), (cols["Mkt-RF"] + cols["RF"]).to_numpy())


# ---------------------------------------------------------------------------
# Borrow rate: monthly TB3MS under daily DTB3
# ---------------------------------------------------------------------------
def test_tb3ms_splice_fills_only_dates_before_dtb3():
    daily = pd.Series([0.02, 0.021, 0.022], index=pd.to_datetime(["1954-01-04", "1954-01-05", "1954-01-06"]))
    monthly = pd.Series([0.005, 0.01, 0.015, 0.016],
                        index=pd.to_datetime(["1953-11-01", "1953-12-01", "1954-01-01", "1954-02-01"]))
    out = splice_rates(daily, monthly)
    assert list(out.index) == list(pd.to_datetime(["1953-11-01", "1953-12-01", "1954-01-01"])) + list(daily.index)
    pd.testing.assert_series_equal(out[out.index >= daily.index[0]], daily, check_names=False)


def test_tb3ms_splice_aligns_to_daily_with_forward_fill():
    from bt.letf import align_rate

    daily = pd.Series([0.02], index=pd.to_datetime(["1954-01-04"]))
    monthly = pd.Series([0.01, 0.012], index=pd.to_datetime(["1953-11-01", "1953-12-01"]))
    days = pd.to_datetime(["1933-06-01", "1953-11-16", "1953-12-31", "1954-01-04", "1954-01-05"])
    out = align_rate(splice_rates(daily, monthly), pd.DatetimeIndex(days), fallback=0.03)
    assert out.to_numpy() == pytest.approx([0.03, 0.01, 0.012, 0.02, 0.02])


def test_splice_rates_without_monthly_series():
    daily = pd.Series([0.02], index=pd.to_datetime(["1954-01-04"]))
    pd.testing.assert_series_equal(splice_rates(daily, None), daily)


# ---------------------------------------------------------------------------
# Engine: inverse funds, net vs. gross exposure, wiped-out funds
# ---------------------------------------------------------------------------
def random_returns(n_runs=6, n_months=120, k=4, seed=0):
    rng = np.random.default_rng(seed)
    R = rng.normal(0.006, 0.05, size=(n_runs, n_months, k))
    R[:, :, 2] = (-R[:, :, 0]).clip(-0.9, None)  # an inverse fund
    R[:, :, 3] = (3 * R[:, :, 0]).clip(-0.9, None)  # a 3x fund
    return R


def test_net_and_gross_leverage_with_an_inverse_fund():
    lev = np.array([1.0, 1.0, -1.0, 3.0])
    targets = np.array([0.5, 0.2, 0.2, 0.1])
    res = simulate(random_returns(), targets, SCHED, Calendar("monthly"), lev)
    assert res.effective_leverage[0, 0] == pytest.approx(0.5 + 0.2 - 0.2 + 0.3)  # 0.8 net
    assert res.gross_leverage[0, 0] == pytest.approx(0.5 + 0.2 + 0.2 + 0.3)  # 1.2 gross
    np.testing.assert_allclose(res.effective_leverage, res.weights @ lev)
    np.testing.assert_allclose(res.gross_leverage, res.weights @ np.abs(lev))
    assert (res.gross_leverage >= np.abs(res.effective_leverage) - 1e-12).all()
    frame = res.frame()
    assert {"effective_leverage", "gross_leverage"} <= set(frame.columns)


def test_net_leverage_can_go_negative():
    lev = np.array([1.0, -3.0])
    res = simulate(np.zeros((12, 2)), np.array([0.5, 0.5]), SCHED, Calendar("yearly"), lev)
    assert res.effective_leverage[0, 0] == pytest.approx(-1.0)
    assert res.gross_leverage[0, 0] == pytest.approx(2.0)


def test_gross_equals_net_without_inverse_funds():
    lev = np.array([1.0, 1.0, 1.0, 3.0])
    res = simulate(random_returns(), np.array([0.4, 0.3, 0.2, 0.1]), SCHED, BuyOnly(), lev)
    np.testing.assert_array_equal(res.gross, res.effective_leverage)


def test_summary_reports_peak_gross():
    from bt.metrics import summarize

    lev = np.array([1.0, 1.0, -1.0, 3.0])
    res = simulate(random_returns(), np.array([0.5, 0.2, 0.2, 0.1]), SCHED, BuyOnly(), lev)
    df = summarize(res, SCHED)
    np.testing.assert_allclose(df["peak_gross_leverage"], res.gross_leverage.max(axis=1))
    assert (df["peak_gross_leverage"] >= df["peak_leverage"]).all()


RULES = [NoRebalance(), Calendar("quarterly"), Band(0.05), Band(None, 0.25), BuyOnly(), Hybrid(1.5), Hybrid(1.2)]


@pytest.mark.parametrize("rule", RULES, ids=repr)
@pytest.mark.parametrize("seed", range(4))
def test_rules_keep_invariants_with_inverse_funds(rule, seed):
    """Rule property tests with negative leverage factors in the mix: holdings stay non-negative
    (inverse funds are held long), weights sum to 1, buy_only never sells, trades add up."""
    lev = np.array([1.0, 1.0, -1.0, 3.0])
    targets = np.array([0.45, 0.25, 0.15, 0.15])
    res = simulate(random_returns(seed=seed), targets, SCHED, rule, lev, keep_trades=True)  # check=True asserts
    assert (res.holdings >= 0).all()
    np.testing.assert_allclose(res.weights.sum(axis=2), 1.0, atol=1e-12)
    np.testing.assert_allclose(res.effective_leverage, res.weights @ lev, atol=1e-12)
    np.testing.assert_allclose(res.gross_leverage, res.weights @ np.abs(lev), atol=1e-12)
    if isinstance(rule, (BuyOnly, NoRebalance)):
        assert (res.trades >= -1e-12).all()


def test_wiped_out_fund_stays_at_zero_in_market_data():
    """A simulated fund that hits -100% reads as -100% then 0% a month, never as missing data."""
    idx = pd.bdate_range("2000-01-03", "2000-12-29")
    a = pd.Series(0.0005, index=idx, name="A")
    r = pd.Series(0.001, index=idx)
    r.loc["2000-03-15"] = 0.40
    inv = simulate_letf(r, leverage=-3).rename("INV")
    universe = {"A": splice("A", [("A", a)]), "INV": splice("INV", [("INV", inv)])}
    mkt = prepare_market(universe, {"INV": -3})
    m = mkt.monthly["INV"]
    assert m.loc["2000-03-31"] == pytest.approx(-1.0)
    assert (m.loc["2000-04-30":] == 0.0).all()
    assert len(mkt.valid_starts(["A", "INV"], 6)) == len(mkt.valid_starts(["A"], 6))


def test_engine_handles_a_wiped_out_fund():
    R = np.zeros((24, 2))
    R[5, 1] = -1.0  # fund 1 wiped out in month 6
    res = simulate(R, np.array([0.5, 0.5]), SCHED, Calendar("monthly"), np.array([1.0, -3.0]))
    assert (res.holdings >= 0).all()
    np.testing.assert_allclose(res.weights.sum(axis=2), 1.0)


# ---------------------------------------------------------------------------
# Config-driven UI pieces
# ---------------------------------------------------------------------------
def test_every_fund_has_its_own_color(settings):
    funds = list(settings["funds"])
    assert len(charts.SERIES) >= len(funds)
    colors = [charts.slot_color(f, funds) for f in funds]
    assert len(set(colors)) == len(funds)
    assert len(set(c.upper() for c in charts.SERIES)) == len(charts.SERIES)


def test_new_terms_have_help():
    for key in ["gross_exposure", "inverse_fund", "daily_reset"]:
        assert len(glossary.TERMS[key].help) > 40, key
    assert glossary.METRICS["peak_gross_leverage"].label == "Peak gross exposure"


def test_leverage_takeaway_mentions_gross_for_inverse_portfolios():
    idx = pd.date_range("2000-01-31", periods=3, freq="ME")
    frames = {"buy_only": pd.DataFrame({"effective_leverage": [0.6, 0.55, 0.5], "gross_leverage": [1.0, 1.1, 1.2],
                                        "w_SH": [0.2, 0.25, 0.3]}, idx)}
    text = narrative.leverage("hedged", 0.6, frames, "SH", 0.2, gross_target=1.0)
    assert "gross exposure (target 1.00×)" in text and "1.20×" in text
    assert "gross" not in narrative.leverage("hedged", 0.6, frames, "SH", 0.2)


def test_cached_first_date_reads_cache_only(tmp_path, monkeypatch, settings):
    s = copy.deepcopy(settings)
    s["cache"]["dir"] = str(tmp_path)  # absolute: cache_dir() uses it as is
    monkeypatch.setattr(bd, "_fetch_yahoo", lambda t: (_ for _ in ()).throw(AssertionError("no downloads")))
    assert bd.cached_first_date("TLT", s) is None  # not cached yet: no fetch
    idx = pd.bdate_range("2002-07-30", periods=3)
    bd._write_series(pd.Series([1.0, 1.1, 1.2], index=idx), tmp_path / "yahoo_TLT.parquet")
    assert bd.cached_first_date("TLT", s) == idx[0]
