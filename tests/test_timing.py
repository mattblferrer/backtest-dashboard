"""Contribution timing within the month (Phase 12, decision D25). Offline, synthetic data."""
import numpy as np
import pandas as pd
import pytest

from bt.data import price_to_returns, splice
from bt.engine import (
    ContributionSchedule,
    daily_path,
    month_end_label,
    parse_step_day,
    prepare_market,
    run_single,
    step_dates,
)
from bt.metrics import max_drawdown, summarize
from bt.rolling import crash_overlap, intramonth_growth, run_rolling, success_by_rate, value_paths
from bt.rules import Band, BuyOnly, Calendar, Hybrid, NoRebalance

SCHED = ContributionSchedule(1_000, 100, 10)
WD = ContributionSchedule(20_000, 200, 0, withdraw_years=2, withdraw_rate=0.06)
WEIGHTS = {"AAA": 50, "BBB": 30, "DDD": 20}
RULES = [NoRebalance(), Calendar("quarterly"), Band(0.05), BuyOnly(), Hybrid(1.5)]
DAYS = [1, 10, 15, 28]


def calendar(universe) -> pd.DatetimeIndex:
    """The union trading calendar of a synthetic universe (every date any fund has)."""
    return pd.DatetimeIndex(sorted(set().union(*(s.returns.index for s in universe.values()))))


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("day,expected", [("month_end", None), (None, None), (1, 1), (28, 28), ("15", 15),
                                          (np.int64(7), 7)])
def test_parse_step_day(day, expected):
    assert parse_step_day(day) == expected


@pytest.mark.parametrize("day", [0, 29, 31, -1, 1.5, 15.0, "day15", "", True])
def test_parse_step_day_rejects_other_values(day):
    with pytest.raises(ValueError):
        parse_step_day(day)


def test_settings_contribution_days_parse(settings):
    d = settings["defaults"]
    assert parse_step_day(d["contribution_day"]) is None  # month-end stays the default
    assert [parse_step_day(x) for x in d["compare_days"]] == [None, 1, 15]


# ---------------------------------------------------------------------------
# month_end reproduces the previous results exactly
# ---------------------------------------------------------------------------
def test_month_end_is_the_same_market(market, market_cpi):
    assert market.for_day("month_end") is market and market.for_day(None) is market
    assert market.for_day(15).for_day("month_end") is market
    assert market.for_day(15).for_day(1) is market.for_day(1)  # built once per day
    real = market_cpi.real()
    assert real.for_day(None) is real
    assert real.for_day(15) is market_cpi.for_day(15).real()
    assert real.for_day(15).for_day("month_end") is real


def test_prepare_market_step_day(synthetic_universe):
    base = prepare_market(synthetic_universe, {"DDD": 3})
    same = prepare_market(synthetic_universe, {"DDD": 3}, step_day="month_end")
    pd.testing.assert_frame_equal(same.monthly, base.monthly, check_exact=True)
    pd.testing.assert_frame_equal(same.daily, base.daily, check_exact=True)
    assert base.step_day is None and base.step_month is None
    day15 = prepare_market(synthetic_universe, {"DDD": 3}, step_day=15)
    pd.testing.assert_frame_equal(day15.monthly, base.for_day(15).monthly, check_exact=True)
    assert day15.step_day == 15


def test_month_end_results_match_pre_phase_12_values(market_cpi):
    """Golden values from the engine before Phase 12 (commit 5ad4897), same synthetic data."""
    golden = {
        "roll_False": [942659.8640490458, -11.689143186414586, -64.86926810714778, 366.2382467456829],
        "wd_False": [2598857.9084755555, 400316.30366715963, -47.79575857029606, 150.0],
        "single_False": [5759.432813156968, -0.37729116614932],
        "roll_True": [898083.8523629351, -17.209519201413993, -72.86663125349745, 364.1274222318561],
        "wd_True": [2331455.1557420655, 369640.4682220525, -56.15263313771952, 150.0],
        "single_True": [5447.323790819909, -0.42128224789324087],
    }
    m = market_cpi.for_day("month_end")
    for real in (False, True):
        r = run_rolling(m, {"lev": WEIGHTS}, RULES, 3, SCHED, real=real, costs={"AAA": 0.0005, "DDD": 0.0003})
        got = [r[c].sum() for c in ["final_value", "irr", "max_drawdown", "costs_paid"]]
        np.testing.assert_allclose(got, golden[f"roll_{real}"], rtol=1e-12)
        r = run_rolling(m, {"lev": WEIGHTS}, RULES, 4, WD, real=real)
        got = [r[c].sum() for c in ["final_value", "total_withdrawn", "max_drawdown", "success"]]
        np.testing.assert_allclose(got, golden[f"wd_{real}"], rtol=1e-12)
        res = run_single(m, WEIGHTS, "2004-03-31", 4, SCHED, Hybrid(1.5), real=real)
        got = [res.value[0, -1], max_drawdown(daily_path(m, res)["nav"].to_numpy())]
        np.testing.assert_allclose(got, golden[f"single_{real}"], rtol=1e-12)


def test_month_end_labels_are_calendar_month_ends(market):
    d = market.daily.index
    assert market.span_labels(d).equals(month_end_label(d))
    assert market.step_label(["2005-06-14"]).equals(month_end_label(["2005-06-30"]))


# ---------------------------------------------------------------------------
# Step dates
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("day", DAYS)
def test_step_dates_are_first_trading_day_on_or_after_day_n(synthetic_universe, market, day):
    md = market.for_day(day)
    steps, months = md.monthly.index, md.step_month
    cal = calendar(synthetic_universe)
    target = months.to_period("M").to_timestamp() + pd.Timedelta(days=day - 1)
    assert steps.isin(cal).all()  # trading days
    assert (steps >= target).all()
    assert (cal.searchsorted(target) == cal.get_indexer(steps)).all()  # nothing trades in between
    assert steps.is_monotonic_increasing and steps.is_unique
    # one step per calendar month, 12 a year
    assert months.equals(pd.date_range(months[0], periods=len(months), freq="ME"))
    per_year = pd.Series(months.year).value_counts()
    assert (per_year.loc[2001:2008] == 12).all()
    assert md.step_day == day and (steps - target).max() < pd.Timedelta(days=7)


def test_step_dates_february_weekend_spills_into_march():
    cal = pd.bdate_range("2008-01-01", "2010-12-31")
    steps, months = step_dates(cal, 28)
    by_month = pd.Series(steps, index=months)
    assert by_month[pd.Timestamp("2009-02-28")] == pd.Timestamp("2009-03-02")  # Sat 28 Feb 2009
    assert by_month[pd.Timestamp("2009-03-31")] == pd.Timestamp("2009-03-30")  # Sat 28 Mar 2009
    assert by_month[pd.Timestamp("2010-02-28")] == pd.Timestamp("2010-03-01")  # Sun 28 Feb 2010
    assert by_month[pd.Timestamp("2008-02-29")] == pd.Timestamp("2008-02-28")  # Thu, leap year
    assert len(steps) == 36


def test_step_dates_leave_out_months_that_cannot_be_known():
    cal = pd.bdate_range("2000-01-03", "2009-12-15")  # starts Mon 3 Jan, ends Tue 15 Dec
    assert step_dates(cal, 1)[0][0] == pd.Timestamp("2000-02-01")  # 1 Jan is before the data
    assert step_dates(cal, 3)[0][0] == pd.Timestamp("2000-01-03")
    assert step_dates(cal, 15)[0][-1] == pd.Timestamp("2009-12-15")
    assert step_dates(cal, 16)[0][-1] == pd.Timestamp("2009-11-16")  # December's step hasn't happened


def test_step_dates_long_closure_keeps_steps_increasing():
    cal = pd.bdate_range("2000-01-03", "2000-12-29")
    cal = cal[(cal < "2000-04-05") | (cal > "2000-05-25")]  # markets shut for seven weeks
    steps, months = step_dates(cal, 5)
    assert steps.is_unique and steps.is_monotonic_increasing
    assert pd.Timestamp("2000-04-30") in months and pd.Timestamp("2000-05-31") not in months


def test_step_market_drops_the_unfinished_span(market):
    for day, last in [(1, "2009-12-01"), (15, "2009-12-15"), (16, "2009-11-16")]:
        md = market.for_day(day)
        assert md.monthly.index[-1] == pd.Timestamp(last)
        assert md.daily.index[-1] == pd.Timestamp(last)


def test_step_label(market):
    md = market.for_day(15)
    june = md.monthly.index[md.step_month == pd.Timestamp("2005-06-30")][0]
    assert md.step_label(["2005-06-30"])[0] == june
    assert md.step_label(["2005-06-02"])[0] == june  # any day in June means June's step
    assert md.step_label([june])[0] == june
    assert pd.isna(md.step_label(["1990-06-30"])[0])
    with pytest.raises(ValueError, match="outside the data range"):
        md.window(["AAA"], "1990-06-30", 12)


def test_feb_step_in_march_stands_for_february():
    days = pd.bdate_range("2008-01-02", "2010-12-31")
    p = pd.Series(100 * 1.0003 ** np.arange(len(days)), index=days)
    mkt = prepare_market({"X": splice("X", [("X", price_to_returns(p))], anchor_price=p)})
    md = mkt.for_day(28)
    assert md.step_label(["2009-02-15"])[0] == pd.Timestamp("2009-03-02")
    assert md.step_label(["2009-03-02"])[0] == pd.Timestamp("2009-03-02")  # a step date stands for itself
    assert md.step_label(["2009-03-15"])[0] == pd.Timestamp("2009-03-30")


# ---------------------------------------------------------------------------
# Step returns
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("day", DAYS)
def test_step_returns_are_the_product_of_daily_returns(market, day):
    md = market.for_day(day)
    steps, d = md.monthly.index, md.daily
    for j in range(1, len(steps)):
        span = d[(d.index > steps[j - 1]) & (d.index <= steps[j])]
        expected = (1.0 + span.fillna(0.0)).prod() - 1.0
        got = md.monthly.iloc[j]
        ok = got.notna()
        np.testing.assert_allclose(got[ok], expected[ok], rtol=1e-12, atol=1e-15)


@pytest.mark.parametrize("day", DAYS)
def test_step_returns_match_price_levels(synthetic_universe, market, day):
    md = market.for_day(day)
    for fund, s in synthetic_universe.items():
        level = s.price.asof(md.monthly.index)  # last price on or before each step
        expected = level / level.shift(1) - 1.0
        got = md.monthly[fund]
        ok = got.notna()
        np.testing.assert_allclose(got[ok], expected[ok], rtol=1e-10)


@pytest.mark.parametrize("day", DAYS)
def test_span_counts_only_if_fund_had_data_by_previous_step(synthetic_universe, market, day):
    md = market.for_day(day)
    steps = md.monthly.index
    for fund, s in synthetic_universe.items():
        had = pd.Series(steps >= s.returns.index[0], index=steps).shift(1, fill_value=False)
        assert (md.monthly[fund].notna() == had).all(), fund
    # DDD starts mid-June 2003: its first return is the span after the first step it has data by
    start = synthetic_universe["DDD"].returns.index[0]
    assert md.monthly["DDD"].first_valid_index() == steps[steps >= start][1]


def test_wiped_out_fund_stays_at_zero():
    days = pd.bdate_range("2000-01-03", "2001-12-31")
    r = pd.Series(0.001, index=days)
    r.loc["2000-06-20"] = -1.0
    r.loc[r.index > "2000-06-20"] = 0.0
    mkt = prepare_market({"W": splice("W", [("W", r)])}, {"W": 3})
    for md in (mkt, mkt.for_day(15)):
        m = md.monthly["W"].dropna()
        wiped = m.index[m == -1.0]
        assert len(wiped) == 1 and wiped[0] >= pd.Timestamp("2000-06-20")
        assert (m[m.index > wiped[0]] == 0.0).all()


def test_intramonth_growth_ends_at_the_step_return(market):
    md = market.for_day(15)
    G = intramonth_growth(md, ["AAA", "DDD"])
    m = md.monthly[["AAA", "DDD"]].to_numpy()
    ok = ~np.isnan(m).any(axis=1)
    np.testing.assert_allclose(G[ok, -1, :], 1 + m[ok], rtol=1e-10)


# ---------------------------------------------------------------------------
# Runs on a contribution day
# ---------------------------------------------------------------------------
def test_single_run_on_a_contribution_day(market):
    md = market.for_day(15)
    res = run_single(md, WEIGHTS, "2004-03-31", 4, SCHED, Calendar("yearly"))
    i = md.monthly.index.get_loc(md.step_label(["2004-03-31"])[0])
    assert res.dates.equals(md.monthly.index[i:i + 49])
    assert res.step_day == 15
    assert res.contributed[-1] == pytest.approx(SCHED.total(48))  # still 12 contributions a year
    assert ((res.dates.day >= 15) & (res.dates.day <= 21)).all()  # the 15th, or the next trading day


@pytest.mark.parametrize("day", [1, 15, 28])
@pytest.mark.parametrize("real", [False, True])
def test_rolling_drawdowns_match_daily_path(market_cpi, day, real):
    md = market_cpi.for_day(day)
    results = run_rolling(md, {"lev": WEIGHTS}, RULES, 3, SCHED, real=real)
    for rule in RULES:
        rows = results[results.rule == repr(rule)]
        for row in (rows.iloc[0], rows.iloc[len(rows) // 2], rows.iloc[-1]):
            single = run_single(md, WEIGHTS, row.start, 3, SCHED, rule, real=real)
            s = summarize(single, SCHED).iloc[0]
            for col in ["final_value", "multiple", "irr", "twr_cagr", "peak_leverage"]:
                assert row[col] == pytest.approx(s[col], rel=1e-10), col
            path = daily_path(market_cpi, single)  # month-end market in: the result's day is used
            assert row["max_drawdown"] == pytest.approx(max_drawdown(path["nav"].to_numpy()), abs=1e-12)
            assert row["end"] == single.dates[-1]
            # the daily path lands on the engine's pre-trade NAV on every step date
            np.testing.assert_allclose(path["nav"].loc[single.dates[1:]].to_numpy(), single.nav[0, 1:], rtol=1e-10)


def test_rolling_with_withdrawals_on_a_contribution_day(market_cpi):
    md = market_cpi.for_day(10)
    res = run_rolling(md, {"lev": WEIGHTS}, RULES, 4, WD)
    row = res[res.rule == repr(BuyOnly())].iloc[5]
    single = run_single(md, WEIGHTS, row.start, 4, WD, BuyOnly())
    assert row["total_withdrawn"] == pytest.approx(single.total_withdrawn[0], rel=1e-10)
    assert row["final_value"] == pytest.approx(single.value[0, -1], rel=1e-10)
    # fixed_rate amounts rise with the span inflation on each anniversary
    s = single.withdraw_start
    pi = md.inflation_windows([row.start], 48)[0]
    w = single.withdrawn[0]
    assert not single.depleted[0]
    assert w[s + 12] / w[s] == pytest.approx(np.prod(1 + pi[s:s + 12]), rel=1e-12)


def test_sweep_and_paths_on_a_contribution_day(market_cpi):
    md = market_cpi.for_day(15)
    rolled = run_rolling(md, {"lev": WEIGHTS}, [BuyOnly()], 4, WD)
    sweep = success_by_rate(md, {"lev": WEIGHTS}, [BuyOnly()], 4, WD, [0.06])
    assert sweep["success"].iloc[0] == pytest.approx(rolled["success"].mean())
    starts, res = value_paths(md, WEIGHTS, BuyOnly(), 4, WD)
    assert starts.equals(pd.DatetimeIndex(rolled["start"]))
    np.testing.assert_allclose(res.value[:, -1], rolled["final_value"], rtol=1e-12)


def test_crash_overlap_on_a_contribution_day(market):
    md = market.for_day(15)
    crashes = {"inside": {"start": "2005-03-01", "end": "2005-06-30"}}
    out = crash_overlap(md, {"two": {"AAA": 60, "BBB": 40}}, 3, crashes)
    starts = md.valid_starts(["AAA", "BBB"], 36)
    ends = md.monthly.index[md.monthly.index.get_indexer(starts) + 36]
    assert ((ends - starts).days > 1080).all() and ((ends - starts).days < 1110).all()
    expected = int(((starts < pd.Timestamp("2005-06-30")) & (ends > pd.Timestamp("2005-03-01"))).sum())
    assert out.loc["two", "windows"] == len(starts) and out.loc["two", "inside"] == expected


def test_contribution_day_changes_results_a_little(market):
    a = run_rolling(market, {"lev": WEIGHTS}, [BuyOnly()], 3, SCHED)
    b = run_rolling(market.for_day(15), {"lev": WEIGHTS}, [BuyOnly()], 3, SCHED)
    assert abs(len(a) - len(b)) <= 2
    ratio = b["final_value"].median() / a["final_value"].median()
    assert ratio != 1.0 and 0.9 < ratio < 1.1


# ---------------------------------------------------------------------------
# Inflation per step span
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("day", [1, 15, 28])
def test_span_inflation_is_pro_rata_by_trading_days(synthetic_universe, market_cpi, day):
    md = market_cpi.for_day(day)
    cal = calendar(synthetic_universe)
    n_days = pd.Series(1, index=cal).groupby(month_end_label(cal)).size()
    pi_m = market_cpi.inflation  # calendar months (month-end market)
    steps = md.monthly.index
    checked = 0
    for j in range(1, len(steps)):
        days = cal[(cal > steps[j - 1]) & (cal <= steps[j])]
        months = month_end_label(days)
        if months[-1] > pi_m.index[-1]:
            continue
        expected = np.prod([(1 + pi_m[m]) ** (1 / n_days[m]) for m in months]) - 1
        assert md.inflation.iloc[j] == pytest.approx(expected, rel=1e-12, abs=1e-13)  # ~22 rounded products
        checked += 1
    assert checked > 100
    # the CPI rise over 12 steps compounds the 12 spans
    j = 40
    year = np.prod(1 + md.inflation.iloc[j + 1:j + 13])
    assert year == pytest.approx(1 + md.cumulative_inflation([steps[j]], 12)[0], rel=1e-12)


def test_unfinished_month_assumes_every_weekday_trades(market_cpi):
    md = market_cpi.for_day(1)  # the last step is 1 Dec 2009; December's CPI is a fallback month
    dec = md.daily_inflation[md.daily_inflation.index >= "2009-12-01"]
    weekdays = len(pd.bdate_range("2009-12-01", "2009-12-31"))
    assert dec.iloc[0] == pytest.approx((1 + 0.025) ** (1 / 12 / weekdays) - 1, rel=1e-12)
    assert pd.Timestamp("2009-12-31") in md.inflation_filled


def test_zero_inflation_real_equals_nominal_exactly(synthetic_universe):
    cpi = pd.Series(100.0, index=pd.date_range("1999-12-01", "2010-12-01", freq="MS"))
    md = prepare_market(synthetic_universe, {"DDD": 3}, cpi).for_day(15)
    pd.testing.assert_frame_equal(md.real().monthly, md.monthly, check_exact=True)
    pd.testing.assert_frame_equal(md.real().daily, md.daily, check_exact=True)
    nom = run_rolling(md, {"lev": WEIGHTS}, RULES, 3, SCHED)
    real = run_rolling(md, {"lev": WEIGHTS}, RULES, 3, SCHED, real=True).drop(columns="inflation")
    pd.testing.assert_frame_equal(real, nom, check_exact=True)


def test_real_daily_returns_compound_to_real_step_returns(market_cpi):
    md = market_cpi.for_day(15).real()
    steps, d = md.monthly.index, md.daily
    for j in range(1, len(steps), 7):
        span = d[(d.index > steps[j - 1]) & (d.index <= steps[j])]
        got = md.monthly.iloc[j]
        ok = got.notna()
        np.testing.assert_allclose(got[ok], ((1 + span.fillna(0.0)).prod() - 1)[ok], rtol=1e-10, atol=1e-14)


def test_asset_returning_inflation_has_flat_real_nav(market_cpi, synthetic_cpi):
    """A fund whose daily return is each day's share of CPI inflation: real step returns are 0."""
    md = market_cpi.for_day(15)
    universe = {"INF": splice("INF", [("INF", md.daily_inflation.rename("INF"))])}
    mk = prepare_market(universe, cpi=synthetic_cpi, inflation_fallback=0.025).for_day(15)
    assert mk.monthly.index.equals(md.monthly.index)
    real = mk.real().monthly["INF"].dropna()
    np.testing.assert_allclose(real, 0.0, atol=1e-13)
    res = run_single(mk, {"INF": 100}, "2002-01-31", 5, SCHED, NoRebalance(), real=True)
    np.testing.assert_allclose(res.nav[0], 1.0, rtol=1e-12)


# ---------------------------------------------------------------------------
# Labels, takeaway and table
# ---------------------------------------------------------------------------
def test_contribution_day_words():
    from bt import glossary

    assert [glossary.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 23, 28)] == [
        "1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "23rd", "28th"]
    assert glossary.contribution_day_label(None) == "Month-end" and glossary.contribution_day_label(15) == "Day 15"
    assert glossary.contribution_day_phrase(None) == "at each month-end"
    assert glossary.contribution_day_phrase(2) == "on the first trading day on or after the 2nd of each month"
    assert glossary.contribution_day_hint(21) == "First trading day on or after the 21st"
    assert "12 a year" in glossary.TERMS["contribution_day"].help


def test_contribution_days_takeaway():
    from bt.narrative import contribution_days

    sums = {"Month-end": {"final_value": 100_000.0, "irr": 0.071},
            "Day 1": {"final_value": 101_500.0, "irr": 0.072},
            "Day 15": {"final_value": 99_000.0, "irr": 0.070}}
    text = contribution_days(sums)
    assert "$99,000 (Day 15) to $101,500 (Day 1)" in text and "2.5% apart" in text
    assert "IRRs from 7.0% to 7.2%" in text
    assert contribution_days({"Month-end": sums["Month-end"]}) == ""
    same = contribution_days({k: {"final_value": 100_000.0 + i, "irr": 0.07} for i, k in enumerate(sums)})
    assert "almost no difference" in same


def test_contribution_days_takeaway_with_withdrawals():
    from bt.narrative import contribution_days

    sums = {"Month-end": {"final_value": 0.0, "irr": -0.01, "success": 0.0},
            "Day 1": {"final_value": 5_000.0, "irr": 0.01, "success": 1.0},
            "Day 15": {"final_value": 0.0, "irr": -0.02, "success": 0.0}}
    text = contribution_days(sums)
    assert "ran out with Month-end and Day 15 but lasted with the other days" in text
    assert "apart" not in text  # no ratio against a zero final value


def test_results_table_names_its_first_column_and_skips_missing_swatches():
    from bt.charts import results_table_html

    rows = [{"name": "Month-end", "hint": "The month's last trading day", "final_value": 1e5, "vs_month_end": 0.0},
            {"name": "Day 15", "hint": "First trading day on or after the 15th", "final_value": 1.02e5,
             "vs_month_end": 0.02}]
    html = results_table_html(rows, ["final_value", "vs_month_end"], first_col="Contribution day")
    assert ">Contribution day</th>" in html and "ep-swatch" not in html
    assert "same" in html and "+2.0%" in html
