"""Return assumptions (Phase 16, decisions D38-D42). Offline, synthetic data."""
import copy
import dataclasses

import numpy as np
import pandas as pd
import pytest

from bt.data import splice
from bt.engine import ContributionSchedule, MarketData, daily_path, prepare_market, run_single
from bt.forecast import (Assumptions, assumption_table, assumptions, group_of, history_numbers, monthly_shift,
                         move_group, past_forecasts, range_record, shiller_returns, starting_numbers, typical_miss)
from bt.letf import simulate_letf
from bt.metrics import max_drawdown, summarize
from bt.montecarlo import Sampling, bootstrap_months, gather, history_pool, montecarlo_paths, run_montecarlo
from bt.rules import Band, BuyOnly, Hybrid, NoRebalance
from bt.tax import TaxPlan

ER, SPREAD = 0.0091, 0.004
SMALL = Sampling(n_paths=60)
SCHED = ContributionSchedule(1_000, 100, 10)
MIX = {"IDX": 40, "BND": 30, "UP3": 20, "INV": 10}
FUNDS = list(MIX)
COSTS = {f: 0.0005 for f in FUNDS}
TAX = TaxPlan(0.15, 0.15, tuple((f, 0.02) for f in FUNDS), 0.3)


def build(index, bond, rate, cpi=None):
    funds = {"IDX": index, "BND": bond, "UP3": simulate_letf(index, 3, ER, rate, SPREAD),
             "INV": simulate_letf(index, -1, ER, rate, SPREAD)}
    return prepare_market({k: splice(k, [(k, r)]) for k, r in funds.items()}, {"UP3": 3, "INV": -1}, cpi, tbill=rate)


@pytest.fixture(scope="module")
def daily():
    rng = np.random.default_rng(3)
    days = pd.bdate_range("1990-01-01", "2019-12-31")
    days = days[np.arange(len(days)) % 29 > 0]  # 252 a year, as fund costs and T-bills are charged
    n = len(days)
    index = pd.Series(rng.normal(0.11 / 252, 0.18 / 252 ** 0.5, n), index=days)
    bond = pd.Series(rng.normal(0.05 / 252, 0.05 / 252 ** 0.5, n), index=days)
    rate = pd.Series(0.04 + 0.03 * np.sin(np.arange(n) / 700), index=days)
    months = pd.date_range("1989-12-01", "2020-01-01", freq="MS")
    cpi = pd.Series(100 * np.cumprod(1 + rng.normal(0.0025, 0.002, len(months))), index=months)
    return index, bond, rate, cpi


@pytest.fixture(scope="module")
def mkt(daily):
    return build(*daily)


def assume(idx=0.07, bnd=0.03, tbills=0.03, inflation=0.02) -> Assumptions:
    return Assumptions((("IDX", idx), ("BND", bnd)), tbills, inflation, (("UP3", "IDX"), ("INV", "IDX")))


def annual(r) -> float:
    return float(np.expm1(12 * np.log1p(np.asarray(r)).mean()))


# ---------------------------------------------------------------------------
# The shift
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("day", [None, 15])
@pytest.mark.parametrize("from_year", [None, 2005])
def test_pool_compounds_to_the_assumption(mkt, day, from_year):
    md = mkt.for_day(day)
    pool = history_pool(md, FUNDS, from_year)
    shift = monthly_shift(md, FUNDS, pool, assume())
    R = shift.returns(md.monthly[FUNDS].to_numpy()[pool])
    assert annual(R[:, 0]) == pytest.approx(0.07, abs=1e-12)
    assert annual(R[:, 1]) == pytest.approx(0.03, abs=1e-12)
    assert annual(shift.inflation_rates(md.inflation.to_numpy()[pool])) == pytest.approx(0.02, abs=1e-12)
    table = assumption_table(md, FUNDS, pool, assume())
    np.testing.assert_allclose(table.loc[FUNDS, "assumed"], [annual(R[:, j]) for j in range(4)], rtol=1e-10)
    assert table.loc["T-bills", "assumed"] == 0.03 and table.loc["Inflation", "assumed"] == pytest.approx(0.02)


def test_real_mode_uses_the_assumed_inflation(mkt):
    pool = history_pool(mkt, FUNDS)
    real = mkt.real()
    shift = monthly_shift(real, FUNDS, pool, assume())
    R = shift.returns(real.monthly[FUNDS].to_numpy()[pool])
    assert annual(R[:, 0]) == pytest.approx(1.07 / 1.02 - 1, abs=1e-12)
    df = run_montecarlo(mkt, {"mix": MIX}, [BuyOnly()], 30, SCHED, Sampling(400, mean_block=1), real=True,
                        assume=assume())
    assert np.log1p(df["inflation"]).mean() / 30 == pytest.approx(np.log(1.02), abs=0.0005)


def test_leveraged_funds_match_rebuilding_them_from_shifted_days(daily, mkt):
    """D41 against the real thing: shift the index and the T-bill rate day by day, then simulate the funds again."""
    index, bond, rate, cpi = daily
    pool = history_pool(mkt, FUNDS)
    target = annual(mkt.monthly["IDX"].iloc[pool]) - 0.05
    lower = assume(idx=target)
    shift = monthly_shift(mkt, FUNDS, pool, lower)
    in_pool = index.index > mkt.monthly.index[pool[0] - 1]
    per_day = shift.funds[0] * len(pool) / in_pool.sum()
    again = build((1 + index) * np.exp(per_day) - 1, bond, rate + (0.03 - mkt.tbill_by_step()[pool].mean()))
    assert annual(again.monthly["IDX"].iloc[pool]) == pytest.approx(target, abs=1e-6)
    table = assumption_table(mkt, FUNDS, pool, lower)
    for fund in ("UP3", "INV"):
        assert abs(table.loc[fund, "assumed"] - table.loc[fund, "history"]) > 0.01  # it does move
        assert table.loc[fund, "assumed"] == pytest.approx(annual(again.monthly[fund].iloc[pool]), abs=5e-4)


def test_volatility_and_correlations_are_unchanged(mkt):
    pool = history_pool(mkt, FUNDS)
    before = np.log1p(mkt.monthly[FUNDS].to_numpy()[pool])
    after = np.log1p(monthly_shift(mkt, FUNDS, pool, assume()).returns(np.expm1(before)))
    np.testing.assert_allclose(after.std(axis=0), before.std(axis=0), rtol=1e-12)
    np.testing.assert_allclose(np.corrcoef(after.T), np.corrcoef(before.T), atol=1e-12)


def test_unknown_fund_and_missing_tbills(mkt):
    pool = history_pool(mkt, FUNDS)
    with pytest.raises(ValueError, match="no return assumption for BND"):
        monthly_shift(mkt, ["BND"], pool, Assumptions((("IDX", 0.07),), 0.03, 0.02))
    with pytest.raises(ValueError, match="T-bill"):
        monthly_shift(dataclasses.replace(mkt, tbill=None), ["UP3"], pool, assume())
    with pytest.raises(ValueError, match="-100%"):
        assume(idx=-1.0)


# ---------------------------------------------------------------------------
# Through Monte Carlo
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("real", [False, True])
@pytest.mark.parametrize("tax", [None, TAX], ids=["deferred", "taxable"])
@pytest.mark.parametrize("freq", ["monthly", "weekly"])
def test_assuming_historys_own_returns_changes_nothing(mkt, real, tax, freq):
    pool = history_pool(mkt, FUNDS)
    own = annual(mkt.monthly["IDX"].iloc[pool]), annual(mkt.monthly["BND"].iloc[pool])
    same = assume(*own, float(mkt.tbill_by_step()[pool].mean()), annual(mkt.inflation.iloc[pool]))
    sched = ContributionSchedule(1_000, 100, 10, 3, frequency=freq)
    kw = dict(real=real, tax=tax, costs=COSTS)
    a = run_montecarlo(mkt, {"mix": MIX}, [Band(0.05)], 8, sched, SMALL, **kw)
    b = run_montecarlo(mkt, {"mix": MIX}, [Band(0.05)], 8, sched, SMALL, assume=same, **kw)
    pd.testing.assert_frame_equal(a, b, rtol=1e-9, atol=1e-9)


def test_sampled_paths_average_the_assumption(mkt):
    """Lump sum in one fund: the average log growth across paths is the assumption's, within sampling error."""
    n_paths, years = 2_000, 20
    lump = ContributionSchedule(1_000, 0)
    for fund in ("IDX", "UP3"):
        df = run_montecarlo(mkt, {"x": {fund: 100}}, [NoRebalance()], years, lump, Sampling(n_paths), assume=assume())
        logs = np.log(df["multiple"]) / years
        rate = assumption_table(mkt, [fund], history_pool(mkt, [fund]), assume()).loc[fund, "assumed"]
        assert logs.mean() == pytest.approx(np.log1p(rate), abs=4 * logs.std() / n_paths ** 0.5)


def _one_path_market(md, funds, months, shift) -> MarketData:
    """A made-up market whose calendar is one sampled path, with the shift spread over each month's days."""
    idx = pd.date_range("2001-01-31", periods=len(months) + 1, freq="ME")
    labels = md.span_labels(md.daily.index)
    rows, dates = [np.zeros(len(funds))], [idx[0]]
    for t, pos in enumerate(months):
        days = md.daily.loc[labels == md.monthly.index[pos], funds].to_numpy()
        dates += [idx[t] + pd.Timedelta(days=j + 1) for j in range(len(days))]
        rows += list((1 + days) * np.exp(shift.funds / len(days)) - 1)
    monthly = shift.returns(md.monthly[funds].to_numpy()[months])
    return MarketData(monthly=pd.DataFrame(np.vstack([np.full((1, len(funds)), np.nan), monthly]), idx, funds),
                      daily=pd.DataFrame(rows, pd.DatetimeIndex(dates), funds), leverage=md.leverage[funds])


@pytest.mark.parametrize("freq", ["monthly", "daily"])
@pytest.mark.parametrize("rule", [BuyOnly(), Hybrid(1.2)], ids=repr)
def test_outcomes_and_drawdowns_match_the_single_run_engine(mkt, rule, freq):
    sched = ContributionSchedule(1_000, 100, 10, frequency=freq)
    rows = run_montecarlo(mkt, {"mix": MIX}, [rule], 4, sched, SMALL, costs=COSTS, assume=assume())
    paths = montecarlo_paths(mkt, MIX, rule, 4, sched, SMALL, costs=COSTS, assume=assume())
    np.testing.assert_allclose(paths.value[:, -1], rows["final_value"], rtol=1e-12)
    pool = history_pool(mkt, FUNDS)
    months = bootstrap_months(pool, SMALL.n_paths, 48, SMALL.mean_block, SMALL.seed)
    shift = monthly_shift(mkt, FUNDS, pool, assume())
    for p in (0, 31):
        fake = _one_path_market(mkt, FUNDS, months[p], shift)
        one = run_single(fake, MIX, fake.monthly.index[0], 4, sched, rule, costs=COSTS)
        s = summarize(one, sched).iloc[0]
        for col in ["final_value", "irr", "twr_cagr", "costs_paid"]:
            assert rows.iloc[p][col] == pytest.approx(s[col], rel=1e-9), col
        assert rows.iloc[p]["max_drawdown"] == pytest.approx(
            max_drawdown(daily_path(fake, one)["nav"].to_numpy()), abs=1e-10)


def test_fixed_withdrawals_rise_with_the_assumed_inflation(mkt):
    sched = ContributionSchedule(100_000, 0, 0, 3, "fixed_rate", 0.04)
    pool = history_pool(mkt, FUNDS)
    months = bootstrap_months(pool, 5, 36)
    high = assume(inflation=0.10)
    paths = gather(mkt, FUNDS, months, sched, None, monthly_shift(mkt, FUNDS, pool, high))
    res = montecarlo_paths(mkt, MIX, NoRebalance(), 3, sched, Sampling(5), assume=high)
    np.testing.assert_allclose(res.withdrawn[:, 12] / res.withdrawn[:, 0], np.prod(1 + paths.inflation[:, :12], axis=1))
    assert paths.inflation.mean() > 0.006


# ---------------------------------------------------------------------------
# Settings and starting numbers
# ---------------------------------------------------------------------------
def test_every_fund_has_a_group_or_an_underlying(settings):
    cfg = settings["forecast"]
    for fund, spec in settings["funds"].items():
        assert (fund in cfg["fund_group"]) != (fund in cfg["underlying"]), fund
        assert (fund in cfg["underlying"]) == (spec["leverage"] != 1), fund
        assert group_of(settings, fund) in cfg["groups"]
    for fund, under in cfg["underlying"].items():  # the same index the simulation uses
        spec = settings["letf"][fund]
        assert spec.get("underlying_fund") == under or spec.get("underlying") in settings["funds"][under]["chain"]
    assert all(g["reference"] in cfg["fund_group"] for g in cfg["groups"].values())


def test_assumptions_from_groups_and_own_numbers(settings):
    nums = dict(stocks=0.08, bonds=0.05, long_treasuries=0.054, tbills=0.04, inflation=0.02)
    a = assumptions(settings, nums, {"QQQ": 0.10})
    r = dict(a.returns)
    assert r["VOO"] == 0.08 and r["QQQ"] == 0.10 and r["BND"] == 0.05 and r["TLT"] == 0.054
    assert hash(a) == hash(assumptions(settings, nums, {"QQQ": 0.10}))
    low = dict(move_group(a, settings, "stocks", -0.02).returns)
    assert low["VOO"] == pytest.approx(0.06) and low["QQQ"] == pytest.approx(0.08) and low["BND"] == 0.05
    with pytest.raises(ValueError, match="TQQQ"):
        assumptions(settings, nums, {"TQQQ": 0.2})


def test_starting_numbers_online_and_offline(settings):
    now = {"GS10": 0.05, "GS20": 0.055, "TB3MS": 0.04, "T10YIE": 0.02}

    def load(series_id):
        return pd.Series([0.01, now[series_id]], index=pd.to_datetime(["2026-01-01", "2026-02-01"]))

    def offline(series_id):
        raise OSError("no network")

    n = starting_numbers(settings, load=load)
    assert n.values == pytest.approx(dict(stocks=1.059 * 1.02 - 1, bonds=0.05, long_treasuries=0.055, tbills=0.04,
                                          inflation=0.02))
    assert n.missing == [] and n.dates["bonds"] == pd.Timestamp("2026-02-01")
    assert starting_numbers(settings, True, load).values["stocks"] == pytest.approx(1.026 * 1.02 - 1)
    n = starting_numbers(settings, load=offline)
    assert n.values["bonds"] == settings["forecast"]["start"]["bonds"] and set(n.missing) == set(now)
    assert n.values["stocks"] == pytest.approx(0.081, abs=0.001)


def test_history_numbers(mkt, settings):
    s = copy.deepcopy(settings)
    s["forecast"]["groups"] = {"stocks": {"reference": "IDX"}, "bonds": {"reference": "BND"},
                               "long_treasuries": {"reference": "BND"}}
    pool = history_pool(mkt, FUNDS)
    n = history_numbers(mkt.real(), s, pool)
    assert n["stocks"] == pytest.approx(annual(mkt.monthly["IDX"].iloc[pool]))
    assert n["inflation"] == pytest.approx(annual(mkt.inflation.iloc[pool]))


# ---------------------------------------------------------------------------
# Track record
# ---------------------------------------------------------------------------
def test_the_track_record_never_looks_ahead(mkt):
    """Changing everything after a start changes what happened, not what was forecast."""
    r = mkt.monthly["IDX"].dropna()
    guide = pd.Series(0.05, index=r.index)
    cut = r.index[150]
    other = r.where(r.index <= cut, -0.5 * r)
    a, b = past_forecasts(r, guide, 5), past_forecasts(other, guide, 5)
    pd.testing.assert_frame_equal(a.loc[:cut, ["guide", "average"]], b.loc[:cut, ["guide", "average"]])
    assert a.loc[cut, "actual"] != b.loc[cut, "actual"]
    assert a.loc[cut, "average"] == pytest.approx(annual(r.loc[:cut]))
    assert a.loc[cut, "actual"] == pytest.approx(annual(r.loc[r.index > cut].iloc[:60]))
    assert a.index[-1] == r.index[-61]


def test_the_range_uses_only_months_before_the_start(mkt, monkeypatch):
    from bt import montecarlo

    seen, real_bootstrap = [], bootstrap_months
    monkeypatch.setattr(montecarlo, "bootstrap_months", lambda pool, *a: seen.append(pool) or real_bootstrap(pool, *a))
    r = mkt.monthly["IDX"].dropna()
    out = range_record(r, 5, "2000-12-31", n_paths=50, every=12)
    assert out.index[0] == pd.Timestamp("2000-12-31")
    for pool, start in zip(seen, out.index):
        assert r.index[pool[-1]] == start and pool[0] == 0
    assert out["rank"].between(0, 1).all()


def test_the_range_covers_about_90_percent_of_independent_months():
    rng = np.random.default_rng(11)
    months = pd.date_range("1500-01-31", periods=6_000, freq="ME", unit="s")
    r = pd.Series(np.expm1(rng.normal(0.006, 0.045, 6_000)), index=months)
    rank = range_record(r, 2, months[1_200], n_paths=400, mean_block=1, every=24)["rank"]
    assert rank.between(0.05, 0.95).mean() == pytest.approx(0.9, abs=0.06)


def test_typical_miss_and_shiller_returns():
    f = pd.DataFrame({"guide": [0.05, 0.05], "average": [0.10, 0.02], "actual": [0.04, 0.06]})
    assert typical_miss(f).to_dict() == pytest.approx({"guide": 0.01, "average": (0.0052 / 2) ** 0.5})
    t = pd.DataFrame({"SP500": [100.0, 110.0], "Dividend": [12.0, 12.0], "Consumer Price Index": [100.0, 101.0]})
    assert shiller_returns(t).tolist() == pytest.approx([1.11 / 1.01 - 1])


# ---------------------------------------------------------------------------
# Words
# ---------------------------------------------------------------------------
def test_assumed_note():
    from bt.narrative import assumed_note

    idx = pd.MultiIndex.from_tuples([("a", "none"), ("b", "buy_only")], names=["variant", "rule"])
    now = pd.DataFrame({"reach_target": [0.40, 0.10]}, index=idx)
    then = pd.DataFrame({"reach_target": [0.50, 0.70]}, index=idx)
    text = assumed_note(now, then, 100_000)
    assert "not a prediction" in text and "40% of paths, against 50%" in text and "10% against 70%" in text
    success = {"reach_target": "success"}
    assert "the money lasted in 40%" in assumed_note(now.rename(columns=success), then.rename(columns=success), 1)


def test_forecast_terms():
    from bt import glossary

    for key in ["returns_mode", "assumed_return", "assumed_tbills", "assumed_inflation"]:
        assert key in glossary.TERMS
