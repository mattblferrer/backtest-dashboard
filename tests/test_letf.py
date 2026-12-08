"""Offline tests for the LETF formula and the tracking report."""
import numpy as np
import pandas as pd
import pytest

from bt.data import price_to_returns
from bt.letf import align_rate, simulate_letf, tracking_report


def test_leverage_one_zero_costs_reproduces_index(synthetic_prices):
    r = price_to_returns(synthetic_prices["BBB"])
    sim = simulate_letf(r, leverage=1.0)
    np.testing.assert_allclose(sim.to_numpy(), r.to_numpy(), rtol=0, atol=1e-15)


def test_leverage_one_ignores_borrow_cost(synthetic_prices):
    r = price_to_returns(synthetic_prices["BBB"])
    sim = simulate_letf(r, leverage=1.0, borrow_rate=0.05, borrow_spread=0.01)
    np.testing.assert_allclose(sim.to_numpy(), r.to_numpy(), atol=1e-15)


def test_zero_index_return_gives_cost_drag_only():
    idx = pd.bdate_range("2020-01-01", periods=5)
    r = pd.Series(0.0, index=idx)
    sim = simulate_letf(r, leverage=3, expense_ratio=0.0095, borrow_rate=0.02, borrow_spread=0.005)
    expected = -0.0095 / 252 - 2 * (0.02 + 0.005) / 252
    assert sim.to_numpy() == pytest.approx([expected] * 5)


def test_two_day_volatility_decay_by_hand():
    idx = pd.bdate_range("2020-01-01", periods=2)
    r = pd.Series([0.10, -0.10], index=idx)
    sim = simulate_letf(r, leverage=3)
    assert sim.to_numpy() == pytest.approx([0.30, -0.30])
    assert (1 + sim).prod() == pytest.approx(0.91)  # vs. index 0.99
    assert (1 + r).prod() == pytest.approx(0.99)


def test_borrow_rate_is_aligned_forward_filled_with_fallback():
    idx = pd.bdate_range("2020-01-06", periods=6)  # Mon..Mon
    rate = pd.Series([0.01, 0.02], index=[idx[1], idx[3]])  # starts on day 2, gap after day 4
    out = align_rate(rate, idx, fallback=0.05)
    assert out.to_numpy() == pytest.approx([0.05, 0.01, 0.01, 0.02, 0.02, 0.02])


def test_rate_series_feeds_daily_cost():
    idx = pd.bdate_range("2020-01-01", periods=3)
    r = pd.Series(0.0, index=idx)
    rate = pd.Series([0.0252, 0.0504, 0.0], index=idx)
    sim = simulate_letf(r, leverage=2, borrow_rate=rate)
    assert sim.to_numpy() == pytest.approx([-0.0001, -0.0002, 0.0])


def test_tracking_report_identical_series_is_zero(synthetic_prices):
    r = price_to_returns(synthetic_prices["DDD"])
    rep = tracking_report(r, r)
    assert rep.tracking_difference == pytest.approx(0.0, abs=1e-12)
    assert rep.tracking_error == pytest.approx(0.0, abs=1e-12)


def test_tracking_report_detects_constant_daily_drag(synthetic_prices):
    act = price_to_returns(synthetic_prices["DDD"])
    sim = act - 0.01 / 252  # ~1%/yr drag
    rep = tracking_report(sim, act)
    assert rep.tracking_difference < 0
    assert rep.tracking_difference == pytest.approx(-0.01 * (1 + rep.actual_cagr), rel=0.05)
    assert rep.tracking_error == pytest.approx(0.0, abs=1e-9)


def test_tracking_report_handles_missing_day_on_one_side(synthetic_prices):
    act = price_to_returns(synthetic_prices["CCC"])
    sim = act.drop(act.index[100])  # sim lacks a day: the levels must still line up
    rep = tracking_report(sim, act)
    assert rep.start == act.index[0]
    assert abs(rep.tracking_difference) < 0.01
