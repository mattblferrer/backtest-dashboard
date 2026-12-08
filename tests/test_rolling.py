"""Offline tests for the rolling-window runner."""
import numpy as np
import pandas as pd
import pytest

from bt.engine import ContributionSchedule, daily_path, run_single
from bt.metrics import max_drawdown, summarize
from bt.rolling import (
    crash_overlap,
    intramonth_growth,
    percentile_table,
    run_rolling,
    window_tensor,
)
from bt.rules import BuyOnly, Calendar, Hybrid, NoRebalance

SCHED = ContributionSchedule(1_000, 100, 10)
PORTFOLIOS = {"two": {"AAA": 60, "BBB": 40}, "lev": {"AAA": 50, "BBB": 30, "DDD": 20}}
RULES = [NoRebalance(), Calendar("yearly"), BuyOnly(), Hybrid(1.5)]


@pytest.fixture
def results(market):
    return run_rolling(market, PORTFOLIOS, RULES, 3, SCHED)


def test_window_tensor_matches_single_windows(market):
    starts, pos, R = window_tensor(market, ["AAA", "DDD"], 24)
    assert len(starts) == len(market.valid_starts(["AAA", "DDD"], 24)) == R.shape[0]
    for i in [0, len(starts) // 2, len(starts) - 1]:
        np.testing.assert_array_equal(R[i], market.window(["AAA", "DDD"], starts[i], 24))


def test_window_counts(results, market):
    counts = results.groupby(["variant", "rule"]).size()
    assert (counts.loc["two"] == len(market.valid_starts(["AAA", "BBB"], 36))).all()
    assert (counts.loc["lev"] == len(market.valid_starts(["AAA", "BBB", "DDD"], 36))).all()
    # the 3x fund starts mid-2003, so the leveraged variant has fewer windows
    assert counts.loc[("lev", "none")] < counts.loc[("two", "none")]


@pytest.mark.parametrize("rule_idx", range(len(RULES)))
def test_rolling_row_matches_single_run(results, market, rule_idx):
    rule = RULES[rule_idx]
    rows = results[(results.variant == "lev") & (results.rule == repr(rule))]
    row = rows.iloc[len(rows) // 3]
    single = run_single(market, PORTFOLIOS["lev"], row.start, 3, SCHED, rule)
    s = summarize(single, SCHED).iloc[0]
    for col in ["final_value", "contributed", "multiple", "irr", "twr_cagr", "peak_leverage"]:
        assert row[col] == pytest.approx(s[col], rel=1e-10), col
    assert row["max_drawdown_monthly"] == pytest.approx(s["max_drawdown"], abs=1e-12)
    daily_dd = max_drawdown(daily_path(market, single)["nav"].to_numpy())
    assert row["max_drawdown"] == pytest.approx(daily_dd, abs=1e-12)
    assert row["end"] == single.dates[-1]


def test_daily_drawdown_never_shallower_than_monthly(results):
    assert (results["max_drawdown"] <= results["max_drawdown_monthly"] + 1e-12).all()
    assert (results["max_drawdown"] < results["max_drawdown_monthly"] - 1e-6).any()


def test_intramonth_growth_ends_at_monthly_return(market):
    G = intramonth_growth(market, ["AAA", "DDD"])
    m = market.monthly[["AAA", "DDD"]].to_numpy()
    ok = ~np.isnan(m).any(axis=1)
    np.testing.assert_allclose(G[ok, -1, :], 1 + m[ok], rtol=1e-10)


def test_percentiles_are_monotonic(results):
    tab = percentile_table(results)
    for metric in ["final_value", "multiple", "irr", "max_drawdown", "peak_leverage"]:
        vals = tab[metric].to_numpy()
        assert (np.diff(vals, axis=1) >= -1e-12).all(), metric
    assert list(tab[("windows", "n")]) == list(results.groupby(["variant", "rule"], sort=False).size())


def test_percentile_table_layout(results):
    tab = percentile_table(results, ["irr"], (5, 50, 95))
    assert list(tab.columns) == [("windows", "n"), ("irr", "p5"), ("irr", "p50"), ("irr", "p95")]
    assert tab.index.names == ["variant", "rule"]
    assert len(tab) == len(PORTFOLIOS) * len(RULES)


def test_crash_overlap_counts(market):
    crashes = {
        "inside": {"start": "2005-03-01", "end": "2005-06-30"},
        "before_all": {"start": "1999-01-01", "end": "1999-06-30"},
    }
    out = crash_overlap(market, {"two": PORTFOLIOS["two"]}, 3, crashes)
    starts = market.valid_starts(["AAA", "BBB"], 36)
    ends = starts + pd.offsets.MonthEnd(36)
    expected = int(((starts < pd.Timestamp("2005-06-30")) & (ends > pd.Timestamp("2005-03-01"))).sum())
    assert out.loc["two", "windows"] == len(starts)
    assert out.loc["two", "inside"] == expected
    # sanity: a window touches the crash iff it starts within ~3 years before its end
    assert 30 <= expected <= 40
    assert out.loc["two", "before_all"] == 0
    assert out.loc["two", "independent_windows"] == (len(starts) - 1 + 36) // 36


def test_daily_drawdown_chunking_does_not_change_results(market):
    from bt.engine import simulate, normalize_targets
    from bt.rolling import intramonth_max_drawdown

    funds, targets = normalize_targets(PORTFOLIOS["lev"])
    starts, pos, R = window_tensor(market, funds, 24)
    res = simulate(R, targets, SCHED, Hybrid(1.5), market.leverage[funds].to_numpy())
    G = intramonth_growth(market, funds)
    a = intramonth_max_drawdown(res, G, pos, max_elems=1)  # one run per chunk
    b = intramonth_max_drawdown(res, G, pos, max_elems=10**9)  # everything at once
    np.testing.assert_array_equal(a, b)


def test_single_fund_variant_is_simulated_once_but_reported_per_rule(market):
    from bt.rolling import RollingTimings

    tm = RollingTimings()
    out = run_rolling(market, {"solo": {"AAA": 100}}, RULES, 3, SCHED, timings=tm)
    assert tm.batches == 1 and tm.runs == len(RULES) * len(market.valid_starts(["AAA"], 36))
    assert list(out["rule"].unique()) == [repr(r) for r in RULES]
    per_rule = [g.drop(columns="rule").reset_index(drop=True) for _, g in out.groupby("rule", sort=False)]
    for g in per_rule[1:]:
        pd.testing.assert_frame_equal(g, per_rule[0])
    # and identical to actually simulating each rule
    full = run_rolling(market, {"solo": {"AAA": 100}, "pad": {"AAA": 50, "BBB": 50}}, [BuyOnly()], 3, SCHED)
    np.testing.assert_allclose(full[full.variant == "solo"]["final_value"].to_numpy(), per_rule[0]["final_value"].to_numpy())
