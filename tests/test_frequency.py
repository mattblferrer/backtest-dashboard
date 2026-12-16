"""Twice-a-month, weekly and daily contributions (Phase 15, decisions D32-D37). Offline, synthetic data."""
import datetime as dt

import numpy as np
import pandas as pd
import pytest

from bt.data import price_to_returns, splice
from bt.deposits import FREQUENCIES, deposit_table, span_days
from bt.engine import (ContributionSchedule, cost_vector, daily_path, intramonth_growth, prepare_market,
                       run_deposits, run_single, simulate)
from bt.metrics import irr, max_drawdown, summarize
from bt.montecarlo import Sampling, gather, montecarlo_paths, run_montecarlo
from bt.rolling import RollingTimings, run_batch, run_rolling, success_by_rate, value_paths
from bt.rules import Band, BuyOnly, Calendar, Hybrid, NoRebalance, water_fill, water_fill_columns
from bt.tax import TaxPlan

WEIGHTS = {"AAA": 50, "BBB": 30, "DDD": 20}
FUNDS = list(WEIGHTS)
RULES = [NoRebalance(), Calendar("quarterly"), Band(0.05), BuyOnly(), Hybrid(1.2)]
MORE = [f for f in FREQUENCIES if f != "monthly"]
COSTS = {"AAA": 0.0005, "BBB": 0.001, "DDD": 0.003}
TAX = TaxPlan(0.15, 0.20, (("AAA", 0.03), ("BBB", 0.02), ("DDD", 0.005)), 0.35, (("AAA", 1.0), ("BBB", 0.0), ("DDD", 0.5)))


def plan(freq, **kw) -> ContributionSchedule:
    return ContributionSchedule(1_000, 300, 10, frequency=freq, **kw)


def wd(freq, strategy="fixed_rate", rate=0.06, years=2) -> ContributionSchedule:
    return plan(freq, withdraw_years=years, withdraw_strategy=strategy, withdraw_rate=rate)


# ---------------------------------------------------------------------------
# An independent reference: one run, day by day, in plain Python and actual dollars
# ---------------------------------------------------------------------------
def arrival_days(cal, prev, step, freq, day):
    """The contribution days after `prev`, up to and including `step`. cal: every trading day."""
    inside = [d for d in cal if prev < d <= step]
    if freq == "daily":
        return inside
    if freq == "weekly":
        nxt = dict(zip(cal, cal[1:]))
        return [d for d in inside if nxt.get(d, d).isocalendar()[:2] != d.isocalendar()[:2]] or [step]
    if freq == "monthly":
        return [step]
    first = step.replace(day=1)
    if day == 28 and step.day < 28:  # a February step that slipped into March
        first = (first - dt.timedelta(days=1)).replace(day=1)
    before = (first - dt.timedelta(days=1)).replace(day=1)
    if day is None:
        want = first.replace(day=15)
    elif day <= 13:
        want = before.replace(day=day + 15)
    elif day >= 16:
        want = first.replace(day=day - 15)
    else:
        return [max(d for d in cal if d < first), step]
    return sorted({min(d for d in cal if d >= want), step})


def fill(h, targets, cash):
    """Water-fill by bisection on the level (cash > 0 buys, cash < 0 sells)."""
    def placed(level):
        gaps = [level * t - x for x, t in zip(h, targets)]
        return [max(g, 0.0) if cash >= 0 else min(g, 0.0) for g in gaps]
    lo, hi = 0.0, 1e9
    for _ in range(200):
        mid = (lo + hi) / 2
        lo, hi = (lo, mid) if sum(placed(mid)) > cash else (mid, hi)
    return placed((lo + hi) / 2)


def step_trades(rule, h, targets, cash, t):
    total = sum(h)
    w = [x / total for x in h]
    if rule.name.startswith("hybrid"):
        sells = [max(x - total * g, 0.0) if a > rule.k * g else 0.0 for x, a, g in zip(h, w, targets)]
        left = [x - s for x, s in zip(h, sells)]
        return [b - s for b, s in zip(fill(left, targets, cash + sum(sells)), sells)]
    if rule.name == "buy_only":
        return fill(h, targets, cash)
    due = (rule.name == "calendar_quarterly" and t % 3 == 0) or (
        rule.name.startswith("band") and max(abs(a - g) for a, g in zip(w, targets)) > rule.abs_band)
    if due:
        return [(total + cash) * g - x for g, x in zip(targets, h)]
    return [cash * (g if cash >= 0 else a) for g, a in zip(targets, w)]


def settle(short, long):
    if short * long < 0:
        net = short + long
        short, long = (net, 0.0) if net * short > 0 else (0.0, net)
    return TAX.ordinary_rate * max(short, 0) + TAX.gains_rate * max(long, 0), min(short, 0.0), min(long, 0.0)


def reference(market, start, years, sched, rule, *, costs=None, tax=None, real=False):
    """Simulate in actual dollars (constant-purchasing-power contributions if `real`), keeping every purchase
    as its own lot [step, value]. Returns final value, NAV, tax paid, final tax, drawdown and daily flows."""
    n = int(years * 12)
    cal = [d.date() for d in market._base.daily.index] if market._base else [d.date() for d in market.daily.index]
    if market._base:
        cal = [d.date() for d in market._base._daily_all.index]
    steps = [d.date() for d in market.monthly.index]
    if market.step_day is None:  # labelled by calendar month-end: use the last trading day
        steps = [max((d for d in cal if d <= s), default=s) for s in steps]
    at = market.monthly.index.get_loc(market.step_label([start])[0])
    targets = [WEIGHTS[f] / 100 for f in FUNDS]
    c = [(costs or {}).get(f, 0.0) for f in FUNDS]
    k = len(FUNDS)
    table = market.daily[FUNDS].fillna(0.0)
    r = {d.date(): row for d, row in zip(table.index, table.to_numpy().tolist())}
    amounts, s = sched.amounts(n), sched.withdraw_start(n)
    yields, share = dict(TAX.yields), dict(TAX.ordinary)
    rate = [TAX.dividend_rate * (1 - share[f]) + TAX.ordinary_rate * share[f] for f in FUNDS]
    drag = [yields[f] / 12 * q if tax else 0.0 for f, q in zip(FUNDS, rate)]
    net = [yields[f] / 12 * (1 - q) / (1 - d) if tax else 0.0 for f, q, d in zip(FUNDS, rate, drag)]

    lots, basis = [[] for _ in FUNDS], [0.0] * k
    short = long = paid = withdrawn = cost_paid = base = 0.0
    units, flows = 0.0, []
    held = lambda: [sum(v for _, v in x) for x in lots]  # noqa: E731
    level, anniversary = 1.0, 1.0  # consumer prices

    def buy(i, dollars, t):
        nonlocal cost_paid
        lots[i].append([t, dollars])
        basis[i] += dollars * (1 + c[i])
        cost_paid += dollars * c[i]

    def invest(trades, cash, t):
        need = sum(b * (1 + q) for b, q in zip(trades, c))
        for i, b in enumerate(trades):
            if b > 0:
                buy(i, b * cash / need, t)

    first = sched.initial + amounts[0]
    invest([first * g for g in targets], first, 0)
    units, flows = first, [(0.0, -first)]
    peak, worst = 1.0, 0.0
    for t in range(1, n + 1):
        prev, step = steps[at + t - 1], steps[at + t]
        days = [d for d in cal if prev < d <= step]
        arrivals = arrival_days(cal, prev, step, sched.frequency, market.step_day) if t < s and t < n else []
        pi = float(market.inflation.iloc[at + t]) if market.inflation is not None else 0.0
        begin, waited = level, {}
        for j, d in enumerate(days):
            done = (j + 1) / len(days)
            for i in range(k):
                for lot in lots[i]:
                    lot[1] *= (1 + r[d][i]) * (1 - drag[i]) ** (1 / len(days))
                for key in waited:
                    if key[0] == i:
                        waited[key][1] *= (1 + r[d][i]) * (1 - drag[i]) ** (1 / len(days))
            if market.daily_inflation is None:
                level = begin * (1 + pi) ** done
            else:  # a contribution day: each calendar month's own rate
                level *= 1 + market.daily_inflation[pd.Timestamp(d)]
            v = sum(held())
            nav = v / units / (level if real else 1.0)
            peak = max(peak, nav)
            worst = min(worst, nav / peak - 1)
            if d in arrivals and d != step:
                cash = amounts[t] / len(arrivals) * (level if real else 1.0)
                spread = rule.name in ("buy_only",) or rule.name.startswith("hybrid")
                before = [len(x) for x in lots]
                invest(fill(held(), targets, cash) if spread else [cash * g for g in targets], cash, t)
                for i in range(k):
                    for lot in lots[i][before[i]:]:
                        waited[(i, j)] = [done, lot[1]]
                units += cash / (v / units)
                flows.append((t - 1 + done, -amounts[t] / len(arrivals)))
        if tax:  # the month's dividend, for the part of the month each lot was held
            for i in range(k):
                earned = sum(held()[i:i + 1]) - sum(x * a for (f, _), (a, x) in waited.items() if f == i)
                paid += earned * drag[i] / (1 - drag[i]) / (level if real else 1.0)
                basis[i] += earned * net[i]
                total = held()[i]
                fresh = sum(v for b, v in lots[i] if b == t)
                # the dividend's shares are bought now: every older share stands for a little less
                cut = earned * net[i] / total if total else 0.0
                for lot in lots[i]:
                    lot[1] *= 1 - cut
                lots[i].append([t, total * cut])
                assert fresh >= 0
        if t == n:
            break
        bill = 0.0
        if tax and t % 12 == 0:
            bill, short, long = settle(short, long)
            paid += bill / (level if real else 1.0)
        v = sum(held())
        nav = v / units
        if t >= s:
            if t == s:
                anniversary, base = level, sched.withdraw_rate * v / 12
            elif (t - s) % 12 == 0:
                if sched.withdraw_strategy == "percent_of_value":
                    base = sched.withdraw_rate * v / 12
                else:
                    base, anniversary = base * level / anniversary, level
            flow = -base
            withdrawn += base / (level if real else 1.0)
            flows.append((t, base / (level if real else 1.0)))
        else:
            flow = amounts[t] / len(arrivals) * (level if real else 1.0) if step in arrivals else 0.0
            if flow:
                flows.append((t, -amounts[t] / len(arrivals)))
        cash = flow - bill
        h = held()
        trades = step_trades(rule, h, targets, cash, t)
        sells, buys = [max(-x, 0.0) for x in trades], [max(x, 0.0) for x in trades]
        proceeds = sum(x * (1 - q) for x, q in zip(sells, c))
        if cash < 0:
            gross = (sum(b * (1 + q) for b, q in zip(buys, c)) - cash) / proceeds
            sells = [x * gross for x in sells]
            for i, b in enumerate(buys):
                assert b == 0 or rule.name not in ("buy_only",)
            money = sum(b * (1 + q) for b, q in zip(buys, c))
        else:
            money = cash + proceeds
        for i in range(k):
            if sells[i] <= 0:
                continue
            part, left = min(sells[i] / h[i], 1.0), sells[i]
            gain = sells[i] * (1 - c[i]) - basis[i] * part
            young = 0.0
            for lot in lots[i]:
                q = min(left, lot[1])
                lot[1] -= q
                left -= q
                young += q if t - lot[0] < 12 else 0.0
            short, long = short + gain * young / sells[i], long + gain * (1 - young / sells[i])
            basis[i] *= 1 - part
            cost_paid += sells[i] * c[i]
        if sum(buys) > 0:
            invest(buys, money, t)
        units += flow / nav
    h = held()
    for i in range(k):
        young = sum(v for b, v in lots[i] if n - b < 12) / h[i]
        short, long = short + (h[i] - basis[i]) * young, long + (h[i] - basis[i]) * (1 - young)
    deflate = level if real else 1.0
    return dict(value=sum(h) / deflate, nav=sum(h) / units / deflate, paid=paid,
                final_tax=settle(short, long)[0] / deflate, worst=worst, withdrawn=withdrawn, flows=flows,
                costs=cost_paid, units=units)


CASES = [  # schedule, contribution day, costs, tax, real, withdrawals
    ("semi_monthly", None, False, False, False, None),
    ("weekly", None, True, False, False, None),
    ("daily", None, True, True, False, None),
    ("semi_monthly", 28, True, True, False, "fixed_rate"),
    ("weekly", 10, False, True, False, "percent_of_value"),
    ("daily", 15, True, False, True, "fixed_rate"),
    ("daily", None, True, True, True, "percent_of_value"),
    ("weekly", None, True, True, True, None),
    ("monthly", None, True, True, True, "fixed_rate"),  # the reference itself, against the old code path
]


@pytest.mark.parametrize("case", CASES, ids=lambda c: "-".join(map(str, c)))
@pytest.mark.parametrize("rule", RULES, ids=repr)
def test_matches_independent_day_by_day_simulation(market_cpi, rule, case):
    freq, day, costs, tax, real, strategy = case
    market = market_cpi.for_day(day)
    sched = plan(freq) if strategy is None else wd(freq, strategy)
    kw = dict(costs=COSTS if costs else None, tax=TAX if tax else None, real=real)
    res = run_single(market, WEIGHTS, "2004-03-31", 4, sched, rule, **kw)
    ref = reference(market, "2004-03-31", 4, sched, rule, **kw)
    close = dict(rel=1e-8)
    assert res.value[0, -1] == pytest.approx(ref["value"], **close)
    assert res.nav[0, -1] == pytest.approx(ref["nav"], **close)
    assert res.total_withdrawn[0] == pytest.approx(ref["withdrawn"], **close)
    assert max_drawdown(daily_path(market, res)["nav"].to_numpy()) == pytest.approx(ref["worst"], abs=1e-8)
    if not real:
        assert res.total_costs[0] == pytest.approx(ref["costs"], **close)
    if tax:
        assert res.taxes.sum() == pytest.approx(ref["paid"], rel=1e-7)
        assert res.final_tax[0] == pytest.approx(ref["final_tax"], rel=1e-7, abs=1e-6)


@pytest.mark.parametrize("freq", MORE)
@pytest.mark.parametrize("strategy", [None, "fixed_rate"])
def test_irr_is_close_to_the_exact_daily_cash_flows(market_cpi, freq, strategy):
    sched = plan(freq) if strategy is None else wd(freq)
    res = run_single(market_cpi, WEIGHTS, "2003-12-31", 5, sched, BuyOnly())
    ref = reference(market_cpi, "2003-12-31", 5, sched, BuyOnly())
    flows = ref["flows"] + [(60.0, ref["value"])]
    exact = irr(np.array([[f for _, f in flows]]), times=np.array([[t for t, _ in flows]]))[0]
    assert summarize(res, sched)["irr"].iloc[0] == pytest.approx(exact, abs=1e-5)  # 0.001% a year


# ---------------------------------------------------------------------------
# Which days
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("day", [None, 1, 13, 14, 15, 16, 28])
@pytest.mark.parametrize("freq", FREQUENCIES)
def test_table_matches_plain_calendar_rules(market, freq, day):
    md = market.for_day(day)
    table = deposit_table(md, freq)
    assert deposit_table(md, freq) is table  # memoized
    np.testing.assert_allclose(table.share.sum(axis=1), 1.0, rtol=1e-14)
    days, mpos, num = span_days(md)
    cal = [d.date() for d in market._daily_all.index]
    for m in range(1, len(md.monthly.index)):
        span = days[mpos == m]
        got = [d.date() for d in span[table.share[m, :len(span)] > 0]]
        assert table.n_days[m] == len(span) and not table.share[m, len(span):].any()
        assert got == arrival_days(cal, days[mpos == m - 1][-1].date(), span[-1].date(), freq, day), span[-1]
        n_got = len(got)
        assert {"monthly": n_got == 1, "semi_monthly": n_got == 2, "weekly": 3 <= n_got <= 5,
                "daily": n_got == len(span)}[freq]
        assert table.early[m] == pytest.approx(
            np.mean([1 - (list(span.date).index(d) + 1) / len(span) for d in got]), abs=1e-14)
    assert (table.early == 0).all() if freq == "monthly" else 0 < table.early.mean() <= 0.55


def _flat_market(days):
    p = pd.Series(100 * 1.0003 ** np.arange(len(days)), index=days)
    return prepare_market({"X": splice("X", [("X", price_to_returns(p))], anchor_price=p)})


def test_weekly_uses_saturdays_holidays_and_short_weeks():
    days = pd.date_range("1950-01-02", "1950-06-30", freq="D")
    days = days[(days.day_of_week < 6) & ~days.isin(pd.to_datetime(["1950-04-07", "1950-04-08"]))]  # trading Saturdays
    md = _flat_market(days)
    span, mpos, num = span_days(md)
    share = deposit_table(md, "weekly").share[mpos, num]
    weekly = span[share > 0]
    assert pd.Timestamp("1950-03-04") in weekly and pd.Timestamp("1950-03-03") not in weekly  # a Saturday
    assert pd.Timestamp("1950-04-06") in weekly  # Thursday before Good Friday, markets shut on Saturday
    assert pd.Timestamp("1950-05-31") not in weekly  # a Wednesday month-end isn't a week's end


def test_a_month_without_a_contribution_day_gets_its_money_on_the_step():
    days = pd.bdate_range("2000-01-03", "2000-12-29")
    days = days[(days < "2000-05-03") | (days > "2000-05-31")]  # May trades only on Monday 1 and Tuesday 2
    md = _flat_market(days)
    m = list(md.monthly.index).index(pd.Timestamp("2000-05-31"))
    for freq in ("weekly", "semi_monthly"):
        share = deposit_table(md, freq).share[m]
        assert share[1] == 1.0 and share.sum() == 1.0


def test_real_market_uses_the_same_days(market_cpi):
    for md in (market_cpi, market_cpi.for_day(15)):
        assert deposit_table(md.real(), "weekly") is deposit_table(md, "weekly")


def test_unknown_frequency():
    with pytest.raises(ValueError, match="frequency"):
        ContributionSchedule(1, 1, frequency="fortnightly")


def test_default_frequency_is_monthly(settings):
    assert settings["defaults"]["contribution_frequency"] == "monthly" == ContributionSchedule(1, 1).frequency


# ---------------------------------------------------------------------------
# Placing the money
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("seed", range(20))
def test_place_buys_only_and_places_all_the_cash(seed):
    rng = np.random.default_rng(seed)
    k, n = int(rng.integers(1, 7)), 50
    targets = rng.random(k) + 0.02
    if k > 2 and seed % 3 == 0:
        targets[1] = 0.0
    targets /= targets.sum()
    h = rng.random((k, n)) * 10 ** rng.uniform(-2, 6, (1, n)) * targets[:, None]
    h[:, 0], h[0, 1] = 0.0, 0.0
    h[:, 2] = 1_000 * targets  # every fund exactly on target
    cash = rng.random(n) * 10 ** rng.uniform(-3, 5, n)
    cash[3:6] = 0.0
    for rule in RULES:
        buys = rule.place(h, targets, cash)
        assert (buys >= 0).all()
        np.testing.assert_allclose(buys.sum(axis=0), cash, rtol=1e-12)
    np.testing.assert_allclose(water_fill_columns(h, targets, cash), water_fill(h.T, targets, cash).T,
                               atol=1e-9, rtol=1e-8)


@pytest.mark.parametrize("freq", MORE)
@pytest.mark.parametrize("rule", RULES, ids=repr)
def test_invariants(market, freq, rule):
    res = run_single(market, WEIGHTS, "2003-12-31", 5, plan(freq), rule, keep_trades=True)  # check=True
    base = run_single(market, WEIGHTS, "2003-12-31", 5, plan("monthly"), rule)
    np.testing.assert_allclose(res.contributed, base.contributed)  # the same total by every step
    np.testing.assert_allclose(res.weights.sum(axis=2), 1.0, atol=1e-9)
    np.testing.assert_allclose(res.trades[0, 1:-1].sum(axis=1), plan(freq).amounts(60)[1:], rtol=1e-9)
    assert (res.holdings >= 0).all()
    if isinstance(rule, (BuyOnly, NoRebalance)):
        assert (res.trades >= -1e-9).all() and not res.sold.any()


@pytest.mark.parametrize("freq", MORE)
def test_constant_daily_return_closed_form(constant_return_prices, freq):
    p = constant_return_prices
    md = prepare_market({"C": splice("C", [("C", price_to_returns(p))], anchor_price=p)})
    res = run_single(md, {"C": 100}, "2001-12-31", 3, plan(freq), NoRebalance())
    cal = [d.date() for d in md.daily.index]
    ends = [max(d for d in cal if d <= m.date()) for m in res.dates]
    end = cal.index(ends[-1])
    amounts = plan(freq).amounts(36)
    total = (1_000 + amounts[0]) * 1.0003 ** (end - cal.index(ends[0]))
    for t in range(1, 36):
        days = arrival_days(cal, ends[t - 1], ends[t], freq, None)
        total += sum(amounts[t] / len(days) * 1.0003 ** (end - cal.index(d)) for d in days)
    assert res.value[0, -1] == pytest.approx(total, rel=1e-11)


# ---------------------------------------------------------------------------
# Monthly is unchanged, and nothing to spread means nothing changes
# ---------------------------------------------------------------------------
def test_monthly_money_through_the_day_loop_matches_the_engine(market_cpi):
    """All of each month's money on the step, but through the day loop: the engine's own answer."""
    n, i = 48, market_cpi.monthly.index.get_loc(pd.Timestamp("2004-03-31"))
    for rule in RULES:
        a = run_single(market_cpi, WEIGHTS, "2004-03-31", 4, plan("monthly"), rule, costs=COSTS, tax=TAX)
        dep = run_deposits(market_cpi, FUNDS, plan("daily"), n, np.array([i]))
        dep.table = deposit_table(market_cpi, "monthly")
        b = simulate(market_cpi.window(FUNDS, "2004-03-31", n), np.array([0.5, 0.3, 0.2]), plan("daily"), rule,
                     deposits=dep, costs=cost_vector(COSTS, FUNDS), tax=TAX.for_funds(FUNDS))
        np.testing.assert_allclose(b.value, a.value, rtol=1e-12)
        np.testing.assert_allclose(b.nav, a.nav, rtol=1e-12)
        np.testing.assert_allclose(b.taxes, a.taxes, rtol=1e-9, atol=1e-9)
        assert b.daily_drawdown[0] == pytest.approx(max_drawdown(daily_path(market_cpi, a)["nav"].to_numpy()), abs=1e-12)


@pytest.mark.parametrize("sched", [dict(initial=1_000, monthly=0),
                                   dict(initial=9_000, monthly=100, withdraw_years=3)], ids=["lump", "withdraw only"])
def test_frequency_is_irrelevant_without_monthly_money(market_cpi, sched):
    a = run_rolling(market_cpi, {"lev": WEIGHTS}, RULES, 3, ContributionSchedule(**sched))
    b = run_rolling(market_cpi, {"lev": WEIGHTS}, RULES, 3, ContributionSchedule(**sched, frequency="daily"))
    pd.testing.assert_frame_equal(a, b, check_exact=True)


def test_simulate_needs_the_deposits(market):
    with pytest.raises(ValueError, match="run_deposits"):
        simulate(market.window(FUNDS, "2004-03-31", 24), np.array([0.5, 0.3, 0.2]), plan("daily"), BuyOnly())


def test_wiped_out_fund():
    """Money put in after a fund is wiped out stays flat, as in the monthly returns; nothing turns NaN."""
    days = pd.bdate_range("2000-01-03", "2002-12-31")
    r = pd.Series(0.001, index=days)
    r.loc["2001-06-12"] = -1.0
    r.loc[r.index > "2001-06-12"] = 0.0
    safe = pd.Series(0.0, index=days)
    md = prepare_market({"W": splice("W", [("W", r)]), "S": splice("S", [("S", safe)])})
    for tax in (None, TaxPlan(0.15, 0.15, (("W", 0.0), ("S", 0.0)))):
        res = run_single(md, {"W": 50, "S": 50}, "2000-12-29", 2, ContributionSchedule(0, 210, frequency="daily"),
                         NoRebalance(), tax=tax)
        june = 6
        later = res.holdings[0, june, 0]
        assert 0 < later < 105  # only what arrived from 12 June on
        assert res.holdings[0, -1, 0] == pytest.approx(later + 105 * (23 - june))
        assert np.isfinite(res.value).all() and np.isfinite(res.nav).all()
        if tax is not None:
            assert np.isfinite(res.final_tax).all() and np.isfinite(res.basis).all()


# ---------------------------------------------------------------------------
# Batched runners
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("freq,day,real,tax", [("semi_monthly", None, True, None), ("weekly", 15, False, TAX),
                                               ("daily", None, True, TAX)])
@pytest.mark.parametrize("withdraw", [False, True])
def test_rolling_matches_single_runs(market_cpi, freq, day, real, tax, withdraw):
    md = market_cpi.for_day(day)
    sched = wd(freq, rate=0.7) if withdraw else plan(freq)  # 70% a year: runs run out
    kw = dict(real=real, costs=COSTS, tax=tax)
    rows = run_rolling(md, {"lev": WEIGHTS}, RULES, 4, sched, **kw)
    if withdraw:
        assert (rows["success"] == 0).any()
    for rule in RULES:
        mine = rows[rows.rule == repr(rule)]
        for row in (mine.iloc[0], mine.iloc[len(mine) // 2], mine.iloc[-1]):
            one = run_single(md, WEIGHTS, row.start, 4, sched, rule, **kw)
            s = summarize(one, sched).iloc[0]
            for col in s.index.difference(["max_drawdown"]):
                assert row[col] == pytest.approx(s[col], rel=1e-9, abs=1e-9, nan_ok=True), col
            path = daily_path(market_cpi, one)
            assert row["max_drawdown"] == pytest.approx(max_drawdown(path["nav"].to_numpy()), abs=1e-12)
            assert row["max_drawdown"] == pytest.approx(one.daily_drawdown[0], abs=1e-12)
            assert path["nav"].notna().all() and path["value"].notna().all()
    starts, res = value_paths(md, WEIGHTS, BuyOnly(), 4, sched, **kw)
    np.testing.assert_allclose(res.value[:, -1], rows[rows.rule == "buy_only"]["final_value"], rtol=1e-12, atol=1e-9)
    if withdraw:
        sweep = success_by_rate(md, {"lev": WEIGHTS}, [BuyOnly()], 4, sched, [0.02, 0.7], **kw)
        assert sweep["success"].iloc[1] == pytest.approx(rows[rows.rule == "buy_only"]["success"].mean())


@pytest.mark.parametrize("freq", MORE)
@pytest.mark.parametrize("tax", [None, TAX])
@pytest.mark.parametrize("rule", [Band(0.05), Hybrid(1.2)], ids=repr)
def test_monte_carlo_on_the_windows_own_months_is_rolling(market_cpi, freq, tax, rule):
    md, sched, n = market_cpi.real(), wd(freq), 48
    rolling = run_rolling(md, {"lev": WEIGHTS}, [rule], 4, sched, costs=COSTS, tax=tax)
    pos = md.monthly.index.get_indexer(pd.DatetimeIndex(rolling["start"]))
    months = pos[:, None] + np.arange(1, n + 1)
    paths = gather(md, FUNDS, months, sched, tax)
    G = intramonth_growth(md, FUNDS)
    df, _ = run_batch(paths.returns, np.array([0.5, 0.3, 0.2]), sched, rule, md.leverage[FUNDS].to_numpy(), G, months,
                      RollingTimings(), costs=cost_vector(COSTS, FUNDS), inflation=paths.inflation, real=True,
                      tax=paths.tax, deposits=run_deposits(md, FUNDS, sched, n, months, G))
    for col in df.columns:
        np.testing.assert_allclose(df[col], rolling[col], rtol=1e-11, atol=1e-11, err_msg=col)


def test_monte_carlo_paths_agree_with_its_table(market_cpi):
    sample = Sampling(n_paths=40)
    df = run_montecarlo(market_cpi, {"lev": WEIGHTS}, [BuyOnly()], 4, plan("weekly"), sample, tax=TAX)
    res = montecarlo_paths(market_cpi, WEIGHTS, BuyOnly(), 4, plan("weekly"), sample, tax=TAX)
    np.testing.assert_allclose(df["final_value"], res.value[:, -1], rtol=1e-12)
    assert (df["max_drawdown"] <= df["max_drawdown_monthly"] + 1e-12).all()


def test_interest_history_with_daily_money(market_cpi):
    """Per-run dividend drags (bond funds' actual payouts) give the constant yield's answer when they equal it."""
    months = market_cpi.monthly.index
    plan_tax = TaxPlan(TAX.dividend_rate, TAX.gains_rate, TAX.yields, TAX.ordinary_rate, TAX.ordinary, True)
    md = prepare_market_with_interest(market_cpi, pd.DataFrame({"AAA": 0.03}, index=months))
    a = run_rolling(md, {"lev": WEIGHTS}, [Hybrid(1.2)], 3, plan("daily"), tax=plan_tax)
    b = run_rolling(market_cpi, {"lev": WEIGHTS}, [Hybrid(1.2)], 3, plan("daily"), tax=TAX)
    pd.testing.assert_frame_equal(a, b)


def prepare_market_with_interest(market, interest):
    import dataclasses

    return dataclasses.replace(market, interest=interest, _days={}, _deposits={})


# ---------------------------------------------------------------------------
# Head start, words and tables
# ---------------------------------------------------------------------------
def test_head_start_is_the_whole_gap_at_a_constant_return(constant_return_prices):
    """With a constant daily return the only thing a schedule changes is how early the money arrives."""
    from bt.metrics import head_start

    p = constant_return_prices
    md = prepare_market({"C": splice("C", [("C", price_to_returns(p))], anchor_price=p)})
    final = {}
    for freq in FREQUENCIES:
        res = run_single(md, {"C": 100}, "2001-12-31", 5, plan(freq), NoRebalance())
        final[freq] = res.value[0, -1]
        assert final[freq] - final["monthly"] == pytest.approx(head_start(res, plan(freq))[0], rel=0.05, abs=1e-9)
    assert final["monthly"] < final["semi_monthly"] and final["monthly"] < final["weekly"]


def test_frequency_words():
    from bt import charts, glossary

    assert set(glossary.FREQUENCY_LABELS) == set(FREQUENCIES)
    assert glossary.frequency_size("weekly", 100) == "About $23 a week"
    assert glossary.frequency_size("daily", 100) == "About $4.76 every trading day"
    assert glossary.frequency_size("monthly", 100) == ""
    assert glossary.frequency_hint("semi_monthly", None) == "Month-end and day 15"
    assert glossary.frequency_hint("semi_monthly", 10) == "Day 10 and day 25"
    assert glossary.frequency_hint("semi_monthly", 14) == "Day 14 and month-end"
    assert glossary.frequency_hint("semi_monthly", 28) == "Day 28 and day 13"
    assert glossary.frequency_phrase("monthly", None) == "at each month-end"
    for key in ("vs_monthly", "head_start"):
        assert key in glossary.METRICS and key in charts.FORMATTERS


def test_frequencies_takeaway():
    from bt.narrative import frequencies

    sums = {"Monthly": dict(final_value=100_000.0, irr=0.07, head_start=0.0),
            "Weekly": dict(final_value=100_500.0, irr=0.07, head_start=200.0),
            "Daily": dict(final_value=102_000.0, irr=0.07, head_start=210.0)}
    text = frequencies(sums)
    assert "+2.0% (daily: $102,000 against $100,000)" in text
    assert "about +0.21%" in text and "other +1.79%" in text and "crosses a limit" not in text
    assert "crosses a limit" in frequencies(sums, threshold_rule=True)
    assert "almost no difference" in frequencies({k: {**v, "final_value": 1e5} for k, v in sums.items()})
    assert frequencies({"Monthly": sums["Monthly"]}) == ""
    broke = {k: {**v, "final_value": 0.0, "success": 0.0} for k, v in sums.items()}
    assert "ran out on the monthly schedule" in frequencies(broke)
