"""A fund whose newer prices can't be downloaded: its history ends early instead of going flat. Offline."""
import gc
import weakref

import pandas as pd
import pytest

from bt import data
from bt.engine import MAX_DAY_MARKETS, ContributionSchedule, _step_market, prepare_market
from bt.montecarlo import history_pool
from bt.rolling import run_rolling
from bt.rules import NoRebalance

CUT = pd.Timestamp("2009-09-15")  # the other funds' prices run through 15 Dec 2009


@pytest.fixture
def stale(synthetic_universe, synthetic_cpi):
    """The synthetic market with fund BBB's prices stopping in mid-September 2009."""
    s = synthetic_universe["BBB"]
    s.returns, s.price = s.returns[:CUT], s.price[:CUT]
    return prepare_market(synthetic_universe, {"DDD": 3}, synthetic_cpi)


def test_months_after_a_funds_last_price_have_no_return(market, stale):
    before = stale.monthly.index <= "2009-08-31"
    pd.testing.assert_series_equal(stale.monthly["BBB"][before], market.monthly["BBB"][before])
    assert stale.monthly["BBB"][~before].isna().all(), "September is only half there, so it doesn't count"
    pd.testing.assert_frame_equal(stale.monthly[["AAA", "DDD"]], market.monthly[["AAA", "DDD"]])


@pytest.mark.parametrize("day", [1, 15, 28])
@pytest.mark.parametrize("real", [False, True])
def test_contribution_day_markets_stop_at_the_last_step_reached(market_cpi, stale, day, real):
    got, want = (m.for_day(day).for_mode(real).monthly["BBB"] for m in (stale, market_cpi))
    last = stale.daily["BBB"].last_valid_index()
    pd.testing.assert_series_equal(got[got.index <= last], want[want.index <= last])
    assert got[got.index > last].isna().all() and (got.index > last).any()


def test_stopped_names_the_fund_and_its_last_price(market, stale):
    last = stale.daily["BBB"].last_valid_index()
    assert last <= CUT and (CUT - last).days < 5
    assert stale.stopped() == stale.for_day(15).stopped() == stale.real().stopped() == {"BBB": last}
    assert market.stopped() == market.for_day(15).stopped() == {}


def test_a_gap_of_a_day_at_the_end_is_not_a_stop(market):
    """The last, unfinished month is dropped, so prices that arrive a day late there don't matter."""
    assert market.monthly.index[-1] == pd.Timestamp("2009-11-30")
    assert market.monthly.iloc[-1].notna().all()


def test_windows_and_paths_use_only_months_with_prices(market, stale):
    sched = ContributionSchedule(1_000, 100)
    mix = {"AAA": 50, "BBB": 50}
    want, got = (run_rolling(m, {"mix": mix}, [NoRebalance()], 3, sched) for m in (market, stale))
    assert got["end"].max() == pd.Timestamp("2009-08-31") and want["end"].max() == pd.Timestamp("2009-11-30")
    pd.testing.assert_frame_equal(got, want[want["end"] <= "2009-08-31"].reset_index(drop=True))
    assert stale.monthly.index[history_pool(stale, ["BBB"])[-1]] == pd.Timestamp("2009-08-31")


def test_only_the_last_used_contribution_days_stay_built(market_cpi):
    kept = market_cpi.for_day(15)
    for day in range(1, 29):
        market_cpi.for_day(day).real()
        assert market_cpi.for_day(15) is kept, "a day in use isn't dropped"
    assert len(market_cpi._days) == MAX_DAY_MARKETS
    gc.disable()  # dropped markets must go right away, not when Python next looks for reference cycles
    try:
        dropped = weakref.ref(market_cpi.for_day(next(iter(market_cpi._days))).real())
        for day in range(1, MAX_DAY_MARKETS + 2):
            market_cpi.for_day(day)
        assert dropped() is None
    finally:
        gc.enable()
    pd.testing.assert_frame_equal(market_cpi.for_day(1).monthly, _step_market(market_cpi, 1).monthly)


# ---------------------------------------------------------------------------
# Failed downloads
# ---------------------------------------------------------------------------
def test_a_failed_download_is_not_repeated_straight_away(tmp_path, monkeypatch):
    s = pd.Series([1.0, 2.0], index=pd.date_range("2024-01-01", periods=2))
    data.cached("k", lambda: s, directory=tmp_path)
    calls = []

    def offline():
        calls.append(1)
        raise OSError("offline")

    def get(**kw):
        return data.cached("k", offline, directory=tmp_path, max_age_hours=0.0, **kw)

    for _ in range(5):
        pd.testing.assert_series_equal(get(), s, check_names=False, check_freq=False)
    assert len(calls) == 1
    get(refresh=True)
    assert len(calls) == 2, "asking for a refresh always tries"
    now = data.time.monotonic()
    monkeypatch.setattr(data.time, "monotonic", lambda: now + 3600)
    get()
    assert len(calls) == 3, "and so does waiting"


def test_a_download_that_works_again_is_used(tmp_path):
    old = pd.Series([1.0], index=pd.date_range("2024-01-01", periods=1))
    new = pd.Series([1.0, 2.0], index=pd.date_range("2024-01-01", periods=2))
    data.cached("k", lambda: old, directory=tmp_path)
    data.cached("k", lambda: 1 / 0, directory=tmp_path, refresh=True)
    assert len(data.cached("k", lambda: new, directory=tmp_path, refresh=True)) == 2
    assert not [p for p in data._failed if p.parent == tmp_path]
