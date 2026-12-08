"""Offline tests for band, buy_only and hybrid rules (plus an independent cross-check of the engine)."""
import numpy as np
import pandas as pd
import pytest

from bt.engine import ContributionSchedule, simulate
from bt.rules import Band, BuyOnly, Calendar, Hybrid, NoRebalance, StepContext, make_rule, water_fill

SCHED = ContributionSchedule(initial=1_000, monthly=100, yearly_step=10)
TARGETS = np.array([0.4, 0.3, 0.2, 0.1])
CTX = StepContext(step=5)


def random_returns(n_runs=8, n_months=120, k=4, seed=0, vol=0.08):
    rng = np.random.default_rng(seed)
    R = rng.normal(0.007, vol, size=(n_runs, n_months, k))
    R[:, :, -1] = 3 * R[:, :, 0]  # a volatile "3x" fund so drift is large
    return R.clip(-0.9, None)


def random_state(seed, n=200, k=4):
    rng = np.random.default_rng(seed)
    holdings = rng.lognormal(0, 1.5, size=(n, k)) * rng.integers(0, 2, size=(n, k))  # some zeros
    holdings[0] = 0.0  # empty portfolio row
    cash = rng.choice([0.0, 1.0, 100.0, 1e6], size=n)
    targets = rng.dirichlet(np.ones(k))
    return holdings, targets, cash


ALL_RULES = [NoRebalance(), Calendar("quarterly"), Band(0.05), Band(None, 0.25), BuyOnly(), Hybrid(1.5), Hybrid(1.2)]


# ---------------------------------------------------------------------------
# Properties for every rule
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("rule", ALL_RULES, ids=repr)
@pytest.mark.parametrize("seed", range(5))
def test_every_rule_keeps_invariants_in_simulation(rule, seed):
    lev = np.array([1, 1, 1, 3.0])
    res = simulate(random_returns(seed=seed), TARGETS, SCHED, rule, lev, keep_trades=True)  # check=True asserts
    assert np.allclose(res.weights.sum(axis=2), 1.0, atol=1e-12)
    assert (res.holdings >= 0).all()
    c = SCHED.amounts(res.n_months)
    np.testing.assert_allclose(res.trades[:, 1:-1].sum(axis=2), np.broadcast_to(c[1:], (8, res.n_months - 1)), atol=1e-6)


@pytest.mark.parametrize("rule", ALL_RULES, ids=repr)
@pytest.mark.parametrize("seed", range(10))
def test_every_rule_on_random_states(rule, seed):
    h, t, cash = random_state(seed)
    tr = rule.apply(h, t, cash, CTX)
    np.testing.assert_allclose(tr.sum(axis=1), cash, rtol=1e-9, atol=1e-9)
    assert (h + tr >= -1e-9).all()


# ---------------------------------------------------------------------------
# buy_only
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("seed", range(20))
def test_buy_only_never_sells(seed):
    h, t, cash = random_state(seed)
    assert (BuyOnly().apply(h, t, cash, CTX) >= 0).all()
    res = simulate(random_returns(seed=seed), TARGETS, SCHED, BuyOnly(), keep_trades=True)
    assert (res.trades >= 0).all()


def test_buy_only_with_enough_cash_lands_on_target():
    h = np.array([[500.0, 100.0, 0.0, 400.0]])  # total 1000, VERY off target
    cash = np.array([10_000.0])
    after = h + water_fill(h, TARGETS, cash)
    np.testing.assert_allclose(after / after.sum(), [TARGETS])


def test_buy_only_with_limited_cash_fills_most_underweight_first():
    # weights 0.4/0.3/0.2/0.1 targets; fund 2 is the most underweight relative to target
    h = np.array([[400.0, 300.0, 100.0, 100.0]])  # ratios h/t: 1000, 1000, 500, 1000
    tr = water_fill(h, TARGETS, np.array([50.0]))
    np.testing.assert_allclose(tr, [[0, 0, 50, 0]])


def test_buy_only_shares_cash_once_levels_meet():
    h = np.array([[400.0, 300.0, 100.0, 50.0]])  # ratios: 1000, 1000, 500, 500
    # 150 lifts funds 2 and 3 together from ratio 500 to 1000 (100 + 50)
    tr = water_fill(h, TARGETS, np.array([150.0]))
    np.testing.assert_allclose(tr, [[0, 0, 100, 50]])
    # less cash: both rise together in proportion to their targets
    tr = water_fill(h, TARGETS, np.array([30.0]))
    np.testing.assert_allclose(tr, [[0, 0, 20, 10]])


def test_buy_only_zero_cash_and_empty_portfolio():
    h = np.array([[1.0, 2.0, 3.0, 4.0], [0.0, 0.0, 0.0, 0.0]])
    tr = water_fill(h, TARGETS, np.array([0.0, 1000.0]))
    np.testing.assert_allclose(tr[0], 0.0)
    np.testing.assert_allclose(tr[1], 1000 * TARGETS)


def test_buy_only_ignores_zero_target_funds():
    t = np.array([0.5, 0.5, 0.0])
    tr = water_fill(np.array([[10.0, 0.0, 0.0]]), t, np.array([100.0]))
    assert tr[0, 2] == 0.0
    np.testing.assert_allclose(tr, [[45.0, 55.0, 0.0]])


def test_buy_only_lets_leveraged_fund_drift_above_target():
    lev = np.array([1, 1, 1, 3.0])
    none = simulate(random_returns(seed=3), TARGETS, SCHED, Calendar("yearly"), lev)
    buy = simulate(random_returns(seed=3), TARGETS, SCHED, BuyOnly(), lev)
    assert buy.effective_leverage.max() > none.effective_leverage.max()


# ---------------------------------------------------------------------------
# hybrid
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("k", [1.0, 1.2, 1.5, 2.0])
@pytest.mark.parametrize("seed", range(10))
def test_hybrid_sells_only_funds_above_k_times_target(k, seed):
    h, t, cash = random_state(seed)
    tr = Hybrid(k).apply(h, t, cash, CTX)
    total = h.sum(axis=1, keepdims=True)
    w = np.divide(h, total, out=np.zeros_like(h), where=total > 0)
    sold = tr < -1e-9
    assert not (sold & ~(w > k * t)).any()


def test_hybrid_sells_down_to_target_and_reinvests():
    h = np.array([[300.0, 300.0, 200.0, 200.0]])  # fund 3 at 20% vs 10% target (2x)
    tr = Hybrid(1.5).apply(h, TARGETS, np.array([0.0]), CTX)
    after = h + tr
    assert after[0, 3] == pytest.approx(100.0)  # sold to exactly target
    assert tr[0, 3] == pytest.approx(-100.0)
    assert (tr[0, :3] >= 0).all() and tr.sum() == pytest.approx(0.0)
    np.testing.assert_allclose(after, [[400, 300, 200, 100]])  # 100 proceeds went to the underweight fund 0


def test_hybrid_below_threshold_behaves_like_buy_only():
    h = np.array([[300.0, 300.0, 260.0, 140.0]])  # fund 3 at 1.4x target, under k=1.5
    cash = np.array([200.0])
    np.testing.assert_allclose(Hybrid(1.5).apply(h, TARGETS, cash, CTX), BuyOnly().apply(h, TARGETS, cash, CTX))


def test_hybrid_with_infinite_k_equals_buy_only():
    R = random_returns(seed=7)
    a = simulate(R, TARGETS, SCHED, Hybrid(np.inf))
    b = simulate(R, TARGETS, SCHED, BuyOnly())
    np.testing.assert_allclose(a.holdings, b.holdings)


def test_hybrid_caps_leverage_drift_vs_buy_only():
    lev = np.array([1, 1, 1, 3.0])
    R = random_returns(seed=3)
    buy = simulate(R, TARGETS, SCHED, BuyOnly(), lev)
    hyb = simulate(R, TARGETS, SCHED, Hybrid(1.5), lev)
    assert hyb.weights[..., 3].max() <= buy.weights[..., 3].max() + 1e-12


# ---------------------------------------------------------------------------
# band
# ---------------------------------------------------------------------------
def test_band_zero_equals_monthly_calendar():
    R = random_returns(seed=1)
    a = simulate(R, TARGETS, SCHED, Band(abs_band=0.0))
    b = simulate(R, TARGETS, SCHED, Calendar("monthly"))
    np.testing.assert_allclose(a.holdings, b.holdings, atol=1e-6)


def test_huge_band_equals_none():
    R = random_returns(seed=1)
    a = simulate(R, TARGETS, SCHED, Band(abs_band=10.0, rel_band=100.0))
    b = simulate(R, TARGETS, SCHED, NoRebalance())
    np.testing.assert_allclose(a.holdings, b.holdings)


def test_band_triggers_on_abs_and_rel_breaches():
    h = np.array(
        [
            [400.0, 300.0, 200.0, 100.0],  # on target
            [460.0, 240.0, 200.0, 100.0],  # +6pp on fund 0 -> abs breach (5pp)
            [400.0, 300.0, 170.0, 130.0],  # fund 3 +3pp = +30% of its target -> rel breach only
        ]
    )
    assert Band(0.05).breached(h, TARGETS).tolist() == [False, True, False]
    assert Band(None, 0.25).breached(h, TARGETS).tolist() == [False, False, True]
    assert Band(0.05, 0.25).breached(h, TARGETS).tolist() == [False, True, True]
    tr = Band(0.05).apply(h, TARGETS, np.zeros(3), CTX)
    np.testing.assert_allclose((h + tr)[1] / 1000, TARGETS)  # rebalanced
    np.testing.assert_allclose(tr[2], 0.0)  # untouched


def test_band_needs_a_band():
    with pytest.raises(ValueError):
        Band(None, None)


def test_make_rule_new_rules():
    assert repr(make_rule("band", abs_band=0.05)) == "band_abs0.05"
    assert repr(make_rule("buy_only")) == "buy_only"
    assert repr(make_rule("hybrid", k=1.5)) == "hybrid_k1.5"


# ---------------------------------------------------------------------------
# Independent cross-check: yearly-rebalanced 60/40 vs. a plain-Python implementation
# ---------------------------------------------------------------------------
def reference_yearly_rebalanced(returns: pd.DataFrame, weights: dict, sched: ContributionSchedule) -> float:
    """Deliberately naive re-implementation using dicts and a for-loop (no engine code)."""
    n = len(returns)
    amounts = [max(sched.monthly + (t // 12) * sched.yearly_step, 0.0) for t in range(n)]
    h = {f: (sched.initial + amounts[0]) * w for f, w in weights.items()}
    for t in range(1, n + 1):
        row = returns.iloc[t - 1]
        h = {f: v * (1 + row[f]) for f, v in h.items()}
        if t < n:
            total = sum(h.values()) + amounts[t]
            if t % 12 == 0:
                h = {f: total * w for f, w in weights.items()}
            else:
                h = {f: h[f] + amounts[t] * w for f, w in weights.items()}
    return sum(h.values())


def test_engine_matches_independent_60_40_calculation():
    rng = np.random.default_rng(11)
    R = pd.DataFrame(rng.normal(0.008, 0.05, size=(360, 2)), columns=["VOO", "QQQ"])
    expected = reference_yearly_rebalanced(R, {"VOO": 0.6, "QQQ": 0.4}, SCHED)
    res = simulate(R.to_numpy(), np.array([0.6, 0.4]), SCHED, Calendar("yearly"))
    assert res.value[0, -1] == pytest.approx(expected, rel=1e-6)
