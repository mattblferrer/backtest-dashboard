"""Offline tests for trading costs and bid/ask spreads (Phase 10, decisions D19 and D20)."""
import numpy as np
import pandas as pd
import pytest

from bt.engine import ContributionSchedule, apply_costs, cost_rates, run_single, simulate
from bt.metrics import summarize
from bt.rolling import run_rolling
from bt.rules import Band, BuyOnly, Calendar, Hybrid, NoRebalance, StepContext

SCHED = ContributionSchedule(initial=1_000, monthly=100, yearly_step=10)
TARGETS = np.array([0.4, 0.3, 0.2, 0.1])
RATES = np.array([0.0005, 0.0005, 0.001, 0.003])  # 5, 5, 10, 30 bp per dollar traded
ALL_RULES = [NoRebalance(), Calendar("monthly"), Calendar("yearly"), Band(0.05), Band(None, 0.25), BuyOnly(),
             Hybrid(1.5), Hybrid(1.2)]


def random_returns(n_runs=8, n_months=120, k=4, seed=0, vol=0.08):
    rng = np.random.default_rng(seed)
    R = rng.normal(0.007, vol, size=(n_runs, n_months, k))
    R[:, :, -1] = 3 * R[:, :, 0]  # a volatile "3x" fund so drift (and trading) is large
    return R.clip(-0.9, None)


# ---------------------------------------------------------------------------
# Costs off reproduces the cost-free engine exactly
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("rule", ALL_RULES, ids=repr)
def test_zero_costs_are_bit_identical(rule):
    R = random_returns()
    free = simulate(R, TARGETS, SCHED, rule, keep_trades=True)
    zero = simulate(R, TARGETS, SCHED, rule, keep_trades=True, costs=np.zeros(4))
    for attr in ["value", "holdings", "nav", "units", "effective_leverage", "trades", "costs", "sold"]:
        np.testing.assert_array_equal(getattr(zero, attr), getattr(free, attr), err_msg=attr)
    assert (free.costs == 0).all()


def test_zero_costs_rolling_and_single_are_identical(market):
    ports = {"lev": {"AAA": 50, "BBB": 30, "DDD": 20}}
    rules = [NoRebalance(), Calendar("quarterly"), BuyOnly(), Hybrid(1.5)]
    free = run_rolling(market, ports, rules, 3, SCHED)
    zero = run_rolling(market, ports, rules, 3, SCHED, costs={"AAA": 0.0, "BBB": 0.0, "DDD": 0.0})
    pd.testing.assert_frame_equal(free, zero, check_exact=True)
    start = free["start"].iloc[5]
    a = run_single(market, ports["lev"], start, 3, SCHED, Calendar("quarterly"))
    b = run_single(market, ports["lev"], start, 3, SCHED, Calendar("quarterly"), costs={"AAA": 0.0})
    np.testing.assert_array_equal(a.value, b.value)
    np.testing.assert_array_equal(a.nav, b.nav)


# ---------------------------------------------------------------------------
# Hand-checked examples
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("c", [0.0001, 0.0005, 0.003])
def test_none_invests_cash_over_one_plus_c(c):
    """With flat prices and one spread c, every dollar in buys 1 / (1 + c) dollars of funds."""
    R = np.zeros((36, 4))
    res = simulate(R, TARGETS, SCHED, NoRebalance(), costs=np.full(4, c))
    contrib = SCHED.amounts(36)
    np.testing.assert_allclose(res.holdings[0, 0], (SCHED.initial + contrib[0]) * TARGETS / (1 + c), rtol=1e-14)
    added = np.diff(res.holdings[0, :-1], axis=0)  # steps 1..n-1
    np.testing.assert_allclose(added, contrib[1:, None] * TARGETS[None, :] / (1 + c), rtol=1e-12)
    np.testing.assert_allclose(res.value[0, -1], res.contributed[-1] / (1 + c), rtol=1e-12)
    np.testing.assert_allclose(res.total_costs[0], res.contributed[-1] * c / (1 + c), rtol=1e-12)


def test_hand_checked_rebalance():
    """Holdings 600/400, target 50/50, $100 in, full rebalance, costs 1% and 2%.

    Free trades: total 1,100 -> 550 each, so sell 50 of A and buy 150 of B.
    The sale nets 49.50, so 149.50 is available; B's buy costs 1.02 per dollar,
    so 149.50 / 1.02 = 146.5686 is bought. Costs = 0.50 + 2% x 146.5686 = 3.4314.
    """
    h = np.array([[600.0, 400.0]])
    cash = np.array([100.0])
    tr = Calendar("monthly").apply(h, np.array([0.5, 0.5]), cash, StepContext(step=1))
    np.testing.assert_allclose(tr, [[-50.0, 150.0]])
    rate = np.array([0.01, 0.02])
    executed, paid = apply_costs(tr, cash, rate)
    np.testing.assert_allclose(executed, [[-50.0, 149.5 / 1.02]], rtol=1e-14)
    assert paid[0] == pytest.approx(0.5 + 0.02 * 149.5 / 1.02, rel=1e-14)
    assert paid[0] == pytest.approx((rate * np.abs(executed[0])).sum(), rel=1e-14)
    assert executed.sum() == pytest.approx(100.0 - paid[0], rel=1e-14)


@pytest.mark.parametrize("seed", range(10))
def test_apply_costs_properties_on_random_states(seed):
    rng = np.random.default_rng(seed)
    n, k = 300, 5
    h = rng.lognormal(0, 1.5, size=(n, k)) * rng.integers(0, 2, size=(n, k))
    cash = rng.choice([0.0, 1.0, 100.0, 1e6], size=n)
    t = rng.dirichlet(np.ones(k))
    rate = rng.uniform(0, 0.01, size=k)
    for rule in ALL_RULES:
        tr = rule.apply(h, t, cash, StepContext(step=12))
        executed, paid = apply_costs(tr, cash, rate)
        np.testing.assert_allclose(paid, (np.abs(executed) * rate).sum(axis=1), rtol=1e-12, atol=1e-12)
        np.testing.assert_allclose(executed.sum(axis=1), cash - paid, rtol=1e-12, atol=1e-9)
        assert (np.sign(executed) * np.sign(tr) >= 0).all(), rule  # no trade changes direction
        assert (executed >= np.minimum(tr, 0) - 1e-12).all() and (executed <= np.maximum(tr, 0) + 1e-12).all()
        assert (h + executed >= -1e-9).all()
        assert (paid >= 0).all()


# ---------------------------------------------------------------------------
# Engine invariants with costs on
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("rule", ALL_RULES, ids=repr)
@pytest.mark.parametrize("seed", range(4))
def test_invariants_with_costs(rule, seed):
    R = random_returns(seed=seed)
    lev = np.array([1, 1, -1, 3.0])
    res = simulate(R, TARGETS, SCHED, rule, lev, keep_trades=True, costs=RATES)  # check=True asserts too
    assert np.allclose(res.weights.sum(axis=2), 1.0, atol=1e-12)
    assert (res.holdings >= 0).all()
    np.testing.assert_allclose(res.costs, (np.abs(res.trades) * RATES).sum(axis=2), rtol=1e-12, atol=1e-12)
    # each step: value after trades = value before + contribution - costs
    pre = (res.holdings[:, :-1] * (1 + R)).sum(axis=2)
    contrib = np.r_[SCHED.amounts(res.n_months)[1:], 0.0]
    np.testing.assert_allclose(res.value[:, 1:], pre + contrib - res.costs[:, 1:], rtol=1e-12)
    assert res.value[0, 0] == pytest.approx(1_100 - res.costs[0, 0])
    assert (res.costs[:, -1] == 0).all()  # the final month-end is valuation only


@pytest.mark.parametrize("seed", range(5))
def test_buy_only_never_sells_with_costs(seed):
    res = simulate(random_returns(seed=seed), TARGETS, SCHED, BuyOnly(), keep_trades=True, costs=RATES)
    assert (res.trades >= 0).all()
    assert (res.sold == 0).all() and (res.turnover == 0).all()


@pytest.mark.parametrize("k", [1.2, 1.5])
@pytest.mark.parametrize("seed", range(5))
def test_hybrid_sells_only_above_k_times_target_with_costs(k, seed):
    R = random_returns(seed=seed)
    res = simulate(R, TARGETS, SCHED, Hybrid(k), keep_trades=True, costs=RATES)
    pre = res.holdings[:, :-1] * (1 + R)  # holdings after each month's move, before trading
    w_pre = pre / pre.sum(axis=2, keepdims=True)
    sells = res.trades[:, 1:] < 0
    assert sells.any()
    assert (w_pre[sells] > (k * np.broadcast_to(TARGETS, w_pre.shape))[sells]).all()


def test_costs_lower_value_and_nav():
    R = random_returns()
    free = simulate(R, TARGETS, SCHED, Calendar("quarterly"))
    paid = simulate(R, TARGETS, SCHED, Calendar("quarterly"), costs=RATES)
    assert (paid.value[:, 1:] < free.value[:, 1:]).all()
    assert (paid.nav[:, 1:] < free.nav[:, 1:]).all()
    np.testing.assert_array_equal(paid.contributed, free.contributed)  # costs aren't an investor cash flow


def test_monthly_calendar_pays_more_than_buy_only():
    R = random_returns(vol=0.12)
    cal = simulate(R, TARGETS, SCHED, Calendar("monthly"), costs=RATES)
    buy = simulate(R, TARGETS, SCHED, BuyOnly(), costs=RATES)
    assert (cal.total_costs > buy.total_costs).all()
    assert (cal.turnover > 0).all()


def test_summary_columns():
    R = random_returns(n_runs=3)
    res = simulate(R, TARGETS, SCHED, Calendar("yearly"), costs=RATES)
    s = summarize(res, SCHED)
    np.testing.assert_allclose(s["costs_paid"], res.costs.sum(axis=1))
    np.testing.assert_allclose(s["cost_share"], res.costs.sum(axis=1) / res.value[:, -1])
    years = res.n_months / 12
    np.testing.assert_allclose(s["turnover"], res.sold.sum(axis=1) / years / res.value.mean(axis=1))
    frame = res.frame(1)
    assert frame["costs_paid"].iloc[-1] == pytest.approx(s["costs_paid"].iloc[1])
    assert frame["costs_paid"].is_monotonic_increasing


def test_rejects_bad_costs():
    R = random_returns(n_runs=1)
    for bad in [np.array([0.001, 0.001]), np.array([-0.001, 0, 0, 0]), np.array([1.0, 0, 0, 0])]:
        with pytest.raises(ValueError):
            simulate(R, TARGETS, SCHED, NoRebalance(), costs=bad)


# ---------------------------------------------------------------------------
# Rolling with costs
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("rule", [NoRebalance(), Calendar("monthly"), BuyOnly(), Hybrid(1.5)], ids=repr)
def test_rolling_matches_single_runs_with_costs(market, rule):
    weights = {"AAA": 50, "BBB": 30, "DDD": 20}
    costs = {"AAA": 0.0005, "BBB": 0.001, "DDD": 0.003}
    res = run_rolling(market, {"lev": weights}, [rule], 3, SCHED, costs=costs)
    for row in [res.iloc[0], res.iloc[len(res) // 2], res.iloc[-1]]:
        single = run_single(market, weights, row.start, 3, SCHED, rule, costs=costs)
        s = summarize(single, SCHED).iloc[0]
        for col in ["final_value", "multiple", "irr", "twr_cagr", "costs_paid", "cost_share", "turnover"]:
            assert row[col] == pytest.approx(s[col], rel=1e-10), col


def test_single_fund_rules_agree_with_costs(market):
    res = run_rolling(market, {"one": {"AAA": 100}}, [NoRebalance(), Calendar("monthly"), BuyOnly()], 3, SCHED,
                      costs={"AAA": 0.001})
    by_rule = [g["final_value"].to_numpy() for _, g in res.groupby("rule")]
    for v in by_rule[1:]:
        np.testing.assert_array_equal(v, by_rule[0])


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
def test_cost_rates_from_settings(settings):
    rates = cost_rates(settings)
    assert set(rates) == set(settings["funds"])
    table = settings["costs"]["half_spread_bps"]
    commission = settings["costs"]["commission_bps"]
    for fund, r in rates.items():
        assert r == pytest.approx((commission + table.get(fund, table["default"])) / 1e4)
        assert 0 <= r < 0.01
    assert rates["VOO"] < rates["TQQQ"]


def test_cost_rates_overrides_and_default(settings):
    rates = cost_rates(settings, ["VOO", "NEWFUND"], commission_bps=2, half_spread_bps={"VOO": 1})
    assert rates["VOO"] == pytest.approx(3e-4)
    assert rates["NEWFUND"] == pytest.approx((2 + settings["costs"]["half_spread_bps"]["default"]) / 1e4)


def test_every_fund_has_a_listed_half_spread(settings):
    assert set(settings["funds"]) <= set(settings["costs"]["half_spread_bps"])
