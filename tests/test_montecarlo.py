"""Offline tests for Monte Carlo: the block bootstrap, the runner and its summaries."""
import numpy as np
import pandas as pd
import pytest

from bt.engine import ContributionSchedule, MarketData, daily_path, normalize_targets, run_single
from bt.metrics import max_drawdown, summarize
from bt.montecarlo import (
    Sampling,
    bootstrap_months,
    fan_percentiles,
    gather,
    history_pool,
    montecarlo_paths,
    outcome_table,
    pool_table,
    run_montecarlo,
    sampling,
    sampling_margin,
)
from bt.rolling import RollingTimings, intramonth_growth, percentile_table, run_batch, run_rolling
from bt.rules import Band, BuyOnly, Calendar, Hybrid, NoRebalance
from bt.tax import TaxPlan

SCHED = ContributionSchedule(1_000, 100, 10)
PORTS = {"two": {"AAA": 60, "BBB": 40}, "lev": {"AAA": 50, "BBB": 30, "DDD": 20}}
RULES = [NoRebalance(), Calendar("yearly"), Band(0.05), BuyOnly(), Hybrid(1.5)]
SMALL = Sampling(n_paths=60, seed=7)
COSTS = {"AAA": 0.0005, "BBB": 0.001, "DDD": 0.003}
TAX = TaxPlan(0.15, 0.15, (("AAA", 0.03), ("BBB", 0.02), ("DDD", 0.0)), ordinary_rate=0.22,
              ordinary=(("AAA", 1.0),))


# ---------------------------------------------------------------------------
# Sampler
# ---------------------------------------------------------------------------
def blocks(path, pool_size):
    """Split one path of pool indices into its runs of consecutive months (wrapping)."""
    cuts = np.flatnonzero(np.diff(path) % pool_size != 1) + 1
    return np.split(path, cuts)


def test_same_seed_same_paths_and_a_different_seed_differs():
    a = bootstrap_months(np.arange(200), 50, 120, seed=1)
    np.testing.assert_array_equal(a, bootstrap_months(np.arange(200), 50, 120, seed=1))
    assert (a != bootstrap_months(np.arange(200), 50, 120, seed=2)).mean() > 0.9


def test_blocks_are_consecutive_months_that_wrap():
    n, mean = 97, 12
    M = bootstrap_months(np.arange(n), 500, 360, mean, seed=3)
    assert M.shape == (500, 360) and M.min() == 0 and M.max() == n - 1
    step = np.diff(M, axis=1) % n
    # a month is followed by the next one unless a new block starts, which happens 1 time in `mean`
    # (less the 1-in-n chance that a new block happens to start at the next month anyway)
    assert (step != 1).mean() == pytest.approx((1 - 1 / n) / mean, rel=0.03)
    wraps = (M[:, :-1] == n - 1) & (M[:, 1:] == 0)
    assert wraps.sum() > 0  # a block that reaches the end goes on from the start
    lengths = np.concatenate([[len(b) for b in blocks(p, n)][1:-1] for p in M])  # whole blocks only
    assert lengths.min() == 1 and lengths.max() > 3 * mean  # random lengths, not fixed ones


def test_mean_block_length():
    M = bootstrap_months(np.arange(1000), 400, 600, 12, seed=4)
    n_blocks = 1 + (np.diff(M, axis=1) % 1000 != 1).sum(axis=1)
    assert 600 / n_blocks.mean() == pytest.approx(12, rel=0.05)


def test_pool_values_are_returned_not_their_indices():
    pool = np.arange(40, 90)
    M = bootstrap_months(pool, 20, 60, seed=5)
    assert set(np.unique(M)) <= set(pool)


def test_every_month_is_equally_likely():
    n = 50
    M = bootstrap_months(np.arange(n), 4000, 120, 12, seed=6)
    share = np.bincount(M.ravel(), minlength=n) / M.size
    np.testing.assert_allclose(share, 1 / n, rtol=0.1)  # wrapping keeps the ends from being underweighted


def _lag1(x):
    """Lag-1 autocorrelation within paths (n_paths, n_months)."""
    return np.corrcoef(x[:, :-1].ravel(), x[:, 1:].ravel())[0, 1]


def test_block_length_one_gives_independent_months_and_longer_blocks_keep_the_trend():
    trend = np.sin(np.arange(240) * 2 * np.pi / 60)  # strongly autocorrelated
    one = trend[bootstrap_months(np.arange(240), 500, 240, 1, seed=8)]
    twelve = trend[bootstrap_months(np.arange(240), 500, 240, 12, seed=8)]
    assert abs(_lag1(one)) < 0.015
    assert _lag1(twelve) > 0.85


def test_joint_sampling_keeps_cross_fund_correlation_and_the_average_return(market):
    funds = ["AAA", "BBB", "DDD"]
    market.monthly["BBB"] = 0.5 * market.monthly["AAA"] + 0.3 * market.monthly["BBB"]  # correlated with AAA...
    market.monthly["DDD"] = market.monthly["DDD"] - 6 * market.monthly["BBB"]  # ...and these two negatively
    pool = history_pool(market, funds)
    hist = market.monthly[funds].to_numpy()[pool]
    R = gather(market, funds, bootstrap_months(pool, 3000, 120, 12, seed=9), SCHED).returns
    flat = R.reshape(-1, 3)
    corr = np.corrcoef(hist.T)
    assert corr[0, 1] > 0.3 and corr[1, 2] < -0.1  # something to keep
    np.testing.assert_allclose(np.corrcoef(flat.T), corr, atol=0.02)
    assert (np.abs(flat.mean(axis=0) - hist.mean(axis=0)) < 0.02 * hist.std(axis=0)).all()


def test_sampled_rows_are_whole_historical_months(market):
    funds = ["AAA", "DDD"]
    pool = history_pool(market, funds)
    months = bootstrap_months(pool, 5, 40, seed=10)
    R = gather(market, funds, months, SCHED).returns
    for p in range(5):
        np.testing.assert_array_equal(R[p], market.monthly[funds].iloc[months[p]].to_numpy())


def test_one_more_month_of_history_barely_changes_the_paths():
    """Data grows every month; results shouldn't jump because of it."""
    a, b = (bootstrap_months(np.arange(n), 200, 240, seed=11) for n in (500, 501))
    assert np.abs(a - b).max(initial=0, where=np.abs(a - b) < 250) <= 1  # apart from wraps, at most a month off


def test_bad_arguments():
    with pytest.raises(ValueError, match="empty"):
        bootstrap_months(np.array([]), 5, 12)
    with pytest.raises(ValueError, match="mean_block"):
        bootstrap_months(np.arange(5), 5, 12, 0.5)
    with pytest.raises(ValueError):
        Sampling(n_paths=0)
    with pytest.raises(ValueError):
        Sampling(mean_block=0)


# ---------------------------------------------------------------------------
# Pool
# ---------------------------------------------------------------------------
def test_pool_is_the_months_where_every_fund_has_data(market):
    pool = history_pool(market, ["AAA", "DDD"])
    expected = market.monthly[["AAA", "DDD"]].dropna().index
    np.testing.assert_array_equal(market.monthly.index[pool], expected)
    assert len(pool) < len(history_pool(market, ["AAA"]))  # the 3x fund starts in 2003
    late = market.monthly.index[history_pool(market, ["AAA"], 2005)]
    assert late[0] == pd.Timestamp("2005-01-31")
    assert len(history_pool(market, ["AAA"], 2050)) == 0


def test_pool_year_follows_the_step_month_on_a_contribution_day(market):
    m = market.for_day(28)
    months = m.step_month[history_pool(m, ["AAA"], 2005)]
    assert months[0] == pd.Timestamp("2005-01-31")


def test_pool_table(market):
    tab = pool_table(market, PORTS)
    assert tab.loc["two", "months"] > tab.loc["lev", "months"] == len(history_pool(market, list(PORTS["lev"])))
    assert tab.loc["lev", "first"] == market.monthly["DDD"].first_valid_index()
    none = pool_table(market, PORTS, 2050)
    assert (none["months"] == 0).all() and none["first"].isna().all()


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------
@pytest.fixture
def results(market):
    return run_montecarlo(market, PORTS, RULES, 4, SCHED, SMALL)


def test_one_row_per_variant_rule_and_path(results):
    sizes = results.groupby(["variant", "rule"]).size()
    assert len(sizes) == len(PORTS) * len(RULES) and (sizes == SMALL.n_paths).all()
    assert results[["final_value", "irr", "max_drawdown"]].notna().all().all()
    assert (results["contributed"] == SCHED.total(48)).all()


def test_same_shape_as_rolling(results, market):
    rolling = run_rolling(market, PORTS, RULES, 4, SCHED)
    assert set(results.columns) == set(rolling.columns) - {"start", "end"} | {"path"}


def test_percentiles_are_monotonic(results):
    tab = percentile_table(results)
    for metric in ["final_value", "multiple", "irr", "max_drawdown", "peak_leverage"]:
        assert (np.diff(tab[metric].to_numpy(), axis=1) >= -1e-12).all(), metric


def test_seed_and_year_change_results_and_the_same_settings_repeat_them(market, results):
    pd.testing.assert_frame_equal(results, run_montecarlo(market, PORTS, RULES, 4, SCHED, SMALL))
    for other in (Sampling(60, seed=8), Sampling(60, seed=7, from_year=2005), Sampling(60, 3, 7)):
        assert not np.allclose(run_montecarlo(market, PORTS, RULES, 4, SCHED, other)["final_value"],
                               results["final_value"])


def test_portfolios_with_the_same_pool_share_paths(market):
    """Common random numbers: a portfolio's twin under another name gives identical rows."""
    out = run_montecarlo(market, {"x": PORTS["lev"], "y": PORTS["lev"]}, [BuyOnly()], 3, SCHED, SMALL)
    x, y = (out[out.variant == v].drop(columns="variant").reset_index(drop=True) for v in "xy")
    pd.testing.assert_frame_equal(x, y)


def test_single_fund_is_simulated_once(market):
    tm = RollingTimings()
    out = run_montecarlo(market, {"solo": {"AAA": 100}}, RULES, 3, SCHED, SMALL, timings=tm)
    assert tm.batches == 1 and len(out) == len(RULES) * SMALL.n_paths
    assert list(out["rule"].unique()) == [repr(r) for r in RULES]


def test_a_portfolio_with_no_history_is_left_out(market):
    assert run_montecarlo(market, PORTS, RULES, 3, SCHED, Sampling(5, from_year=2050)).empty


@pytest.mark.parametrize("day", ["month_end", 10])
@pytest.mark.parametrize("real", [False, True])
@pytest.mark.parametrize("sched", [SCHED, ContributionSchedule(5_000, 50, 0, 2, "fixed_rate", 0.3)],
                         ids=["contribute", "withdraw"])
@pytest.mark.parametrize("tax", [None, TAX], ids=["deferred", "taxable"])
def test_sampling_the_rolling_windows_months_reproduces_the_rolling_runner(market_cpi, day, real, sched, tax):
    """With consecutive months in place of sampled ones, everything but the months is the rolling runner:
    costs, taxes, withdrawals, real dollars, contribution day and daily drawdowns included."""
    m = market_cpi.for_day(day).for_mode(real)
    years, n, rule = 3, 36, Hybrid(1.5)
    rolling = run_rolling(m, {"lev": PORTS["lev"]}, [rule], years, sched, costs=COSTS, tax=tax, real=real)
    funds, targets = normalize_targets(PORTS["lev"])
    pos = m.monthly.index.get_indexer(pd.DatetimeIndex(rolling["start"]))
    months = pos[:, None] + np.arange(1, n + 1)
    paths = gather(m, funds, months, sched, tax)
    drag = None if tax is None else tax.for_funds(funds).drag
    df, _ = run_batch(paths.returns, targets, sched, rule, m.leverage[funds].to_numpy(),
                      intramonth_growth(m, funds, drag), months, RollingTimings(), funds=funds,
                      costs=np.array([COSTS[f] for f in funds]), inflation=paths.inflation, real=real, tax=paths.tax)
    for col in df.columns:
        np.testing.assert_allclose(df[col], rolling[col], rtol=1e-12, atol=1e-12, err_msg=col)
    assert (paths.inflation is not None) == (sched.withdraws or (real and tax is not None))


def _market_from_path(market, funds, months) -> MarketData:
    """A made-up market whose calendar is one sampled path: month t holds sampled month t's daily returns."""
    idx = pd.date_range("2001-01-31", periods=len(months) + 1, freq="ME")
    labels = market.span_labels(market.daily.index)
    rows, dates = [np.zeros(len(funds))], [idx[0]]
    for t, pos in enumerate(months):
        days = market.daily.loc[labels == market.monthly.index[pos], funds].fillna(0.0).to_numpy()
        first = idx[t] + pd.Timedelta(days=1)
        dates += [first + pd.Timedelta(days=j) for j in range(len(days))]
        rows += list(days)
    monthly = pd.DataFrame(np.vstack([np.full((1, len(funds)), np.nan), market.monthly[funds].to_numpy()[months]]),
                           index=idx, columns=funds)
    return MarketData(monthly=monthly, daily=pd.DataFrame(rows, index=pd.DatetimeIndex(dates), columns=funds),
                      leverage=market.leverage[funds])


@pytest.mark.parametrize("rule", RULES, ids=repr)
def test_drawdowns_and_outcomes_match_daily_path_for_a_sampled_path(market, rule):
    """Lay a sampled path out as a calendar of its own and run the ordinary single-run engine on it."""
    years, funds = 4, list(PORTS["lev"])
    rows = run_montecarlo(market, {"lev": PORTS["lev"]}, [rule], years, SCHED, SMALL, costs=COSTS)
    all_months = bootstrap_months(history_pool(market, funds), SMALL.n_paths, 48, SMALL.mean_block, SMALL.seed)
    for p in [0, 17, 59]:
        fake = _market_from_path(market, funds, all_months[p])
        single = run_single(fake, PORTS["lev"], fake.monthly.index[0], years, SCHED, rule, costs=COSTS)
        s = summarize(single, SCHED).iloc[0]
        row = rows.iloc[p]
        for col in ["final_value", "irr", "twr_cagr", "peak_leverage", "costs_paid"]:
            assert row[col] == pytest.approx(s[col], rel=1e-10), col
        daily = max_drawdown(daily_path(fake, single)["nav"].to_numpy())
        assert row["max_drawdown"] == pytest.approx(daily, abs=1e-10)


def test_real_mode_samples_inflation_with_the_returns(market_cpi):
    """A real run's returns are the nominal ones deflated by the inflation of the same sampled months."""
    funds = ["AAA", "BBB"]
    months = bootstrap_months(history_pool(market_cpi, funds), 30, 24, seed=12)
    nominal = gather(market_cpi, funds, months, SCHED).returns
    real = gather(market_cpi.real(), funds, months, SCHED).returns
    pi = market_cpi.inflation.reindex(market_cpi.monthly.index).to_numpy()[months]
    np.testing.assert_allclose(real, (1 + nominal) / (1 + pi[..., None]) - 1, atol=1e-14)
    out = run_montecarlo(market_cpi, {"two": PORTS["two"]}, [NoRebalance()], 2, SCHED,
                         Sampling(30, seed=12), real=True)
    np.testing.assert_allclose(out["inflation"], np.prod(1 + pi, axis=1) - 1, rtol=1e-12)


def test_real_lump_sum_is_the_nominal_one_over_the_price_level(market_cpi):
    lump = ContributionSchedule(1_000, 0, 0)
    nominal, real = (run_montecarlo(market_cpi, {"two": PORTS["two"]}, [Calendar("yearly")], 3, lump, SMALL, real=r)
                     for r in (False, True))
    np.testing.assert_allclose(real["final_value"] * (1 + real["inflation"]), nominal["final_value"], rtol=1e-10)


def test_withdrawals_run_out_in_some_paths(market_cpi):
    sched = ContributionSchedule(10_000, 0, 0, 5, "fixed_rate", 0.22)
    out = run_montecarlo(market_cpi, PORTS, [BuyOnly()], 5, sched, SMALL)
    assert 0 < out["success"].mean() < 1
    assert ((out["success"] == 0) == (out["final_value"] == 0)).all()


def test_actual_bond_interest_follows_the_sampled_months(market):
    """Taxed on actual payouts, a sampled month brings that month's yield."""
    idx = market.monthly.index
    market.interest = pd.DataFrame({"AAA": np.linspace(0.02, 0.09, len(idx))}, index=idx)
    tax = TaxPlan(0.15, 0.15, TAX.yields, 0.22, TAX.ordinary, interest_history=True)
    funds = ["AAA", "BBB"]
    months = bootstrap_months(history_pool(market, funds), 10, 24, seed=13)
    drag = gather(market, funds, months, SCHED, tax).tax.drag
    assert drag.shape == (10, 24, 2)
    np.testing.assert_allclose(drag[..., 0], market.interest["AAA"].to_numpy()[months] / 12 * 0.22)
    np.testing.assert_allclose(drag[..., 1], 0.02 / 12 * 0.15)
    out = run_montecarlo(market, {"two": PORTS["two"]}, [NoRebalance()], 2, SCHED, SMALL, tax=tax)
    assert (out["dividend_tax"] > 0).all() and (out["tax_drag"] > 0).all()


# ---------------------------------------------------------------------------
# Summaries
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("real", [False, True])
def test_fan_uses_the_same_paths_as_the_runner(market_cpi, real):
    kw = dict(real=real, costs=COSTS, tax=TAX)
    rows = run_montecarlo(market_cpi, {"lev": PORTS["lev"]}, [Hybrid(1.5)], 3, SCHED, SMALL, **kw)
    res = montecarlo_paths(market_cpi, PORTS["lev"], Hybrid(1.5), 3, SCHED, SMALL, **kw)
    np.testing.assert_array_equal(res.value[:, -1], rows["final_value"])
    fan = fan_percentiles(res)
    assert list(fan.columns) == ["p5", "p25", "p50", "p75", "p95", "contributed"] and len(fan) == 37
    assert (np.diff(fan[["p5", "p25", "p50", "p75", "p95"]].to_numpy(), axis=1) >= 0).all()
    np.testing.assert_allclose(fan.iloc[-1][["p5", "p50", "p95"]].astype(float),
                               rows["final_value"].quantile([0.05, 0.5, 0.95]), rtol=1e-12)
    assert fan["contributed"].iloc[-1] == SCHED.total(36)


def test_outcome_table_counts_paths():
    df = pd.DataFrame({"variant": "a", "rule": "none", "final_value": [50.0, 100.0, 150.0, 400.0],
                       "contributed": 120.0})
    row = outcome_table(df, 150).loc[("a", "none")]
    assert row["paths"] == 4 and row["reach_target"] == 0.5 and row["end_below"] == 0.5
    taxed = outcome_table(df.assign(final_after_tax=df["final_value"] * 0.9), 150).loc[("a", "none")]
    assert taxed["reach_target"] == 0.25 and taxed["end_below"] == 0.5
    wd = outcome_table(df.assign(success=[0.0, 1.0, 1.0, 1.0]), 0)
    assert wd.loc[("a", "none"), "success"] == 0.75 and "end_below" not in wd and (wd["reach_target"] == 1).all()


def test_sampling_settings(settings):
    s = sampling(settings)
    assert s == Sampling(2000, 12.0, 12345, None)  # decision D30
    assert sampling(settings, seed=1, from_year=1990) == Sampling(2000, 12.0, 1, 1990)
    assert sampling_margin(2000) == pytest.approx(0.0219, abs=1e-4)
    assert settings["montecarlo"]["target_value"] > 0


def test_two_thousand_thirty_year_paths_run_within_budget(market):
    import time

    t0 = time.perf_counter()
    out = run_montecarlo(market, {"lev": PORTS["lev"]}, RULES, 30, SCHED, Sampling(), costs=COSTS)
    assert len(out) == 2000 * len(RULES)
    assert time.perf_counter() - t0 < 10
