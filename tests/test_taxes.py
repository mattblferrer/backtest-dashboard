"""Offline tests for taxes in a taxable account (Phase 13, decisions D26-D28)."""
import dataclasses

import numpy as np
import pandas as pd
import pytest

from bt.data import load_interest, month_end_label, payout_yield
from bt.engine import ContributionSchedule, cost_rates, daily_path, prepare_market, run_single, simulate
from bt.metrics import irr, max_drawdown, summarize
from bt.rolling import TAX_METRICS, percentile_table, run_rolling, success_by_rate, value_paths
from bt.rules import Band, BuyOnly, Calendar, Hybrid, NoRebalance
from bt.tax import FundTaxes, TaxPlan, TaxState, net_gains, tax_plan

SCHED = ContributionSchedule(initial=1_000, monthly=100, yearly_step=10)
LUMP = ContributionSchedule(initial=100_000, monthly=0)
TARGETS = np.array([0.4, 0.3, 0.2, 0.1])
RATES = np.array([0.0005, 0.0005, 0.001, 0.003])
FUNDS = ["a", "b", "c", "d"]
PLAN = TaxPlan(0.15, 0.15, (("a", 0.02), ("b", 0.04), ("c", 0.0), ("d", 0.01)))
NO_DIVIDENDS = TaxPlan(0.15, 0.15, tuple((f, 0.0) for f in FUNDS))
TAX = PLAN.for_funds(FUNDS)
GAINS_ONLY = NO_DIVIDENDS.for_funds(FUNDS)
MARKET_TAX = TaxPlan(0.15, 0.20, (("AAA", 0.03), ("BBB", 0.02), ("DDD", 0.005)))
WEIGHTS = {"AAA": 50, "BBB": 30, "DDD": 20}
ALL_RULES = [NoRebalance(), Calendar("monthly"), Calendar("yearly"), Band(0.05), Band(None, 0.25), BuyOnly(),
             Hybrid(1.5), Hybrid(1.2)]
SELLERS = [Calendar("monthly"), Calendar("yearly"), Band(0.05), Hybrid(1.2)]


def random_returns(n_runs=8, n_months=120, k=4, seed=0, vol=0.06, drift=0.008):
    rng = np.random.default_rng(seed)
    R = rng.normal(drift, vol, size=(n_runs, n_months, k))
    R[:, :, -1] = 3 * R[:, :, 0]  # a volatile "3x" fund so drift (and trading) is large
    return R.clip(-0.9, None)


def random_inflation(n_runs, n_months, seed=1):
    return np.random.default_rng(seed).normal(0.0025, 0.003, size=(n_runs, n_months))


def price_level(pi):
    return np.concatenate([np.ones((pi.shape[0], 1)), np.cumprod(1.0 + pi, axis=1)], axis=1)


def flat(gains_rate, k, short_rate=None):
    """No dividends; gains taxed at `gains_rate` (and `short_rate` when short-term)."""
    return FundTaxes(np.zeros(k), np.zeros(k), gains_rate, short_rate)


def state(gains_rate=0.15, k=1, n_runs=1, n=60, short_rate=None, **kw):
    return TaxState(flat(gains_rate, k, short_rate), n_runs, n, **kw)


def gains(s):
    """Gains realized since the last bill, short- and long-term."""
    return s.realized[0] + s.realized_short[0]


def arr(*x):
    return np.array([x], dtype=float)


# ---------------------------------------------------------------------------
# Tax-deferred reproduces the results exactly
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("rule", ALL_RULES, ids=repr)
@pytest.mark.parametrize("sched", [SCHED, ContributionSchedule(50_000, 100, 0, withdraw_years=4)],
                         ids=["contribute", "withdraw"])
def test_zero_rates_are_bit_identical_to_no_tax(rule, sched):
    """A taxable account taxed at 0% goes through all the bookkeeping and changes nothing."""
    R = random_returns()
    zero = TaxPlan(0.0, 0.0, PLAN.yields).for_funds(FUNDS)
    free = simulate(R, TARGETS, sched, rule, costs=RATES, keep_trades=True)
    same = simulate(R, TARGETS, sched, rule, costs=RATES, keep_trades=True, tax=zero)
    for attr in ["value", "holdings", "nav", "units", "trades", "costs", "sold"]:
        np.testing.assert_array_equal(getattr(same, attr), getattr(free, attr), err_msg=attr)
    assert not free.taxable and same.taxable
    assert (same.taxes == 0).all() and (same.final_tax == 0).all()
    np.testing.assert_array_equal(free.after_tax_value, free.value[:, -1])
    s = summarize(same, sched, free)
    np.testing.assert_array_equal(s["final_after_tax"], s["final_value"])
    np.testing.assert_allclose(s["tax_drag"], 0.0, atol=1e-12)


def test_tax_deferred_settings_mean_no_plan(settings, market):
    assert settings["tax"]["account"] == "tax_deferred"  # the default
    assert tax_plan(settings) is None
    a = run_rolling(market, {"m": WEIGHTS}, [Calendar("yearly")], 3, SCHED)
    b = run_rolling(market, {"m": WEIGHTS}, [Calendar("yearly")], 3, SCHED, tax=tax_plan(settings))
    pd.testing.assert_frame_equal(a, b, check_exact=True)
    assert not set(TAX_METRICS) & set(a.columns)


# ---------------------------------------------------------------------------
# Cost basis and tax bills, by hand
# ---------------------------------------------------------------------------
def test_average_cost_hand_example():
    """Buy $100, double, buy $100 more, sell a third: basis 200 on 300 of value, so a 100 sale realizes 33.33."""
    s = state()
    s.buy(arr(100))
    s.trade(1, arr(200), arr(100))  # worth 200, buy 100 more
    assert s.basis[0, 0] == 200 and gains(s) == 0
    s.trade(1, arr(300), arr(-100))
    assert s.basis[0, 0] == pytest.approx(200 * 2 / 3)
    assert gains(s) == pytest.approx(100 - 200 / 3)
    assert s.bill(12, arr(200)[0])[0] == pytest.approx(0.15 * (100 - 200 / 3))
    assert gains(s) == 0  # billed once
    s.trade(1, arr(200), arr(-200))  # sell the rest
    assert s.basis[0, 0] == 0
    assert gains(s) == pytest.approx(200 - 400 / 3)


def test_trading_costs_count_in_the_basis_and_the_proceeds():
    s = state(cost_rate=np.array([0.01]))
    s.buy(arr(100))
    assert s.basis[0, 0] == 101
    s.trade(1, arr(100), arr(-100))
    assert gains(s) == pytest.approx(99 - 101)


def test_bills_come_only_on_anniversaries():
    s = state()
    s.realized[:] = 100
    for t in range(1, 12):
        assert s.bill(t, arr(1e6)[0])[0] == 0
    assert s.bill(12, arr(1e6)[0])[0] == pytest.approx(15)


def test_losses_carry_forward():
    s = state()
    liquid = arr(1e6)[0]
    s.realized[:] = -100
    assert s.bill(12, liquid)[0] == 0 and s.carryforward[0] == 100
    s.realized[:] = 40
    assert s.bill(24, liquid)[0] == 0 and s.carryforward[0] == 60
    s.realized[:] = 160
    assert s.bill(36, liquid)[0] == pytest.approx(0.15 * 100) and s.carryforward[0] == 0
    assert s.gains_tax[0, 36] == pytest.approx(15) and s.gains_tax.sum() == pytest.approx(15)


def test_a_loss_offsets_the_next_years_gain_in_a_run():
    """One fund loses in year 1 and gains in year 2; a full sale of the drift at each yearly rebalance."""
    R = np.zeros((1, 37, 2))
    R[0, 11] = [-0.5, 0.0]  # just before anniversary 1: A halves, so the rebalance sells B (at no gain)
    R[0, 23] = [0.0, -0.5]  # before anniversary 2: B halves, so A is sold at a gain of 0 on its average cost...
    R[0, 35] = [3.0, 0.0]  # before anniversary 3: A quadruples and is sold at a gain
    res = simulate(R, np.array([0.5, 0.5]), LUMP, Calendar("yearly"), tax=flat(0.15, 2))
    # 50/50 of 100,000. Year 1: 25,000/50,000 -> 37,500 each: B sells 12,500 of cost 12,500. A's basis 62,500.
    # Year 2: 37,500/18,750 -> 28,125 each: A sells 25% of 37,500; basis 62,500 x 25% = 15,625: loss 6,250.
    # Year 3: A 112,500 / B 28,125 -> 70,312.5 each: A sells 42,187.50 (37.5%) with basis 46,875 x 37.5% = 17,578.125.
    assert (res.gains_tax == 0).all()  # the year-3 gain isn't billed before the run ends at month 37
    gain3, loss2 = 42_187.5 - 17_578.125, 6_250
    unrealized = res.value[0, -1] - res.basis[0].sum()
    assert res.final_tax[0] == pytest.approx(0.15 * (unrealized + gain3 - loss2))


def test_liquidation_tax_formula():
    s = state()
    s.buy(arr(100))
    assert s.final_tax(arr(160))[0] == pytest.approx(0.15 * 60)
    s.carryforward[:] = 50
    assert s.final_tax(arr(160))[0] == pytest.approx(0.15 * 10)
    s.carryforward[:] = 80
    assert s.final_tax(arr(160))[0] == 0
    assert s.final_tax(arr(90))[0] == 0  # a loss is never refunded
    s.carryforward[:], s.realized[:] = 0, 30  # gains since the last bill are due too
    assert s.final_tax(arr(160))[0] == pytest.approx(0.15 * 90)
    assert s.final_tax(arr(0))[0] == 0


def test_liquidation_tax_in_a_run_without_sales():
    R = random_returns(drift=0.01)
    res = simulate(R, TARGETS, SCHED, NoRebalance(), tax=TAX)
    unrealized = res.value[:, -1] - res.basis.sum(axis=1)
    assert (unrealized > 0).any()
    np.testing.assert_allclose(res.final_tax, 0.15 * np.maximum(unrealized, 0), rtol=1e-12)
    np.testing.assert_allclose(res.after_tax_value, res.value[:, -1] - res.final_tax)


# ---------------------------------------------------------------------------
# Dividends
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("rule", [NoRebalance(), BuyOnly()], ids=repr)
def test_rules_that_never_sell_pay_only_dividend_tax(rule):
    R = random_returns()
    res = simulate(R, TARGETS, SCHED, rule, tax=TAX, costs=RATES)
    assert (res.gains_tax == 0).all() and (res.dividend_tax[:, 1:] > 0).all() and (res.dividend_tax[:, 0] == 0).all()
    # The run is the untaxed engine on returns less yield x rate / 12 a month (multiplicative)
    drag = np.array([0.02, 0.04, 0.0, 0.01]) * 0.15 / 12
    plain = simulate((1 + R) * (1 - drag) - 1, TARGETS, SCHED, rule, costs=RATES)
    np.testing.assert_allclose(res.value, plain.value, rtol=1e-12)
    # dividend tax = drag x the month's value before it
    pre = res.holdings[:, :-1] * (1 + R)
    np.testing.assert_allclose(res.dividend_tax[:, 1:], pre @ drag, rtol=1e-12)


def test_reinvested_dividends_are_not_taxed_again_as_gains():
    """A fund whose price never moves and only pays dividends has no capital gain."""
    y = 0.06
    total_return = (y / 12) / (1 - y / 12)  # so that the dividend is y/12 of the value at the month's end
    res = simulate(np.full((60, 1), total_return), np.array([1.0]), SCHED, NoRebalance(),
                   tax=TaxPlan(0.15, 0.15, (("x", y),)).for_funds(["x"]))
    assert res.value[0, -1] == pytest.approx(res.basis[0, 0], rel=1e-12)
    assert res.final_tax[0] == pytest.approx(0, abs=1e-9)
    # value = contributions compounded at the after-tax dividend
    after = simulate(np.full((60, 1), total_return * 0.85), np.array([1.0]), SCHED, NoRebalance())
    assert res.value[0, -1] == pytest.approx(after.value[0, -1], rel=1e-12)


def test_basis_is_what_was_put_in_when_nothing_is_sold():
    res = simulate(random_returns(), TARGETS, SCHED, BuyOnly(), tax=GAINS_ONLY, costs=RATES)
    np.testing.assert_allclose(res.basis.sum(axis=1), res.contributed[-1], rtol=1e-12)  # costs included


# ---------------------------------------------------------------------------
# Paying the bill
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("rule", ALL_RULES, ids=repr)
@pytest.mark.parametrize("costs", [None, RATES], ids=["free", "costs"])
@pytest.mark.parametrize("seed", range(3))
def test_invariants_while_contributing(rule, costs, seed):
    R = random_returns(seed=seed)
    res = simulate(R, TARGETS, SCHED, rule, tax=TAX, costs=costs, keep_trades=True)
    assert np.allclose(res.weights.sum(axis=2), 1.0, atol=1e-9)
    assert (res.holdings >= 0).all() and (res.basis >= -1e-9).all()
    due = np.flatnonzero(res.gains_tax.any(axis=0))
    assert (due % 12 == 0).all()
    # each step: value = value before + contribution - capital gains tax - costs
    growth = (1 + R) * (1 - TAX.drag)
    pre = (res.holdings[:, :-1] * growth).sum(axis=2)
    contrib = np.r_[SCHED.amounts(120)[1:], 0.0]
    np.testing.assert_allclose(res.value[:, 1:], pre + contrib - res.gains_tax[:, 1:] - res.costs[:, 1:], rtol=1e-9)
    np.testing.assert_allclose(res.nav[:, 1:], pre / res.units[:, :-1], rtol=1e-12)
    if isinstance(rule, BuyOnly):
        assert (res.trades >= 0).all()


@pytest.mark.parametrize("rule", SELLERS, ids=repr)
def test_selling_rules_pay_gains_tax(rule):
    res = simulate(random_returns(drift=0.015), TARGETS, SCHED, rule, tax=GAINS_ONLY)
    assert (res.gains_tax.sum(axis=1) > 0).all()


def test_bill_beyond_the_contribution_is_raised_by_selling_and_isnt_turnover():
    R = np.zeros((1, 25, 2))
    R[0, 5] = [1.0, 0.0]
    sched = ContributionSchedule(100_000, 100)
    res = simulate(R, np.array([0.5, 0.5]), sched, Band(0.05), tax=flat(0.15, 2), keep_trades=True)
    assert res.gains_tax[0, 12] > 100
    assert res.trades[0, 12].sum() == pytest.approx(100 - res.gains_tax[0, 12])
    assert (res.trades[0, 12] < 0).all()  # pro rata sales (the band isn't breached then)
    assert res.sold[0, 12] == pytest.approx(0, abs=1e-9) and res.sold[0, 6] > 0
    # the sale that raises the cash realizes gains of its own, billed a year later
    assert 0 < res.gains_tax[0, 24] < res.gains_tax[0, 12]


def test_bill_is_capped_and_the_rest_stays_owed():
    """A large gain, then a crash before the bill: the run survives and the unpaid part stays owed."""
    R = np.zeros((1, 30, 2))
    R[0, 0] = [5.0, 0.0]  # a full rebalance realizes a big gain
    R[0, 10] = [-0.97, -0.97]  # then everything crashes
    res = simulate(R, np.array([0.5, 0.5]), LUMP, Calendar("monthly"), tax=flat(0.9, 2))
    assert np.isfinite(res.value).all() and (res.value > 0).all() and np.isfinite(res.nav).all()
    assert (res.after_tax_value >= 0).all()
    assert res.gains_tax[0, 12] == pytest.approx(0.99 * (res.value[0, 12] + res.gains_tax[0, 12]))
    assert res.gains_tax[0, 24] > 0  # more of it a year later


# ---------------------------------------------------------------------------
# An independent reference: shares, prices and average cost per share, in actual dollars
# ---------------------------------------------------------------------------
def reference(R, targets, sched, cost, yields, div_rate, gains_rate, short_rate):
    """Plain-Python monthly rebalancing in a taxable account, with every purchase kept as its own lot.
    Returns (final value, tax paid, final tax, short-term gains realized)."""

    def tax_due(short, long):
        """Bill on net gains, and what carries forward (<= 0 each)."""
        if short < 0 < long or long < 0 < short:
            total = short + long
            short, long = (total, 0.0) if (total > 0) == (short > 0) else (0.0, total)
        return short_rate * max(short, 0) + gains_rate * max(long, 0), min(short, 0.0), min(long, 0.0)

    n, k = R.shape
    contrib = sched.amounts(n)
    price = [1.0] * k
    cash = sched.initial + contrib[0]
    spend = cash / (1 + sum(t * c for t, c in zip(targets, cost)))
    lots = [[[0, spend * t]] for t in targets]  # per fund: [step bought, shares], oldest first
    avg = [1 + c for c in cost]  # average cost per share, costs included
    short = long = paid = short_total = 0.0
    count = lambda i: sum(x for _, x in lots[i])  # noqa: E731
    for t in range(1, n + 1):
        for i in range(k):
            price[i] *= 1 + R[t - 1, i]
            # a dividend of yield / 12 of the value: the price drops by it, and what's left after tax buys shares
            d = price[i] * yields[i] / 12
            held = count(i)
            paid += held * d * div_rate
            price[i] -= d
            bought = held * d * (1 - div_rate) / price[i]
            avg[i] = (avg[i] * held + bought * price[i]) / (held + bought)
            lots[i].append([t, bought])
        if t == n:
            break
        tax = 0.0
        if t % 12 == 0:
            tax, short, long = tax_due(short, long)
            paid += tax
        money = contrib[t] - tax
        value = [count(i) * price[i] for i in range(k)]
        goal = [(sum(value) + money) * w for w in targets]
        sells = [max(v - g, 0) for v, g in zip(value, goal)]
        buys = [max(g - v, 0) for v, g in zip(value, goal)]
        proceeds = sum(s * (1 - c) for s, c in zip(sells, cost))
        need = sum(b * (1 + c) for b, c in zip(buys, cost))
        if money >= 0:
            f = (money + proceeds) / need if need else 1.0
            buys = [b * f for b in buys]
        else:
            g = (need - money) / proceeds
            sells = [s * g for s in sells]
        for i in range(k):
            left = sells[i] / price[i]
            for lot in lots[i]:  # oldest first
                q = min(left, lot[1])
                gain = q * (price[i] * (1 - cost[i]) - avg[i])
                if t - lot[0] >= 12:
                    long += gain
                else:
                    short += gain
                    short_total += gain
                lot[1] -= q
                left -= q
            q = buys[i] / price[i]
            if q:
                avg[i] = (avg[i] * count(i) + q * price[i] * (1 + cost[i])) / (count(i) + q)
                lots[i].append([t, q])
            lots[i] = [x for x in lots[i] if x[1] > 0]
    value = sum(count(i) * price[i] for i in range(k))
    for i in range(k):
        for bought, q in lots[i]:
            gain = q * (price[i] - avg[i])
            if n - bought >= 12:
                long += gain
            else:
                short += gain
    return value, paid, tax_due(short, long)[0], short_total


@pytest.mark.parametrize("sched", [SCHED, LUMP, ContributionSchedule(0, 1_000)], ids=["contribute", "lump", "monthly"])
@pytest.mark.parametrize("n", [18, 120])
@pytest.mark.parametrize("seed", range(4))
def test_matches_independent_lot_by_lot_simulation(sched, seed, n):
    R = random_returns(n_runs=1, n_months=n, seed=seed, vol=0.05, drift=0.01)
    yields = [0.02, 0.04, 0.0, 0.01]
    plan = TaxPlan(0.15, 0.2, tuple(zip(FUNDS, yields)), ordinary_rate=0.4)  # dividends all qualified
    res = simulate(R, TARGETS, sched, Calendar("monthly"), tax=plan.for_funds(FUNDS), costs=RATES)
    value, paid, final, short = reference(R[0], TARGETS, sched, RATES, yields, 0.15, 0.2, 0.4)
    if sched.initial:
        assert abs(short) > 1e-6  # the sample does sell young shares
    assert res.value[0, -1] == pytest.approx(value, rel=1e-9)
    assert res.taxes.sum() == pytest.approx(paid, rel=1e-8)
    assert res.final_tax[0] == pytest.approx(final, rel=1e-8, abs=1e-6)


# ---------------------------------------------------------------------------
# Short-term gains
# ---------------------------------------------------------------------------
def test_oldest_shares_are_sold_first_and_count_as_long_term_after_12_steps():
    s = state(0.1, short_rate=0.2, n=40)
    s.buy(arr(100))
    for t in range(1, 7):
        s.month(t, arr(100))
    s.trade(6, arr(100), arr(100))  # $100 more at step 6; the price is still 1
    for t in range(7, 13):
        s.month(t, arr(400))  # the price doubles
    s.trade(12, arr(400), arr(-300))  # sells the first 100 shares (12 steps old) and 50 of the second
    assert s.realized[0] == pytest.approx(100) and s.realized_short[0] == pytest.approx(50)
    s.trade(12, arr(100), arr(-50))  # the rest is all young
    assert s.realized[0] == pytest.approx(100) and s.realized_short[0] == pytest.approx(75)
    assert s.final_tax(arr(50))[0] == pytest.approx(0.1 * 100 + 0.2 * (75 + 25))
    s.month(18, arr(50))  # step 18: what was bought at step 6 turns long-term
    assert s.final_tax(arr(50))[0] == pytest.approx(0.1 * (100 + 25) + 0.2 * 75)


@pytest.mark.parametrize("held,rate", [(11, 0.4), (12, 0.15)])
def test_long_term_means_12_steps(held, rate):
    s = state(0.15, short_rate=0.4)
    s.buy(arr(100))
    for t in range(1, held + 1):
        s.month(t, arr(200))
    s.trade(held, arr(200), arr(-200))
    assert s.bill(12, arr(1e6)[0])[0] == pytest.approx(rate * 100)


@pytest.mark.parametrize("short,long,expected", [
    (10, 20, (10, 20)), (-10, -20, (-10, -20)),  # same sign: nothing to cancel
    (30, -20, (10, 0)), (10, -20, (0, -10)), (-30, 20, (-10, 0)), (-10, 20, (0, 10)), (0, -5, (0, -5)),
])
def test_net_gains(short, long, expected):
    got = net_gains(np.array([float(short)]), np.array([float(long)]))
    assert (got[0][0], got[1][0]) == expected


def test_short_and_long_losses_carry_forward_separately():
    s = state(0.15, short_rate=0.4)
    liquid = arr(1e6)[0]
    s.realized[:], s.realized_short[:] = 100, -150
    assert s.bill(12, liquid)[0] == 0
    assert s.carryforward_short[0] == 50 and s.carryforward[0] == 0
    s.realized[:], s.realized_short[:] = 200, 80  # the short loss cancels short gains first
    assert s.bill(24, liquid)[0] == pytest.approx(0.4 * 30 + 0.15 * 200)
    s.realized[:] = -70
    s.bill(36, liquid)
    assert s.carryforward[0] == 70 and s.carryforward_short[0] == 0


def test_the_short_rate_only_matters_when_young_shares_are_sold():
    R = random_returns(drift=0.012)
    tax = lambda short: flat(0.15, 4, short)  # noqa: E731
    for rule in [Calendar("monthly"), Band(0.05)]:
        low, high = (simulate(R, TARGETS, LUMP, rule, tax=tax(r)) for r in (0.15, 0.4))
        assert (high.after_tax_value <= low.after_tax_value + 1e-6).all()
        assert (high.gains_tax[:, 12] > low.gains_tax[:, 12] + 1).any()  # the first year's sales are all short-term
    # never sells: only the last year's contributions are short-term when cashing out
    low, high = (simulate(R, TARGETS, SCHED, BuyOnly(), tax=tax(r)) for r in (0.15, 0.4))
    np.testing.assert_array_equal(low.value, high.value)
    lump_low, lump_high = (simulate(R, TARGETS, LUMP, NoRebalance(), tax=tax(r)) for r in (0.15, 0.4))
    np.testing.assert_allclose(lump_low.final_tax, lump_high.final_tax, rtol=1e-12)


# ---------------------------------------------------------------------------
# Bond interest
# ---------------------------------------------------------------------------
def test_ordinary_income_share_sets_the_payout_rate():
    plan = TaxPlan(0.15, 0.15, (("bond", 0.04), ("stock", 0.02), ("mix", 0.03)), ordinary_rate=0.32,
                   ordinary=(("bond", 1.0), ("mix", 0.5)))
    ft = plan.for_funds(["stock", "mix", "bond"])
    np.testing.assert_allclose(ft.drag, [0.02 * 0.15 / 12, 0.03 * 0.235 / 12, 0.04 * 0.32 / 12])
    np.testing.assert_allclose(ft.reinvested * (1 - ft.drag), [0.02 * 0.85 / 12, 0.03 * 0.765 / 12, 0.04 * 0.68 / 12])
    assert ft.short_rate == 0.32
    with pytest.raises(ValueError):
        TaxPlan(0.15, 0.15, (), ordinary=(("x", 1.5),))


def test_payout_yield_ignores_capital_gain_spikes():
    dates = pd.date_range("1990-01-15", periods=48, freq="MS") + pd.Timedelta(days=14)
    paid = pd.Series(0.005, index=dates)
    paid.iloc[24:] = 0.003
    paid.iloc[35] = 0.09  # a December capital-gain distribution
    y = payout_yield(paid)
    assert (y.index == month_end_label(y.index)).all() and y.index.is_unique
    np.testing.assert_allclose(y.iloc[:24], 0.06)
    np.testing.assert_allclose(y.iloc[32:], 0.036)


def test_proxy_payouts_come_before_the_funds_own_and_dont_fill_its_gaps(monkeypatch):
    months = pd.date_range("2000-01-01", periods=60, freq="MS") + pd.Timedelta(days=14)
    own = pd.Series(0.002, index=months[24:]).drop(months[40])  # a month with no payment
    paid = {"payouts_NEW": own, "payouts_OLD": pd.Series(0.005, index=months)}
    monkeypatch.setattr("bt.data.cached", lambda key, fetch, refresh=False: paid[key])
    settings = {"sources": {"NEW": {"type": "yahoo", "ticker": "NEW"}, "OLD": {"type": "yahoo", "ticker": "OLD"}},
                "funds": {"NEW": {"chain": ["NEW", "OLD"]}}, "tax": {"interest_history": ["NEW"]}}
    y = load_interest(settings)["NEW"]
    assert y.index.is_unique and month_end_label(months[40:41])[0] not in y.index
    np.testing.assert_allclose(y[:"2002-06-30"], 0.06)
    np.testing.assert_allclose(y["2002-07-31":], 0.024)


@pytest.fixture
def market_interest(synthetic_universe, synthetic_cpi):
    """The synthetic market with a bond payout history for AAA: 8% falling to 1%, known from Feb 2001."""
    months = pd.date_range("2001-02-28", "2009-11-30", freq="ME")
    interest = pd.DataFrame({"AAA": np.linspace(0.08, 0.01, len(months))}, index=months)
    return prepare_market(synthetic_universe, {"DDD": 3}, synthetic_cpi, inflation_fallback=0.025, interest=interest)


BOND_TAX = TaxPlan(0.15, 0.20, MARKET_TAX.yields, 0.35, (("AAA", 1.0),), interest_history=True)


@pytest.mark.parametrize("day", [None, 28])
def test_yield_table_lines_up_with_each_steps_month(market_interest, day):
    m = market_interest.for_day(day)
    table = m.yield_table(["BBB", "AAA"])
    assert table.shape == (len(m.monthly), 2) and np.isnan(table[:, 0]).all()
    months = m.monthly.index if day is None else m.step_month
    got = pd.Series(table[:, 1], index=months)
    known = market_interest.interest["AAA"]
    np.testing.assert_array_equal(got.loc["2001-02-28":"2009-10-31"], known.loc[:"2009-10-31"])
    assert got.loc[:"2001-01-31"].isna().all()  # before the history: the constant yield
    assert m.yield_table(["BBB"]) is None and m.real().interest is market_interest.interest


def test_interest_history_matches_a_constant_yield_when_it_is_constant(market_interest):
    market_interest.interest = market_interest.interest * 0 + 0.03  # AAA's constant yield in MARKET_TAX
    const = TaxPlan(0.15, 0.20, MARKET_TAX.yields, 0.35, (("AAA", 1.0),))
    a, b = (run_single(market_interest, WEIGHTS, "2004-03-31", 4, SCHED, Hybrid(1.2), tax=t) for t in (BOND_TAX, const))
    np.testing.assert_allclose(a.value, b.value, rtol=1e-12)
    np.testing.assert_allclose(a.final_tax, b.final_tax, rtol=1e-12)


@pytest.mark.parametrize("real", [False, True])
@pytest.mark.parametrize("day", [None, 15])
def test_interest_history_in_rolling_and_single_runs(market_interest, real, day):
    m = market_interest.for_day(day)
    rule = Calendar("quarterly")
    res = run_rolling(m, {"mix": WEIGHTS}, [rule], 3, SCHED, real=real, tax=BOND_TAX)
    for row in [res.iloc[0], res.iloc[-1]]:
        one = run_single(m, WEIGHTS, row.start, 3, SCHED, rule, real=real, tax=BOND_TAX)
        assert row["final_after_tax"] == pytest.approx(one.after_tax_value[0], rel=1e-9)
        path = daily_path(m, one)
        assert row["max_drawdown"] == pytest.approx(max_drawdown(path["nav"].to_numpy()), rel=1e-9)
        assert path["value"].iloc[-1] == pytest.approx(one.value[0, -1], rel=1e-9)
    # dividend tax in the first month: each fund's value times that month's yield x its rate / 12
    i = m.monthly.index.get_loc(one.dates[1])
    R = m.for_mode(real).monthly[one.funds].iloc[i].to_numpy()
    y = np.array([m.yield_table(["AAA"])[i, 0], 0.02, 0.005])
    rate = np.array([0.35, 0.15, 0.15])
    assert one.funds == ["AAA", "BBB", "DDD"]
    assert one.dividend_tax[0, 1] == pytest.approx((one.holdings[0, 0] * (1 + R) * y * rate / 12).sum(), rel=1e-9)


def test_interest_history_in_the_rate_sweep(market_interest):
    """Each (window, rate) run in the sweep gets its own window's yields: yields fall so far over the years
    that whether the money lasts depends on the window."""
    months = market_interest.interest.index
    market_interest.interest = pd.DataFrame({"AAA": np.linspace(0.6, 0.0, len(months))}, index=months)
    tax = TaxPlan(0.15, 0.20, MARKET_TAX.yields, 0.9, (("AAA", 1.0),), interest_history=True)
    sched = ContributionSchedule(50_000, 0, withdraw_years=3, withdraw_rate=0.3)
    args = (market_interest, {"mix": {"AAA": 80, "BBB": 20}}, [Calendar("quarterly")], 3)
    rates = [0.20, 0.25, 0.30, 0.35]
    sweep = success_by_rate(*args, sched, rates, tax=tax).set_index("rate")["success"]
    each = [run_rolling(*args, dataclasses.replace(sched, withdraw_rate=r), tax=tax)["success"].mean() for r in rates]
    assert sum(0 < x < 1 for x in each) >= 2  # the sample has windows on both sides
    np.testing.assert_allclose(sweep[rates], each)


# ---------------------------------------------------------------------------
# Real dollars (D28): tax on nominal gains
# ---------------------------------------------------------------------------
def test_zero_real_gain_still_pays_tax_on_the_nominal_gain():
    pi = np.full(60, 0.003)
    res = simulate(np.zeros((60, 1)), np.array([1.0]), LUMP, NoRebalance(), tax=flat(0.15, 1), inflation=pi, real=True)
    level = 1.003**60
    assert res.value[0, -1] == pytest.approx(100_000)  # no real gain
    assert res.basis[0, 0] == pytest.approx(100_000 / level)
    assert res.final_tax[0] == pytest.approx(0.15 * (100_000 - 100_000 / level))


@pytest.mark.parametrize("rule", ALL_RULES, ids=repr)
@pytest.mark.parametrize("withdraw", [0, 10], ids=["hold", "withdraw"])
def test_real_run_is_the_nominal_run_over_the_price_level(rule, withdraw):
    """Nothing about the actual dollars changes when a lump-sum plan is shown in start-date dollars."""
    R, pi = random_returns(drift=0.006), random_inflation(8, 120)
    sched = ContributionSchedule(100_000, 0, withdraw_years=withdraw, withdraw_rate=0.05)
    P = price_level(pi)
    nominal = simulate(R, TARGETS, sched, rule, tax=TAX, costs=RATES, inflation=pi)
    real = simulate((1 + R) / (1 + pi[..., None]) - 1, TARGETS, sched, rule, tax=TAX, costs=RATES, inflation=pi, real=True)
    np.testing.assert_allclose(real.value, nominal.value / P, rtol=1e-8, atol=1e-6)
    np.testing.assert_allclose(real.dividend_tax, nominal.dividend_tax / P, rtol=1e-8, atol=1e-8)
    np.testing.assert_allclose(real.gains_tax, nominal.gains_tax / P, rtol=1e-7, atol=1e-6)
    np.testing.assert_allclose(real.final_tax, nominal.final_tax / P[:, -1], rtol=1e-7, atol=1e-6)


def test_real_mode_needs_inflation():
    with pytest.raises(ValueError, match="inflation"):
        simulate(random_returns(), TARGETS, SCHED, NoRebalance(), tax=TAX, real=True)


# ---------------------------------------------------------------------------
# Withdrawals
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("rule", ALL_RULES, ids=repr)
@pytest.mark.parametrize("costs", [None, RATES], ids=["free", "costs"])
def test_withdrawals_realize_gains_and_are_still_paid_in_full(rule, costs):
    R = random_returns(drift=0.012)
    sched = ContributionSchedule(100_000, 0, withdraw_years=10, withdraw_rate=0.04)
    taxed = simulate(R, TARGETS, sched, rule, tax=GAINS_ONLY, costs=costs)
    free = simulate(R, TARGETS, sched, rule, costs=costs)
    assert (taxed.gains_tax.sum(axis=1) > 0).all()
    ok = ~taxed.depleted
    assert ok.any()
    np.testing.assert_allclose(taxed.withdrawn[ok], free.withdrawn[ok], rtol=1e-9)  # fixed_rate from a lump sum
    pre = (taxed.holdings[:, :-1] * (1 + R)).sum(axis=2)
    np.testing.assert_allclose(taxed.value[ok, 1:], (pre - taxed.withdrawn[:, 1:] - taxed.gains_tax[:, 1:]
                                                     - taxed.costs[:, 1:])[ok], rtol=1e-9)


def test_taxes_can_make_a_plan_run_out_sooner():
    R = random_returns(n_runs=40, n_months=240, drift=0.006, vol=0.04)
    sched = ContributionSchedule(100_000, 0, withdraw_years=20, withdraw_rate=0.09)
    taxed = simulate(R, TARGETS, sched, Calendar("yearly"), tax=TAX)
    free = simulate(R, TARGETS, sched, Calendar("yearly"))
    assert taxed.depleted.sum() >= free.depleted.sum() > 0
    both = taxed.depleted & free.depleted
    assert (taxed.depleted_step[both] <= free.depleted_step[both]).all()
    assert (taxed.depleted_step[both] < free.depleted_step[both]).any()
    out = taxed.depleted
    assert (taxed.value[out, -1] == 0).all() and (taxed.final_tax[out] == 0).all()
    t = taxed.depleted_step[out]
    assert (taxed.taxes[out, -1] == 0)[t < 240].all()  # nothing left to tax


def test_the_tax_bill_is_paid_before_the_last_withdrawal():
    """$10,000 left, $8,000 withdrawal due and a $4,400 tax bill: the tax is paid and the rest is withdrawn."""
    R = np.zeros((1, 24, 2))
    R[0, 0] = [1.0, 0.0]  # 46,000 of 92,000 doubles, so a third of every sale is gain
    R[0, 11] = [-0.8, -0.8]
    sched = ContributionSchedule(100_000, 0, withdraw_years=2, withdraw_rate=0.96)  # 8,000 a month
    res = simulate(R, np.array([0.5, 0.5]), sched, NoRebalance(), tax=flat(0.15, 2))
    assert res.value[0, 11] == pytest.approx(50_000)  # 138,000 - 11 x 8,000
    assert res.gains_tax[0, 12] == pytest.approx(0.15 * 88_000 / 3)
    assert res.withdrawn[0, 12] == pytest.approx(10_000 - 0.15 * 88_000 / 3)
    assert res.depleted_step[0] == 12 and (res.value[0, 12:] == 0).all() and res.final_tax[0] == 0


# ---------------------------------------------------------------------------
# Rolling runs, daily paths, summaries
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("rule", [NoRebalance(), Calendar("quarterly"), Band(0.05), BuyOnly(), Hybrid(1.5)], ids=repr)
@pytest.mark.parametrize("real", [False, True])
@pytest.mark.parametrize("day", [None, 15])
def test_rolling_matches_single_runs(market_cpi, rule, real, day):
    m = market_cpi.for_day(day)
    costs = {"AAA": 0.0005, "BBB": 0.001, "DDD": 0.003}
    res = run_rolling(m, {"mix": WEIGHTS}, [rule], 3, SCHED, real=real, costs=costs, tax=MARKET_TAX)
    for row in [res.iloc[0], res.iloc[len(res) // 2], res.iloc[-1]]:
        kw = dict(real=real, costs=costs)
        one = run_single(m, WEIGHTS, row.start, 3, SCHED, rule, tax=MARKET_TAX, **kw)
        free = run_single(m, WEIGHTS, row.start, 3, SCHED, rule, **kw)
        s = summarize(one, SCHED, free).iloc[0]
        for col in ["final_value", "irr", "taxes_paid", "dividend_tax", "gains_tax", *TAX_METRICS]:
            assert row[col] == pytest.approx(s[col], rel=1e-9, abs=1e-9), col
        nav = daily_path(m, one)["nav"]
        assert row["max_drawdown"] == pytest.approx(max_drawdown(nav.to_numpy()), rel=1e-9)
        np.testing.assert_allclose(nav.loc[one.dates[1:][one.dates[1:].isin(nav.index)]],
                                   one.nav[0, 1:][one.dates[1:].isin(nav.index)], rtol=1e-9)


def test_daily_path_ends_on_the_engines_value(market_cpi):
    for day in [None, 10]:
        m = market_cpi.for_day(day)
        one = run_single(m, WEIGHTS, "2004-03-31", 4, SCHED, Hybrid(1.5), tax=MARKET_TAX)
        assert daily_path(m, one)["value"].iloc[-1] == pytest.approx(one.value[0, -1], rel=1e-9)


def test_single_fund_rules_agree(market):
    res = run_rolling(market, {"one": {"AAA": 100}}, [NoRebalance(), Calendar("monthly"), BuyOnly()], 3, SCHED,
                      tax=MARKET_TAX)
    single = [run_single(market, {"AAA": 100}, res["start"].iloc[0], 3, SCHED, r, tax=MARKET_TAX)
              for r in [NoRebalance(), Calendar("monthly"), BuyOnly()]]
    for s in single:
        assert s.after_tax_value[0] == pytest.approx(res["final_after_tax"].iloc[0], rel=1e-9)
        assert s.gains_tax.sum() == pytest.approx(0, abs=1e-6)


def test_summary_columns():
    R = random_returns()
    sched = SCHED
    res = simulate(R, TARGETS, sched, Calendar("yearly"), tax=TAX)
    free = simulate(R, TARGETS, sched, Calendar("yearly"))
    s = summarize(res, sched, free)
    np.testing.assert_allclose(s["taxes_paid"], s["dividend_tax"] + s["gains_tax"])
    np.testing.assert_allclose(s["final_after_tax"], s["final_value"] - s["final_tax"])
    np.testing.assert_allclose(s["multiple_after_tax"], s["final_after_tax"] / s["contributed"])
    np.testing.assert_allclose(s["irr_after_tax"], irr(sched.cashflows(res.after_tax_value, 120)), rtol=1e-9)
    np.testing.assert_allclose(s["tax_drag"], summarize(free, sched)["irr"] - s["irr_after_tax"], atol=1e-12)
    assert (s["irr_after_tax"] <= s["irr"] + 1e-12).all()
    assert "tax_drag" not in summarize(res, sched)  # needs the untaxed run
    assert not {"taxes_paid", "final_after_tax"} & set(summarize(free, sched).columns)
    frame = res.frame(2)
    assert frame["taxes_paid"].iloc[-1] == pytest.approx(s["taxes_paid"].iloc[2])
    assert "taxes_paid" not in free.frame(2)


def test_percentiles_sweep_and_paths_take_taxes(market_cpi):
    sched = ContributionSchedule(50_000, 0, withdraw_years=3, withdraw_rate=0.3)
    rules = [NoRebalance(), Calendar("quarterly")]
    res = run_rolling(market_cpi, {"mix": WEIGHTS}, rules, 3, sched, tax=MARKET_TAX)
    tab = percentile_table(res, TAX_METRICS, (5, 50, 95))
    assert tab[("tax_drag", "p50")].notna().all()
    sweep = success_by_rate(market_cpi, {"mix": WEIGHTS}, rules, 3, sched, [0.1, 0.3, 0.35], tax=MARKET_TAX)
    for rule in rules:
        got = sweep[(sweep["rule"] == repr(rule)) & (sweep["rate"] == 0.3)]["success"].iloc[0]
        assert got == pytest.approx(res[res["rule"] == repr(rule)]["success"].mean())
    _, paths = value_paths(market_cpi, WEIGHTS, rules[1], 3, sched, tax=MARKET_TAX)
    np.testing.assert_allclose(paths.after_tax_value, res[res["rule"] == repr(rules[1])]["final_after_tax"], rtol=1e-12)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
def test_tax_plan_from_settings(settings):
    plan = tax_plan(settings, account="taxable")
    table = dict(plan.yields)
    assert set(table) == set(settings["funds"])
    assert set(settings["funds"]) <= set(settings["tax"]["dividend_yield"])  # every fund is listed
    assert plan.dividend_rate == settings["tax"]["dividend_rate"] and plan.gains_rate == settings["tax"]["capital_gains_rate"]
    assert all(0 <= y < 0.1 for y in table.values())
    assert hash(plan)  # usable in a cache key
    assert plan.ordinary_rate == settings["tax"]["ordinary_rate"]
    shares = dict(plan.ordinary)
    bonds = [f for f, spec in settings["funds"].items() if spec["category"] == "Bonds"]
    assert all(shares[f] == 1 for f in bonds) and shares["VOO"] == 0
    assert set(settings["tax"]["interest_history"]) == set(bonds)
    assert plan.interest_history and not tax_plan(settings, ["VOO", "QQQ"], account="taxable").interest_history


def test_tax_plan_overrides_default_and_errors(settings):
    plan = tax_plan(settings, ["VOO", "NEWFUND"], account="taxable", dividend_rate=0.3, gains_rate=0.2,
                    yields={"VOO": 0.05})
    default = settings["tax"]["dividend_yield"]["default"]
    assert plan == TaxPlan(0.3, 0.2, (("VOO", 0.05), ("NEWFUND", default)), settings["tax"]["ordinary_rate"],
                           (("VOO", 0.0), ("NEWFUND", 0.0)))
    ft = plan.for_funds(["VOO"])
    assert ft.drag[0] == pytest.approx(0.05 * 0.3 / 12)
    with pytest.raises(ValueError):
        tax_plan(settings, account="roth")
    with pytest.raises(ValueError):
        plan.for_funds(["QQQ"])
    with pytest.raises(ValueError):
        TaxPlan(1.0, 0.1)
    with pytest.raises(ValueError):
        TaxPlan(0.1, -0.1)
    with pytest.raises(ValueError):
        simulate(random_returns(), TARGETS, SCHED, NoRebalance(), tax=plan.for_funds(["VOO"]))
    assert cost_rates(settings)  # costs are configured separately
