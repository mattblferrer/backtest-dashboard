"""Offline tests for caching, return conversion and splicing."""
import os
import time

import numpy as np
import pandas as pd
import pytest

from bt.data import cached, ff_to_decimal, price_to_returns, splice


# ---------------------------------------------------------------------------
# Return conversion
# ---------------------------------------------------------------------------
def test_price_to_returns_basic():
    p = pd.Series([100.0, 110.0, 99.0], index=pd.bdate_range("2020-01-01", periods=3))
    r = price_to_returns(p)
    assert list(r.index) == list(p.index[1:])
    assert r.to_numpy() == pytest.approx([0.10, -0.10])


def test_price_to_returns_adds_dividend_yield_per_trading_day():
    p = pd.Series([100.0, 100.0, 100.0], index=pd.bdate_range("2020-01-01", periods=3))
    r = price_to_returns(p, dividend_yield=0.0252)
    assert r.to_numpy() == pytest.approx([0.0001, 0.0001])


def test_ff_to_decimal_converts_percent_missing_and_period_index():
    idx = pd.period_range("2020-01-01", periods=3, freq="D")
    df = pd.DataFrame({"SMALL HiBM": [1.5, -99.99, -0.25]}, index=idx)
    out = ff_to_decimal(df)
    assert isinstance(out.index, pd.DatetimeIndex)
    assert out["SMALL HiBM"].iloc[0] == pytest.approx(0.015)
    assert np.isnan(out["SMALL HiBM"].iloc[1])
    assert out["SMALL HiBM"].iloc[2] == pytest.approx(-0.0025)


# ---------------------------------------------------------------------------
# Splicing
# ---------------------------------------------------------------------------
@pytest.fixture
def chain(synthetic_prices):
    """Real fund AAA launches in 2006; proxy BBB from 2003; proxy CCC from the start (2000)."""
    real_price = synthetic_prices["AAA"]["2006-01-02":]
    proxy1 = price_to_returns(synthetic_prices["BBB"]["2003-01-01":])
    proxy2 = price_to_returns(synthetic_prices["CCC"])
    return real_price, proxy1, proxy2


def test_splice_price_matches_real_fund_from_launch(chain):
    real_price, proxy1, proxy2 = chain
    s = splice("FUND", [("REAL", price_to_returns(real_price)), ("P1", proxy1), ("P2", proxy2)], anchor_price=real_price)
    common = real_price.index
    np.testing.assert_allclose(s.price.reindex(common).to_numpy(), real_price.to_numpy(), rtol=1e-10)


def test_splice_uses_proxy_returns_before_boundary(chain):
    real_price, proxy1, proxy2 = chain
    real_r = price_to_returns(real_price)
    s = splice("FUND", [("REAL", real_r), ("P1", proxy1), ("P2", proxy2)], anchor_price=real_price)

    p1_part = s.returns[(s.returns.index >= proxy1.index[0]) & (s.returns.index < real_r.index[0])]
    pd.testing.assert_series_equal(p1_part, proxy1.reindex(p1_part.index), check_names=False)
    p2_part = s.returns[s.returns.index < proxy1.index[0]]
    pd.testing.assert_series_equal(p2_part, proxy2.reindex(p2_part.index), check_names=False)
    real_part = s.returns[s.returns.index >= real_r.index[0]]
    pd.testing.assert_series_equal(real_part, real_r, check_names=False)


def test_splice_records_boundaries_oldest_first(chain):
    real_price, proxy1, proxy2 = chain
    real_r = price_to_returns(real_price)
    s = splice("FUND", [("REAL", real_r), ("P1", proxy1), ("P2", proxy2)], anchor_price=real_price)

    assert [(b.proxy, b.real) for b in s.boundaries] == [("P2", "P1"), ("P1", "REAL")]
    assert s.boundaries[1].real_start == real_r.index[0]
    assert s.boundaries[1].proxy_end < s.boundaries[1].real_start
    # The proxy covers the real fund's first price date, so the anchor lands on it.
    assert s.boundaries[1].proxy_end == real_price.index[0]
    assert [seg[0] for seg in s.segments] == ["P2", "P1", "REAL"]
    assert [seg[2] for seg in s.segments[:-1]] == [b.proxy_end for b in s.boundaries]
    assert [seg[1] for seg in s.segments[1:]] == [b.real_start for b in s.boundaries]
    assert s.returns.index.is_monotonic_increasing and s.returns.index.is_unique


def test_splice_skips_proxy_with_no_earlier_history(chain):
    real_price, proxy1, _ = chain
    late_proxy = proxy1["2007-01-01":]
    s = splice("FUND", [("REAL", price_to_returns(real_price)), ("LATE", late_proxy)], anchor_price=real_price)
    assert s.boundaries == []
    assert s.start == real_price.index[1]


def test_splice_without_anchor_starts_at_100(chain):
    _, proxy1, _ = chain
    s = splice("X", [("P1", proxy1)])
    assert s.price.iloc[0] == pytest.approx(100.0 * (1 + proxy1.iloc[0]))


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------
def _series():
    return pd.Series([1.0, 2.0, 3.0], index=pd.bdate_range("2020-01-01", periods=3), name="x")


def test_cache_round_trip_and_reuse(tmp_path):
    calls = []

    def fetch():
        calls.append(1)
        return _series()

    a = cached("k", fetch, directory=tmp_path, max_age_hours=24)
    b = cached("k", fetch, directory=tmp_path, max_age_hours=24)
    assert len(calls) == 1
    np.testing.assert_array_equal(a.to_numpy(), b.to_numpy())
    assert list(a.index) == list(b.index)


def test_cache_refetches_when_stale_or_forced(tmp_path):
    calls = []

    def fetch():
        calls.append(1)
        return _series()

    cached("k", fetch, directory=tmp_path, max_age_hours=24)
    path = next(tmp_path.glob("*.parquet"))
    old = time.time() - 48 * 3600
    os.utime(path, (old, old))
    cached("k", fetch, directory=tmp_path, max_age_hours=24)
    cached("k", fetch, directory=tmp_path, max_age_hours=24, refresh=True)
    assert len(calls) == 3


def test_cache_falls_back_to_stale_copy_on_fetch_error(tmp_path):
    cached("k", _series, directory=tmp_path, max_age_hours=24)

    def broken():
        raise ConnectionError("offline")

    s = cached("k", broken, directory=tmp_path, refresh=True)
    assert s.to_numpy() == pytest.approx([1.0, 2.0, 3.0])


def test_cache_raises_without_copy(tmp_path):
    def broken():
        raise ConnectionError("offline")

    with pytest.raises(ConnectionError):
        cached("missing", broken, directory=tmp_path)


def test_cache_key_with_caret_is_safe(tmp_path):
    cached("yahoo_^GSPC", _series, directory=tmp_path)
    assert [p.name for p in tmp_path.glob("*.parquet")] == ["yahoo__GSPC.parquet"]
