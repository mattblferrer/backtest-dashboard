"""Shared offline fixtures. No test here touches the network."""
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from bt.data import price_to_returns, splice
from bt.engine import prepare_market

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def settings() -> dict:
    return yaml.safe_load((ROOT / "config" / "settings.yaml").read_text())


@pytest.fixture(scope="session")
def portfolios() -> dict:
    return yaml.safe_load((ROOT / "config" / "portfolios.yaml").read_text())


@pytest.fixture
def business_days() -> pd.DatetimeIndex:
    """About 10 years of weekday dates."""
    return pd.bdate_range("2000-01-03", "2009-12-31")


@pytest.fixture
def synthetic_prices(business_days) -> pd.DataFrame:
    """Deterministic daily prices for 4 fake assets (geometric random walk, fixed seed).

    Each asset gets a different drift and volatility; AAA is low-vol, DDD is high-vol like a 3x fund.
    """
    rng = np.random.default_rng(42)
    n = len(business_days)
    params = {  # annual drift, annual vol
        "AAA": (0.05, 0.05),
        "BBB": (0.08, 0.16),
        "CCC": (0.10, 0.22),
        "DDD": (0.20, 0.60),
    }
    cols = {}
    for name, (mu, sigma) in params.items():
        daily = rng.normal(mu / 252, sigma / np.sqrt(252), n)
        cols[name] = 100.0 * np.cumprod(1.0 + daily)
    return pd.DataFrame(cols, index=business_days)


@pytest.fixture
def constant_return_prices(business_days) -> pd.Series:
    """One asset growing at exactly 0.03% per trading day, starting at 100."""
    r = 0.0003
    return pd.Series(100.0 * (1.0 + r) ** np.arange(len(business_days)), index=business_days, name="CONST")


@pytest.fixture
def synthetic_universe(synthetic_prices) -> dict:
    """Spliced series: AAA/BBB from 2000, 3x DDD from mid-June 2003, data cut mid-Dec 2009."""
    universe = {}
    for name in ["AAA", "BBB", "DDD"]:
        p = synthetic_prices[name]
        if name == "DDD":
            p = p["2003-06-17":]  # starts mid-month
        p = p.drop(p.index[::37])  # sparse missing days: calendars differ between funds
        universe[name] = splice(name, [(name, price_to_returns(p))], anchor_price=p)
    # cut the data mid-month so the last month is incomplete
    for s in universe.values():
        s.returns = s.returns[:"2009-12-15"]
        s.price = s.price[:"2009-12-15"]
    return universe


@pytest.fixture
def market(synthetic_universe):
    """Synthetic MarketData (no CPI): see `synthetic_universe`."""
    return prepare_market(synthetic_universe, {"DDD": 3})


@pytest.fixture
def synthetic_cpi() -> pd.Series:
    """Monthly CPI levels labelled FRED-style (first of the month), Dec 1999 to Jun 2009.

    Inflation varies month to month (including deflation); the last few months of the
    market data (Jul-Nov 2009) are "not yet published".
    """
    rng = np.random.default_rng(7)
    idx = pd.date_range("1999-12-01", "2009-06-01", freq="MS")
    pi = rng.normal(0.0025, 0.003, len(idx))
    pi[0] = 0.0
    return pd.Series(100.0 * np.cumprod(1.0 + pi), index=idx, name="CPIAUCNS")


@pytest.fixture
def market_cpi(synthetic_universe, synthetic_cpi):
    """Synthetic MarketData with CPI attached (real mode available)."""
    return prepare_market(synthetic_universe, {"DDD": 3}, synthetic_cpi, inflation_fallback=0.025)
