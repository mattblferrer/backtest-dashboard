"""Offline tests for the withdrawal phase (Phase 11, decisions D21-D24)."""
import numpy as np
import pandas as pd
import pytest

from bt.engine import (
    ContributionSchedule,
    apply_costs,
    daily_path,
    run_single,
    simulate,
    withdrawal_factors,
)
from bt.metrics import irr, max_drawdown, summarize
from bt.rolling import (
    intramonth_growth,
    intramonth_max_drawdown,
    percentile_table,
    run_rolling,
    success_by_rate,
    value_paths,
    window_tensor,
    withdrawal_table,
)
from bt.rules import Band, BuyOnly, Calendar, Hybrid, NoRebalance, StepContext, reverse_water_fill

SCHED = ContributionSchedule(initial=1_000, monthly=100, yearly_step=10)
TARGETS = np.array([0.4, 0.3, 0.2, 0.1])
RATES = np.array([0.0005, 0.0005, 0.001, 0.003])
ALL_RULES = [NoRebalance(), Calendar("monthly"), Calendar("yearly"), Band(0.05), Band(None, 0.25), BuyOnly(),
             Hybrid(1.5), Hybrid(1.2)]


def plan(accumulate=0, years=10, strategy="fixed_rate", rate=0.04, initial=100_000.0, monthly=500.0, step=0.0):
    """(schedule, run length in months) for `accumulate` contribution years, then `years` withdrawal years."""
    return (ContributionSchedule(initial, monthly, step, withdraw_years=years, withdraw_strategy=strategy,
                                 withdraw_rate=rate), 12 * (accumulate + years))


def random_returns(n_runs=8, n_months=120, k=4, seed=0, vol=0.05, drift=0.006):
    rng = np.random.default_rng(seed)
    R = rng.normal(drift, vol, size=(n_runs, n_months, k))
    R[:, :, -1] = 3 * R[:, :, 0]  # a volatile "3x" fund so the mix drifts
    return R.clip(-0.9, None)


def random_inflation(n_runs, n_months, seed=1):
    return np.random.default_rng(seed).normal(0.0025, 0.003, size=(n_runs, n_months))


def price_level(pi):
    return np.concatenate([np.ones((pi.shape[0], 1)), np.cumprod(1.0 + pi, axis=1)], axis=1)


# ---------------------------------------------------------------------------
# Schedule
# ---------------------------------------------------------------------------
def test_schedule_layout():
    sched, n = plan(accumulate=2, years=3)
    assert sched.withdraws and sched.withdraw_start(n) == 24
    a = sched.amounts(n)
    assert (a[:24] == 500).all() and (a[24:] == 0).all()
    assert sched.total(n) == pytest.approx(100_000 + 24 * 500)
    no_acc, n0 = plan(accumulate=0, years=3)
    assert no_acc.withdraw_start(n0) == 0 and no_acc.total(n0) == 100_000
    assert (no_acc.amounts(n0) == 0).all()


def test_schedule_validation():
    with pytest.raises(ValueError):
        ContributionSchedule(1, 1, withdraw_strategy="annuity")
    with pytest.raises(ValueError):
        ContributionSchedule(1, 1, withdraw_years=-1)
    with pytest.raises(ValueError):
        ContributionSchedule(1, 1, withdraw_rate=-0.01)
    with pytest.raises(ValueError):
        plan(years=5)[0].withdraw_start(48)  # 4-year run, 5 withdrawal years


@pytest.mark.parametrize("rule", ALL_RULES, ids=repr)
@pytest.mark.parametrize("costs", [None, RATES], ids=["free", "costs"])
def test_zero_withdrawal_years_are_bit_identical(rule, costs):
    R = random_returns()
    base = simulate(R, TARGETS, SCHED, rule, keep_trades=True, costs=costs)
    off = ContributionSchedule(1_000, 100, 10, withdraw_years=0, withdraw_strategy="percent_of_value",
                               withdraw_rate=0.07)
    same = simulate(R, TARGETS, off, rule, keep_trades=True, costs=costs, inflation=random_inflation(8, 120),
                    real=True)
    for attr in ["value", "holdings", "nav", "units", "effective_leverage", "trades", "costs", "sold", "contributed"]:
        np.testing.assert_array_equal(getattr(same, attr), getattr(base, attr), err_msg=attr)
    assert same.withdrawn is None and not same.withdraws and not same.depleted.any()
    pd.testing.assert_frame_equal(summarize(same, off), summarize(base, SCHED), check_exact=True)


def test_zero_withdrawal_years_rolling_is_identical(market_cpi):
    ports = {"lev": {"AAA": 50, "BBB": 30, "DDD": 20}}
    off = ContributionSchedule(1_000, 100, 10, withdraw_years=0)
    for real in [False, True]:
        a = run_rolling(market_cpi, ports, [Calendar("quarterly"), Hybrid(1.5)], 3, SCHED, real=real)
        b = run_rolling(market_cpi, ports, [Calendar("quarterly"), Hybrid(1.5)], 3, off, real=real)
        pd.testing.assert_frame_equal(a, b, check_exact=True)
        assert "success" not in a


# ---------------------------------------------------------------------------
# Rules with negative cash (D23)
# ---------------------------------------------------------------------------
def random_withdrawal_state(seed, n=300, k=4):
    rng = np.random.default_rng(seed)
    holdings = rng.lognormal(0, 1.5, size=(n, k)) * rng.integers(0, 2, size=(n, k))  # some zeros
    holdings[np.arange(n), rng.integers(0, k, n)] += 1.0  # nothing is empty
    total = holdings.sum(axis=1)
    frac = rng.choice([0.0, 1e-6, 0.01, 0.3, 0.99, 1.0], size=n) * rng.uniform(0.5, 1.0, n)
    frac[:3] = [1.0, 0.0, 1e-12]
    targets = rng.dirichlet(np.ones(k))
    return holdings, targets, -frac * total


@pytest.mark.parametrize("rule", ALL_RULES, ids=repr)
@pytest.mark.parametrize("seed", range(10))
def test_rules_raise_withdrawals_exactly(rule, seed):
    h, t, cash = random_withdrawal_state(seed)
    tr = rule.apply(h, t, cash, StepContext(step=12))
    np.testing.assert_allclose(tr.sum(axis=1), cash, rtol=1e-9, atol=1e-9)
    assert (h + tr >= -1e-9).all()


@pytest.mark.parametrize("seed", range(10))
def test_sell_only_and_pro_rata_rules_never_buy_while_withdrawing(seed):
    h, t, cash = random_withdrawal_state(seed)
    for rule in [NoRebalance(), BuyOnly(), Calendar("quarterly")]:  # step 13: calendar not due
        assert (rule.apply(h, t, cash, StepContext(step=13)) <= 1e-12).all(), rule
    tr = NoRebalance().apply(h, t, cash, StepContext(step=13))  # pro rata: every fund loses the same share
    np.testing.assert_allclose(tr, cash[:, None] * h / h.sum(axis=1, keepdims=True), rtol=1e-12, atol=1e-12)


def test_calendar_and_band_rebalance_on_the_reduced_total():
    h = np.array([[700.0, 300.0]])
    t = np.array([0.5, 0.5])
    cash = np.array([-100.0])
    np.testing.assert_allclose(Calendar("yearly").apply(h, t, cash, StepContext(step=12)), [[-250.0, 150.0]])
    np.testing.assert_allclose(Calendar("yearly").apply(h, t, cash, StepContext(step=5)), [[-70.0, -30.0]])
    np.testing.assert_allclose(Band(0.05).apply(h, t, cash, StepContext(step=5)), [[-250.0, 150.0]])


def test_reverse_water_fill_by_hand():
    h = np.array([[60.0, 20.0, 20.0], [60.0, 20.0, 20.0], [30.0, 30.0, 30.0], [10.0, 50.0, 40.0]])
    t = np.array([1 / 3, 1 / 3, 1 / 3])
    amount = np.array([30.0, 50.0, 30.0, 100.0])
    tr = reverse_water_fill(h, t, amount)
    np.testing.assert_allclose(tr[0], [-30.0, 0.0, 0.0])  # only the most overweight fund
    np.testing.assert_allclose(tr[1], [-40 - 10 / 3, -10 / 3, -10 / 3])  # down to the others, then together
    np.testing.assert_allclose(tr[2], [-10.0, -10.0, -10.0])  # at target: pro rata
    np.testing.assert_allclose(tr[3], [-10.0, -50.0, -40.0])  # everything


def test_reverse_water_fill_sells_zero_target_funds_first():
    h = np.array([[50.0, 50.0, 40.0]])
    t = np.array([0.5, 0.5, 0.0])
    np.testing.assert_allclose(reverse_water_fill(h, t, np.array([30.0])), [[0.0, 0.0, -30.0]])
    np.testing.assert_allclose(reverse_water_fill(h, t, np.array([60.0])), [[-10.0, -10.0, -40.0]])


@pytest.mark.parametrize("seed", range(20))
def test_reverse_water_fill_levels(seed):
    """Every fund it sells ends at one common holdings/target level; funds it leaves are at or below it."""
    h, t, cash = random_withdrawal_state(seed)
    amount = -cash
    tr = reverse_water_fill(h, t, amount)
    assert (tr <= 0).all()
    np.testing.assert_allclose(tr.sum(axis=1), cash, rtol=1e-9, atol=1e-9)
    ratio = (h + tr) / t
    for i in range(len(h)):
        sold = tr[i] < -1e-9 * max(1.0, h[i].sum())
        if sold.any():
            level = ratio[i, sold]
            np.testing.assert_allclose(level, level.max(), rtol=1e-7, atol=1e-9)
            assert (ratio[i, ~sold] <= level.max() * (1 + 1e-7) + 1e-9).all()


def test_hybrid_sells_above_k_first_then_trims():
    t = np.array([0.5, 0.5])
    # A is above 1.5 x target: sold back to target (400), covering the withdrawal; the rest is water-filled.
    tr = Hybrid(1.5).apply(np.array([[800.0, 100.0]]), t, np.array([-50.0]), StepContext(step=3))
    np.testing.assert_allclose(tr, [[-(800 - 450), 350 - 50]])
    # Nothing above k: the withdrawal is trimmed from the most overweight fund.
    tr = Hybrid(1.5).apply(np.array([[600.0, 400.0]]), t, np.array([-150.0]), StepContext(step=3))
    np.testing.assert_allclose(tr, [[-150.0, 0.0]])


# ---------------------------------------------------------------------------
# Engine: amounts (D22)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("accumulate", [0, 2])
def test_fixed_rate_rises_exactly_with_cpi(accumulate):
    sched, n = plan(accumulate=accumulate, years=5, rate=0.04)
    R = random_returns(4, n, seed=3, vol=0.02)
    pi = random_inflation(4, n, seed=4)
    res = simulate(R, TARGETS, sched, Calendar("yearly"), inflation=pi)
    assert not res.depleted.any()
    s = 12 * accumulate
    P = price_level(pi)
    w0 = 0.04 * res.retire_value / 12
    for t in range(s, n):
        a = s + (t - s) // 12 * 12
        np.testing.assert_allclose(res.withdrawn[:, t], w0 * P[:, a] / P[:, s], rtol=1e-12)
    assert (res.withdrawn[:, :s] == 0).all() and (res.withdrawn[:, n] == 0).all()
    # total withdrawn = the sum of the schedule
    expected = 12 * w0 * sum(P[:, s + 12 * j] / P[:, s] for j in range(5))
    np.testing.assert_allclose(res.total_withdrawn, expected, rtol=1e-12)


def test_fixed_rate_value_at_start_of_withdrawals():
    sched, n = plan(accumulate=2, years=3, rate=0.05)
    R = random_returns(3, n, seed=5)
    res = simulate(R, TARGETS, sched, NoRebalance())
    s = 24
    pre = (res.holdings[:, s - 1] * (1 + R[:, s - 1])).sum(axis=1)  # value after month 24's returns
    np.testing.assert_allclose(res.retire_value, pre, rtol=1e-14)
    np.testing.assert_allclose(res.withdrawn[:, s], 0.05 * pre / 12, rtol=1e-14)
    # With no contribution years the first withdrawal comes out of the lump sum on the start date.
    sched0, n0 = plan(accumulate=0, years=3, rate=0.06)
    res0 = simulate(random_returns(2, n0), TARGETS, sched0, NoRebalance())
    assert res0.withdrawn[0, 0] == pytest.approx(100_000 * 0.06 / 12)
    assert res0.value[0, 0] == pytest.approx(100_000 * (1 - 0.06 / 12))
    assert res0.contributed[0] == 100_000 and (res0.contributed == 100_000).all()


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("rule", [NoRebalance(), BuyOnly(), Hybrid(1.5), Calendar("monthly")], ids=repr)
def test_percent_of_value_never_depletes(seed, rule):
    sched, n = plan(accumulate=1, years=9, strategy="percent_of_value", rate=0.12)
    R = random_returns(16, n, seed=seed, vol=0.08, drift=-0.01)  # falling, volatile markets
    res = simulate(R, TARGETS, sched, rule, costs=RATES)
    assert not res.depleted.any() and (res.value > 0).all()
    pre = np.empty_like(res.value)
    pre[:, 1:] = (res.holdings[:, :-1] * (1 + R)).sum(axis=2)
    for t in range(12, n):  # rate x the value on the last anniversary, in 12 parts
        a = 12 + (t - 12) // 12 * 12
        np.testing.assert_allclose(res.withdrawn[:, t], 0.12 * pre[:, a] / 12, rtol=1e-12)


def test_percent_of_value_can_only_deplete_on_a_near_total_loss():
    sched, n = plan(years=2, strategy="percent_of_value", rate=0.04)
    R = np.full((n, 1), 0.0)
    R[3] = -0.999  # a 99.9% loss within the year: the rest of the year's parts are more than what's left
    res = simulate(R, np.array([1.0]), sched, NoRebalance())
    assert res.depleted_step[0] == 4


def test_withdrawal_factors_real_mode_restates_actual_dollars():
    sched, n = plan(accumulate=1, years=2)
    pi = random_inflation(3, n)
    P = price_level(pi)
    nominal = withdrawal_factors(sched, n, pi, False, 3)
    real = withdrawal_factors(sched, n, pi, True, 3)
    # real amount = nominal amount / P(t), and the base was set from the real value V(s) = V_nom(s) / P(s)
    np.testing.assert_allclose(real[:, 12:], nominal[:, 12:] * P[:, [12]] / P[:, 12:], rtol=1e-14)
    pct = plan(accumulate=1, years=2, strategy="percent_of_value")[0]
    assert (withdrawal_factors(pct, n, pi, False, 3) == 1).all()


@pytest.mark.parametrize("strategy", ["fixed_rate", "percent_of_value"])
@pytest.mark.parametrize("costs", [None, {"AAA": 0.0005, "BBB": 0.001}], ids=["free", "costs"])
def test_real_mode_is_nominal_in_start_date_dollars(market_cpi, strategy, costs):
    """With no contribution years, the same plan in real mode is the nominal run divided by the CPI path."""
    sched = ContributionSchedule(100_000, 0, 0, withdraw_years=4, withdraw_strategy=strategy, withdraw_rate=0.3)
    start = pd.Timestamp("2001-03-31")
    w = {"AAA": 60, "BBB": 40}
    nom = run_single(market_cpi, w, start, 4, sched, Hybrid(1.5), costs=costs)
    real = run_single(market_cpi, w, start, 4, sched, Hybrid(1.5), real=True, costs=costs)
    P = price_level(market_cpi.inflation_windows([start], 48))[0]
    np.testing.assert_allclose(real.value[0] * P, nom.value[0], rtol=1e-10)
    np.testing.assert_allclose(real.withdrawn[0] * P, nom.withdrawn[0], rtol=1e-10)
    assert real.depleted_step[0] == nom.depleted_step[0]


# ---------------------------------------------------------------------------
# Depletion (D24) and IRR cash flows
# ---------------------------------------------------------------------------
def test_depletion_by_hand():
    """One fund losing 10% a month, $1,000, withdrawing 60% a year ($50 a month, no inflation).

    Value before each withdrawal: v_t = (v_{t-1} - 50) x 0.9, starting from 1000 - 50 = 950 invested.
    """
    sched = ContributionSchedule(1_000, 0, 0, withdraw_years=2, withdraw_rate=0.6)
    R = np.full((24, 1), -0.10)
    res = simulate(R, np.array([1.0]), sched, BuyOnly(), keep_trades=True)
    v, t, paid = 950.0, 0, [50.0]
    while True:
        t += 1
        v *= 0.9
        if v <= 50:
            paid.append(v)
            break
        v -= 50
        paid.append(50.0)
    assert res.depleted_step[0] == t == 11
    np.testing.assert_allclose(res.withdrawn[0, : t + 1], paid)
    assert (res.withdrawn[0, t + 1:] == 0).all()
    assert (res.value[0, t:] == 0).all() and (res.holdings[0, t:] == 0).all()
    assert np.isnan(res.weights[0, t:]).all() and np.isnan(res.effective_leverage[0, t:]).all()
    assert (res.nav[0, t:] == res.nav[0, t]).all()  # frozen
    np.testing.assert_allclose(res.nav[0, : t + 1], 0.9 ** np.arange(t + 1))  # time-weighted: just the fund
    assert (res.units[0, t:] == 0).all()
    s = summarize(res, sched).iloc[0]
    assert s.success == 0 and s.years_lasted == pytest.approx(11 / 12) and s.lowest_value == 0
    assert s.total_withdrawn == pytest.approx(sum(paid)) and s.final_value == 0
    cf = np.zeros(25)
    cf[0] = -1_000 + 50
    cf[1 : t + 1] = paid[1:]
    assert s.irr == pytest.approx(irr(cf)[0], rel=1e-9)
    np.testing.assert_allclose(sched.cashflows(res.value[:, -1], 24, res.withdrawn)[0], cf)
    assert s.peak_leverage == 1.0 and np.isfinite(s.max_drawdown)


def test_depletion_with_costs_takes_the_net_liquidation_value():
    sched = ContributionSchedule(1_000, 0, 0, withdraw_years=2, withdraw_rate=0.6)
    R = np.full((24, 2), -0.10)
    c = np.array([0.001, 0.003])
    res = simulate(R, np.array([0.5, 0.5]), sched, NoRebalance(), costs=c, keep_trades=True)
    t = res.depleted_step[0]
    h_before = res.holdings[0, t - 1] * 0.9
    assert res.withdrawn[0, t] == pytest.approx(h_before @ (1 - c), rel=1e-12)
    assert res.costs[0, t] == pytest.approx(h_before @ c, rel=1e-12)
    assert (res.value[0, t:] == 0).all()


def test_runs_deplete_independently_in_a_batch():
    sched = ContributionSchedule(1_000, 0, 0, withdraw_years=3, withdraw_rate=0.5)
    R = np.stack([np.full((36, 1), r) for r in [-0.08, 0.0, 0.03]])
    res = simulate(R, np.array([1.0]), sched, NoRebalance())
    assert res.depleted.tolist() == [True, True, False]
    assert res.depleted_step[0] < res.depleted_step[1]
    assert (res.value[2] > 0).all()
    np.testing.assert_allclose(res.nav[1], 1.0)
    # nothing more is paid after a run runs out; the survivors keep their schedule
    np.testing.assert_allclose(res.withdrawn[2, :36], 1000 * 0.5 / 12)


@pytest.mark.parametrize("rule", ALL_RULES, ids=repr)
@pytest.mark.parametrize("seed", range(3))
def test_invariants_while_withdrawing(rule, seed):
    sched, n = plan(accumulate=2, years=8, rate=0.09)
    R = random_returns(16, n, seed=seed, vol=0.07)
    lev = np.array([1, 1, -1, 3.0])
    res = simulate(R, TARGETS, sched, rule, lev, keep_trades=True, inflation=random_inflation(16, n, seed))
    alive = res.alive
    np.testing.assert_allclose(res.weights.sum(axis=2)[alive], 1.0, atol=1e-12)
    assert (res.holdings >= 0).all()
    # each step: value after = value before + contribution - withdrawal (no costs)
    pre = (res.holdings[:, :-1] * (1 + R)).sum(axis=2)
    contrib = np.r_[sched.amounts(n)[1:], 0.0]
    np.testing.assert_allclose(res.value[:, 1:], pre + contrib - res.withdrawn[:, 1:], rtol=1e-10, atol=1e-9)
    if isinstance(rule, BuyOnly):  # sell-only while withdrawing
        assert (res.trades[:, 24:] <= 1e-12).all()
        assert (res.sold == 0).all()


# ---------------------------------------------------------------------------
# Costs (D23): sales grossed up so the net is the withdrawal
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("rule", ALL_RULES, ids=repr)
@pytest.mark.parametrize("seed", range(3))
def test_costs_gross_up_sales(rule, seed):
    sched, n = plan(accumulate=1, years=6, rate=0.05)
    R = random_returns(12, n, seed=seed, vol=0.05)
    res = simulate(R, TARGETS, sched, rule, keep_trades=True, costs=RATES)
    assert not res.depleted.any()
    # the amount withdrawn follows the plan (only the base value differs, through the costs)
    np.testing.assert_allclose(res.withdrawn[:, 12:n] / res.retire_value[:, None], 0.05 / 12, rtol=1e-12)
    np.testing.assert_allclose(res.costs, (np.abs(res.trades) * RATES).sum(axis=2), rtol=1e-12, atol=1e-12)
    pre = (res.holdings[:, :-1] * (1 + R)).sum(axis=2)
    contrib = np.r_[sched.amounts(n)[1:], 0.0]
    np.testing.assert_allclose(res.value[:, 1:], pre + contrib - res.withdrawn[:, 1:] - res.costs[:, 1:], rtol=1e-10)
    assert (res.holdings >= 0).all()
    assert (res.costs[:, 12:n] > 0).all()  # every withdrawal pays to sell
    if isinstance(rule, BuyOnly):
        assert (res.trades[:, 12:] <= 1e-12).all()


def test_gross_up_by_hand():
    """Pro-rata sale of $100 from 600/400 with costs 1% and 2%: sells 60/40 grossed up by one factor g
    so that g x (60 x 0.99 + 40 x 0.98) = 100, i.e. g = 100 / 98.6."""
    h = np.array([[600.0, 400.0]])
    cash = np.array([-100.0])
    tr = NoRebalance().apply(h, np.array([0.5, 0.5]), cash, StepContext(step=5))
    executed, paid = apply_costs(tr, cash, np.array([0.01, 0.02]), h)
    g = 100 / 98.6
    np.testing.assert_allclose(executed, [[-60 * g, -40 * g]], rtol=1e-14)
    assert paid[0] == pytest.approx(g * (0.6 + 0.8), rel=1e-14)
    assert executed.sum() == pytest.approx(-100 - paid[0], rel=1e-14)


def test_gross_up_falls_back_to_pro_rata_rather_than_overselling():
    h = np.array([[50.0, 100.0]])
    t = np.array([0.5, 0.5])
    cash = np.array([-50.0])
    tr = np.array([[-50.0, 0.0]])  # a rule selling all of one fund
    rate = np.array([0.01, 0.01])
    executed, paid = apply_costs(tr, cash, rate, h)
    assert (h + executed >= 0).all()
    np.testing.assert_allclose(executed, -h * 50 / (150 * 0.99))
    assert -(executed.sum()) - paid[0] == pytest.approx(50.0)
    del t


# ---------------------------------------------------------------------------
# Rolling windows, summaries and paths
# ---------------------------------------------------------------------------
@pytest.fixture
def wd_results(market_cpi):
    ports = {"two": {"AAA": 60, "BBB": 40}, "lev": {"AAA": 50, "BBB": 30, "DDD": 20}}
    sched = ContributionSchedule(10_000, 200, 0, withdraw_years=3, withdraw_rate=0.33)  # some windows run out
    rules = [NoRebalance(), Calendar("yearly"), BuyOnly(), Hybrid(1.5)]
    return ports, sched, rules, run_rolling(market_cpi, ports, rules, 4, sched, costs={"DDD": 0.0003})


def test_rolling_withdrawal_columns(wd_results, market_cpi):
    ports, sched, rules, res = wd_results
    for col in ["success", "years_lasted", "retire_value", "lowest_value", "total_withdrawn", "depleted_at"]:
        assert col in res
    assert set(res["success"].unique()) <= {0.0, 1.0}
    assert ((res["success"] == 1) == res["depleted_at"].isna()).all()
    assert (res.loc[res["success"] == 1, "years_lasted"] == 3).all()
    assert (res.loc[res["success"] == 0, "years_lasted"] < 3).all()
    assert (res.loc[res["success"] == 0, "final_value"] == 0).all()
    failed = res[res["success"] == 0]
    assert len(failed) and len(failed) < len(res), "the 33% rate should run out in some windows, not all"
    assert (failed["depleted_at"] > failed["start"] + pd.offsets.MonthEnd(12)).all()
    assert (failed["depleted_at"] <= failed["end"]).all()


@pytest.mark.parametrize("rule_idx", [0, 2, 3])
def test_rolling_rows_match_single_runs(wd_results, market_cpi, rule_idx):
    ports, sched, rules, res = wd_results
    rule = rules[rule_idx]
    rows = res[(res["variant"] == "lev") & (res["rule"] == repr(rule))]
    picks = [0, len(rows) // 2, -1, int(np.flatnonzero(rows["success"] == 0)[0])]  # includes a run that ran out
    for _, row in rows.iloc[picks].iterrows():
        one = run_single(market_cpi, ports["lev"], row["start"], 4, sched, rule, costs={"DDD": 0.0003})
        s = summarize(one, sched).iloc[0]
        for col in ["final_value", "irr", "success", "years_lasted", "total_withdrawn", "lowest_value"]:
            assert row[col] == pytest.approx(s[col], rel=1e-9, abs=1e-9), col
        dep = one.depleted_step[0]
        assert (pd.isna(row["depleted_at"]) and dep < 0) or row["depleted_at"] == one.dates[dep]


def test_daily_drawdown_with_depleted_runs(wd_results, market_cpi):
    ports, sched, rules, res = wd_results
    row = res[(res["variant"] == "two") & (res["rule"] == "none") & (res["success"] == 0)].iloc[0]
    one = run_single(market_cpi, ports["two"], row["start"], 4, sched, NoRebalance(), costs={"DDD": 0.0003})
    path = daily_path(market_cpi, one)
    assert path["nav"].notna().all() and path["value"].iloc[-1] == 0
    funds = list(ports["two"])
    starts, pos, _ = window_tensor(market_cpi, funds, 48, pd.DatetimeIndex([row["start"]]))
    dd = intramonth_max_drawdown(one, intramonth_growth(market_cpi, funds), pos)
    assert np.isfinite(dd).all()
    assert dd[0] == pytest.approx(max_drawdown(path["nav"].to_numpy()), rel=1e-9)


def test_success_by_rate_matches_rolling(wd_results, market_cpi):
    ports, sched, rules, res = wd_results
    sweep = success_by_rate(market_cpi, ports, rules, 4, sched, [0.05, 0.33, 0.6], costs={"DDD": 0.0003},
                            max_elems=20_000)  # small chunks: several simulations per rule
    at_plan = sweep[sweep["rate"] == 0.33].set_index(["variant", "rule"])["success"]
    expected = res.groupby(["variant", "rule"], sort=False)["success"].mean()
    pd.testing.assert_series_equal(at_plan.sort_index(), expected.sort_index(), check_names=False)
    for _, g in sweep.groupby(["variant", "rule"]):  # higher rates never last more often
        assert g.sort_values("rate")["success"].is_monotonic_decreasing


def test_success_by_rate_needs_withdrawals(market_cpi):
    with pytest.raises(ValueError):
        success_by_rate(market_cpi, {"a": {"AAA": 100}}, [NoRebalance()], 4, SCHED, [0.04])


def test_withdrawal_table_and_percentiles(wd_results):
    _, _, _, res = wd_results
    tab = withdrawal_table(res)
    g = res.groupby(["variant", "rule"], sort=False)
    np.testing.assert_allclose(tab["success"], g["success"].mean())
    assert (tab["failures"] == g["success"].agg(lambda x: (x == 0).sum())).all()
    np.testing.assert_allclose(tab["shortest"], g["years_lasted"].min())
    worst = res.sort_values(["years_lasted", "final_value"]).groupby(["variant", "rule"], sort=False).head(1)
    for _, w in worst.iterrows():
        assert tab.loc[(w["variant"], w["rule"]), "worst_start"] == w["start"]
    pt = percentile_table(res, ["success", "years_lasted", "multiple"])
    assert pt.columns.tolist()[:3] == [("windows", "n"), ("success", "share"), ("years_lasted", "p5")]
    np.testing.assert_allclose(pt[("success", "share")], g["success"].mean())


def test_value_paths(wd_results, market_cpi):
    ports, sched, rules, res = wd_results
    starts, paths = value_paths(market_cpi, ports["two"], BuyOnly(), 4, sched, costs={"DDD": 0.0003})
    rows = res[(res["variant"] == "two") & (res["rule"] == "buy_only")]
    assert list(starts) == list(rows["start"])
    np.testing.assert_allclose(paths.value[:, -1], rows["final_value"])
    assert (paths.depleted == (rows["success"] == 0).to_numpy()).all()


def test_fixed_rate_without_cpi_is_refused(market):
    sched = ContributionSchedule(1_000, 0, 0, withdraw_years=2)
    with pytest.raises(ValueError, match="CPI"):
        run_single(market, {"AAA": 100}, "2001-12-31", 2, sched, NoRebalance())
    pct = ContributionSchedule(1_000, 0, 0, withdraw_years=2, withdraw_strategy="percent_of_value")
    assert run_single(market, {"AAA": 100}, "2001-12-31", 2, pct, NoRebalance()).withdraws
