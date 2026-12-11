"""Offline tests for the engine, `none`/`calendar` rules and metrics."""
import numpy as np
import pandas as pd
import pytest

from bt.engine import ContributionSchedule, daily_path, normalize_targets, run_single, simulate
from bt.metrics import cagr, irr, max_drawdown, summarize
from bt.rules import Calendar, NoRebalance, StepContext, make_rule

SCHED = ContributionSchedule(initial=1_000, monthly=100, yearly_step=10)
RULES = [NoRebalance(), Calendar("monthly"), Calendar("quarterly"), Calendar("yearly")]


def random_returns(n_runs=8, n_months=60, k=4, seed=0, vol=0.08):
    rng = np.random.default_rng(seed)
    return rng.normal(0.007, vol, size=(n_runs, n_months, k)).clip(-0.6, None)


TARGETS = np.array([0.4, 0.3, 0.2, 0.1])


# ---------------------------------------------------------------------------
# Contribution schedule
# ---------------------------------------------------------------------------
def test_schedule_amounts_step_on_anniversaries():
    a = SCHED.amounts(26)
    assert (a[:12] == 100).all() and (a[12:24] == 110).all() and (a[24:] == 120).all()


@pytest.mark.parametrize("n_months", [1, 12, 13, 240, 360, 365])
def test_total_contributed_matches_closed_form(n_months):
    res = simulate(random_returns(2, n_months), TARGETS, SCHED, NoRebalance())
    assert res.contributed[-1] == pytest.approx(SCHED.total(n_months))
    assert res.contributed[-1] == pytest.approx(SCHED.initial + SCHED.amounts(n_months).sum())


def test_closed_form_30_years():
    # 1000 + 12 * (30*100 + 10*30*29/2) = 1000 + 12 * 7350
    assert SCHED.total(360) == pytest.approx(89_200)


def test_cashflows_layout():
    cf = ContributionSchedule(1000, 100, 0).cashflows(np.array([5000.0]), 3)
    assert cf.tolist() == [[-1100.0, -100.0, -100.0, 5000.0]]


# ---------------------------------------------------------------------------
# Engine invariants
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("rule", RULES, ids=repr)
@pytest.mark.parametrize("seed", range(5))
def test_weights_sum_to_one_and_holdings_non_negative(rule, seed):
    res = simulate(random_returns(seed=seed), TARGETS, SCHED, rule, keep_trades=True)
    assert np.allclose(res.weights.sum(axis=2), 1.0, atol=1e-12)
    assert (res.holdings >= 0).all()
    # each step's trades invest exactly that step's contribution
    c = SCHED.amounts(res.n_months)
    np.testing.assert_allclose(res.trades[:, 1:-1].sum(axis=2), np.broadcast_to(c[1:], (8, res.n_months - 1)))


def test_initial_investment_at_target_weights():
    res = simulate(random_returns(), TARGETS, SCHED, Calendar("yearly"))
    np.testing.assert_allclose(res.weights[:, 0], np.broadcast_to(TARGETS, (8, 4)))
    assert res.value[0, 0] == pytest.approx(1_100)


def test_one_asset_no_contributions_equals_asset_total_return():
    rng = np.random.default_rng(1)
    R = rng.normal(0.01, 0.05, size=(120, 1))
    res = simulate(R, np.array([1.0]), ContributionSchedule(10_000, 0, 0), NoRebalance())
    assert res.value[0, -1] == pytest.approx(10_000 * np.prod(1 + R[:, 0]), rel=1e-12)
    np.testing.assert_allclose(res.nav[0], res.value[0] / 10_000)


def test_batched_runs_equal_individual_runs():
    R = random_returns(n_runs=3)
    batch = simulate(R, TARGETS, SCHED, Calendar("quarterly"))
    for i in range(3):
        single = simulate(R[i], TARGETS, SCHED, Calendar("quarterly"))
        np.testing.assert_allclose(batch.value[i], single.value[0])
        np.testing.assert_allclose(batch.nav[i], single.nav[0])


def test_rejects_bad_inputs():
    with pytest.raises(ValueError):
        simulate(random_returns(), np.array([0.5, 0.5, 0.5, 0.5]), SCHED, NoRebalance())
    with pytest.raises(ValueError):
        simulate(random_returns(), TARGETS, ContributionSchedule(0, 0, 0), NoRebalance())
    bad = random_returns()
    bad[0, 3, 1] = np.nan
    with pytest.raises(ValueError):
        simulate(bad, TARGETS, SCHED, NoRebalance())


def test_effective_leverage():
    lev = np.array([1, 1, 1, 3.0])
    res = simulate(random_returns(), TARGETS, SCHED, Calendar("monthly"), leverage=lev)
    assert res.effective_leverage[0, 0] == pytest.approx(0.9 + 0.3)
    np.testing.assert_allclose(res.effective_leverage, res.weights @ lev)


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("seed", range(10))
def test_none_never_sells(seed):
    res = simulate(random_returns(seed=seed), TARGETS, SCHED, NoRebalance(), keep_trades=True)
    assert (res.trades >= 0).all()


def test_none_routes_contribution_by_target():
    h = np.array([[100.0, 0, 0, 0]])
    tr = NoRebalance().apply(h, TARGETS, np.array([1000.0]), StepContext(5))
    np.testing.assert_allclose(tr, [[400, 300, 200, 100]])


def test_calendar_monthly_hits_target_every_step():
    res = simulate(random_returns(), TARGETS, SCHED, Calendar("monthly"))
    # every step except the final valuation-only step is exactly on target
    np.testing.assert_allclose(res.weights[:, :-1], np.broadcast_to(TARGETS, res.weights[:, :-1].shape), atol=1e-12)


def test_calendar_yearly_rebalances_only_on_anniversaries():
    res = simulate(random_returns(n_months=48), TARGETS, SCHED, Calendar("yearly"))
    off = np.abs(res.weights - TARGETS).max(axis=(0, 2))
    assert off[[12, 24, 36]].max() < 1e-12
    assert off[[6, 18, 30]].min() > 1e-4  # drifted in between


def test_make_rule():
    assert repr(make_rule("calendar", freq="quarterly")) == "calendar_quarterly"
    assert repr(make_rule("none")) == "none"
    with pytest.raises(ValueError):
        make_rule("nope")


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------
def test_irr_constant_monthly_return_with_contributions():
    n = 120
    R = np.full((n, 2), 0.01)
    res = simulate(R, np.array([0.5, 0.5]), SCHED, Calendar("yearly"))
    out = summarize(res, SCHED)
    assert out["irr"].iloc[0] == pytest.approx(1.01**12 - 1, abs=1e-10)
    assert out["twr_cagr"].iloc[0] == pytest.approx(1.01**12 - 1, abs=1e-12)
    assert out["max_drawdown"].iloc[0] == pytest.approx(0.0)


def test_irr_batched_and_known_value():
    # invest 100, get 121 two years later -> 10%/yr (annual periods)
    cf = np.array([[-100.0, 0.0, 121.0], [-100.0, 0.0, 100.0]])
    assert irr(cf, periods_per_year=1) == pytest.approx([0.10, 0.0], abs=1e-12)


def test_max_drawdown_known_path():
    x = np.array([[1.0, 1.2, 0.9, 1.0, 1.3], [1.0, 1.1, 1.2, 1.3, 1.4]])
    assert max_drawdown(x) == pytest.approx([-0.25, 0.0])


def test_cagr():
    assert cagr(np.array([1.0] + [0] * 23 + [1.21])) == pytest.approx(0.10)


def test_drawdown_on_nav_is_not_masked_by_contributions():
    R = np.zeros((24, 1))
    R[12, 0] = -0.5  # one crash month
    res = simulate(R, np.array([1.0]), ContributionSchedule(1000, 10_000, 0), NoRebalance())
    assert max_drawdown(res.value[0]) > -0.5  # big contributions soften the value drawdown
    assert max_drawdown(res.nav[0]) == pytest.approx(-0.5)


# ---------------------------------------------------------------------------
# Market data + daily path (synthetic spliced series)
# ---------------------------------------------------------------------------
# `market` fixture lives in conftest.py


def test_market_monthly_matches_daily_compounding(market):
    m = market.monthly["BBB"].dropna()
    d = market.daily["BBB"].dropna()
    from bt.engine import month_end_label

    from_daily = (1 + d).groupby(month_end_label(d.index)).prod() - 1
    np.testing.assert_allclose(m.to_numpy(), from_daily.reindex(m.index).to_numpy(), rtol=1e-10)


def test_market_drops_incomplete_last_month_and_partial_first_month(market):
    assert market.monthly.index[-1] == pd.Timestamp("2009-11-30")
    assert np.isnan(market.monthly.loc["2003-06-30", "DDD"])  # partial first month
    assert not np.isnan(market.monthly.loc["2003-07-31", "DDD"])


def test_valid_starts(market):
    starts = market.valid_starts(["AAA", "DDD"], 24)
    assert starts[0] == pd.Timestamp("2003-06-30")
    assert starts[-1] == pd.Timestamp("2007-11-30")
    for s in [starts[0], starts[-1]]:
        market.window(["AAA", "DDD"], s, 24)  # no error


def test_run_single_and_window_errors(market):
    res = run_single(market, {"AAA": 60, "DDD": 40}, "2004-01-31", 3, SCHED, Calendar("yearly"))
    assert len(res.dates) == 37 and res.dates[0] == pd.Timestamp("2004-01-31")
    assert res.effective_leverage[0, 0] == pytest.approx(0.6 + 1.2)
    with pytest.raises(ValueError):
        run_single(market, {"AAA": 60, "DDD": 40}, "2002-01-31", 3, SCHED, NoRebalance())  # DDD not live yet
    with pytest.raises(ValueError):
        run_single(market, {"AAA": 100}, "2008-01-31", 5, SCHED, NoRebalance())  # runs past the data


def test_daily_path_agrees_with_monthly_engine(market):
    res = run_single(market, {"AAA": 50, "BBB": 30, "DDD": 20}, "2004-03-31", 4, SCHED, Calendar("quarterly"))
    path = daily_path(market, res)
    from bt.engine import month_end_label

    last_day_nav = path["nav"].iloc[1:].groupby(month_end_label(path.index[1:])).last()
    np.testing.assert_allclose(last_day_nav.to_numpy(), res.nav[0, 1:], rtol=1e-10)
    assert max_drawdown(path["nav"].to_numpy()) <= max_drawdown(res.nav[0]) + 1e-12  # daily sees deeper troughs


def test_normalize_targets_accepts_percent():
    funds, t = normalize_targets({"A": 40, "B": 40, "C": 20})
    assert funds == ["A", "B", "C"] and t == pytest.approx([0.4, 0.4, 0.2])


def test_irr_guess_does_not_change_answer():
    rng = np.random.default_rng(5)
    res = simulate(rng.normal(0.008, 0.06, size=(50, 240, 2)), np.array([0.5, 0.5]), SCHED, Calendar("yearly"))
    cf = SCHED.cashflows(res.value[:, -1], 240)
    a = irr(cf)
    b = irr(cf, guess=(res.nav[:, -1] / res.nav[:, 0]) ** (1 / 240) - 1)
    np.testing.assert_allclose(a, b, atol=1e-10)


def test_irr_near_total_loss_is_finite():
    # 100% TQQQ from 1989-09, 20 years: the fund nearly vanished in 2000-02 and the unit index
    # ends at 0.44. Newton doesn't converge from the TWR guess, and the bracketed fallback used
    # to overflow at -99%/month over 240 months and return NaN.
    cf = SCHED.cashflows(np.array([20_539.866]), 240)
    r = irr(cf, guess=-0.00340625)
    assert r[0] == pytest.approx(-0.1171, abs=1e-4)
    disc = (1 + r[0]) ** (-np.arange(241) / 12)
    assert (cf[0] * disc).sum() == pytest.approx(0, abs=1e-6)


def test_irr_survives_an_overflowing_newton_step():
    """Losing runs of long plans used to overflow near -99% a month and come back as an IRR of -100%."""
    from bt.metrics import irr

    cf = np.full((1, 241), -100.0)  # $24,000 in, $16,046 out, from a guess where Newton overshoots
    cf[0, -1] = 16_046.149667222384
    m = (1.0 + irr(cf, guess=0.0033958219565859427)[0]) ** (1 / 12) - 1.0
    assert m == pytest.approx(-0.0036, abs=1e-4)
    assert (cf[0] * (1 + m) ** -np.arange(241.0)).sum() == pytest.approx(0, abs=1e-3)
