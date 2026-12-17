"""Download, cache and splice daily total-return series.

Pipeline:
    raw source (Yahoo price / Ken French returns / FRED rate)
      -> parquet cache in data/cache/
      -> daily total returns per source (`source_returns`)
      -> fund series spliced from its proxy chain (`build_fund`), with boundaries recorded

Inflation (CPI) is loaded here too: `load_cpi` and `monthly_inflation` give the monthly
CPI change on the engine's month-end labels, for the real-dollar mode.

Returns are the internal currency. Splicing uses proxy returns for every date
before the next link's first return, and the price index is rebuilt and scaled
so it matches the real fund's actual price from its launch date onward.
"""
from __future__ import annotations

import argparse
import logging
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from bt.config import cache_dir, downloads_allowed, load_settings

log = logging.getLogger(__name__)

TRADING_DAYS = 252
FF_MISSING = -99.99
_failed: dict[Path, float] = {}  # cache file -> when its download last failed (`time.monotonic`)


def month_end_label(dates) -> pd.DatetimeIndex:
    """Map dates to their calendar month-end label."""
    return pd.DatetimeIndex(dates).normalize() + pd.offsets.MonthEnd(0)


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Boundary:
    """Where one link of a proxy chain hands over to the next."""

    proxy: str
    real: str
    proxy_end: pd.Timestamp  # last date whose return comes from `proxy`
    real_start: pd.Timestamp  # first date whose return comes from `real`


@dataclass
class SplicedSeries:
    name: str
    returns: pd.Series  # daily total returns, decimal
    price: pd.Series  # price index rebuilt from returns; equals the real price from launch onward
    boundaries: list[Boundary] = field(default_factory=list)  # oldest first
    segments: list[tuple[str, pd.Timestamp, pd.Timestamp]] = field(default_factory=list)  # oldest first

    @property
    def start(self) -> pd.Timestamp:
        return self.returns.index[0]

    @property
    def end(self) -> pd.Timestamp:
        return self.returns.index[-1]


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------
def _cache_file(key: str, directory: Path) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", key)
    return directory / f"{safe}.parquet"


def _read_series(path: Path) -> pd.Series:
    df = pd.read_parquet(path)
    s = df.iloc[:, 0]
    s.index = pd.DatetimeIndex(s.index)
    return s


def _write_series(s: pd.Series, path: Path) -> None:
    # temp file + atomic replace: avoids half-written files and OneDrive lock races
    tmp = path.with_suffix(".tmp")
    s.rename("value").to_frame().to_parquet(tmp)
    os.replace(tmp, path)


def cached(
    key: str,
    fetch: Callable[[], pd.Series],
    *,
    refresh: bool = False,
    max_age_hours: float | None = None,
    directory: Path | None = None,
) -> pd.Series:
    """Return the cached series for `key`, re-fetching when stale or when `refresh` is set.

    If the fetch fails and a cached copy exists, the stale copy is returned with a warning, and used without
    trying again for settings `cache.retry_minutes`: one load reads some series ten times. When downloads
    are off (a published snapshot is in use), the cached copy is returned whatever its age.
    """
    settings = load_settings()
    cfg = settings["cache"]
    directory = directory or cache_dir(settings)
    max_age_hours = cfg["max_age_hours"] if max_age_hours is None else max_age_hours
    path = _cache_file(key, directory)

    if not downloads_allowed():
        if path.exists():
            return _read_series(path)
        raise RuntimeError(f"no cached data for {key}, and downloads are off")

    if path.exists() and not refresh:
        age_h = (time.time() - path.stat().st_mtime) / 3600
        just_failed = path in _failed and time.monotonic() - _failed[path] < cfg["retry_minutes"] * 60
        if age_h < max_age_hours or just_failed:
            return _read_series(path)

    try:
        s = fetch()
    except Exception as exc:  # network errors, rate limits, schema changes
        if path.exists():
            log.warning("fetch failed for %s (%s); using stale cache", key, exc)
            _failed[path] = time.monotonic()
            return _read_series(path)
        raise
    if s is None or len(s) == 0:
        raise RuntimeError(f"fetch returned no data for {key}")
    s = s.sort_index()
    _write_series(s, path)
    _failed.pop(path, None)
    return s


# ---------------------------------------------------------------------------
# Raw fetchers (network)
# ---------------------------------------------------------------------------
def _fetch_yahoo(ticker: str) -> pd.Series:
    import yfinance as yf

    df = yf.download(ticker, period="max", auto_adjust=True, progress=False, actions=False, threads=False)
    if df is None or df.empty:
        raise RuntimeError(f"yfinance returned no data for {ticker}")
    close = df["Close"]
    if isinstance(close, pd.DataFrame):  # MultiIndex columns (field, ticker)
        close = close.iloc[:, 0]
    idx = pd.DatetimeIndex(close.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    close = pd.Series(close.to_numpy(dtype=float), index=idx.normalize().as_unit("ns"), name=ticker)
    close = close[~close.index.duplicated(keep="last")].dropna()
    return close[close > 0]


def ff_to_decimal(df: pd.DataFrame) -> pd.DataFrame:
    """Ken French tables are in percent with -99.99 for missing values."""
    out = df.astype(float).where(df.astype(float) > FF_MISSING + 1e-9) / 100.0
    if isinstance(out.index, pd.PeriodIndex):
        out.index = out.index.to_timestamp()
    out.index = pd.DatetimeIndex(out.index).as_unit("ns")
    return out


def _fetch_fama_french(dataset: str, column: str) -> pd.Series:
    import pandas_datareader.data as web

    tables = web.DataReader(dataset, "famafrench", start="1900-01-01")
    df = ff_to_decimal(tables[0])  # table 0 = value-weighted returns (or the factors)
    return df[column].dropna().rename(f"{dataset}:{column}")


def _fetch_fred(series_id: str, start: str = "1900-01-01", scale: float = 0.01) -> pd.Series:
    """FRED series times `scale` (default: annualized percent -> decimal; use 1.0 for index levels)."""
    import pandas_datareader.data as web

    df = web.DataReader(series_id, "fred", start=start)
    s = df[series_id].astype(float) * scale
    s.index = pd.DatetimeIndex(s.index).as_unit("ns")
    return s.dropna().rename(series_id)


# ---------------------------------------------------------------------------
# Cached loaders
# ---------------------------------------------------------------------------
def load_yahoo(ticker: str, refresh: bool = False) -> pd.Series:
    """Daily adjusted close (dividends reinvested for funds; price-only for ^ indexes)."""
    return cached(f"yahoo_{ticker}", lambda: _fetch_yahoo(ticker), refresh=refresh)


def load_fama_french(dataset: str, column: str, refresh: bool = False) -> pd.Series:
    """Daily returns, decimal."""
    return cached(f"ff_{dataset}_{column}", lambda: _fetch_fama_french(dataset, column), refresh=refresh)


def load_fred(series_id: str, refresh: bool = False) -> pd.Series:
    """FRED rate series as an annual decimal (gaps not filled)."""
    return cached(f"fred_{series_id}", lambda: _fetch_fred(series_id), refresh=refresh)


def splice_rates(daily: pd.Series, monthly: pd.Series | None) -> pd.Series:
    """A daily rate series with an older monthly series under it (decision D17).

    Monthly points (FRED labels each month by its first day) are used only for dates before
    the daily series begins; forward-filling (`bt.letf.align_rate`) then holds each monthly
    value through its month.
    """
    daily = daily.dropna()
    if monthly is None or monthly.dropna().empty:
        return daily
    monthly = monthly.dropna()
    older = monthly[monthly.index < daily.index[0]] if len(daily) else monthly
    return pd.concat([older, daily]).rename(daily.name)


def load_borrow_rate(settings: dict | None = None, refresh: bool = False) -> pd.Series:
    """T-bill rate (annual decimal): daily DTB3, with monthly TB3MS before DTB3 starts (1954)."""
    settings = settings or load_settings()
    cfg = settings["letf"]["borrow_rate"]
    daily = load_fred(cfg["fred_series"], refresh=refresh)
    monthly = load_fred(cfg["monthly_series"], refresh=refresh) if cfg.get("monthly_series") else None
    return splice_rates(daily, monthly)


# ---------------------------------------------------------------------------
# Bond funds' payouts (taxable accounts)
# ---------------------------------------------------------------------------
def _fetch_payouts(ticker: str) -> pd.Series:
    """Every distribution of a fund as a fraction of the price the day before, by ex-date."""
    import yfinance as yf

    df = yf.Ticker(ticker).history(period="max", auto_adjust=False, actions=True)
    if df is None or df.empty or "Dividends" not in df:
        raise RuntimeError(f"yfinance returned no distributions for {ticker}")
    idx = pd.DatetimeIndex(df.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    df.index = idx.normalize().as_unit("ns")
    paid = df["Dividends"] / df["Close"].shift(1)
    return paid[df["Dividends"] > 0].dropna().astype(float).rename(ticker)


def load_payouts(ticker: str, refresh: bool = False) -> pd.Series:
    return cached(f"payouts_{ticker}", lambda: _fetch_payouts(ticker), refresh=refresh)


def interest_tickers(fund: str, settings: dict) -> list[str]:
    """The Yahoo tickers whose payouts make up a bond fund's interest history, the fund itself first."""
    sources = [settings["sources"][key] for key in fund_chain(fund, settings)]
    return [src["ticker"] for src in sources if src["type"] == "yahoo"]


def payout_yield(payouts: pd.Series, window: int = 12, min_payments: int = 6) -> pd.Series:
    """Yearly yield by month-end from a monthly payer's distributions: 12 x the median of the last 12.

    The median ignores the capital-gain distributions mutual funds add some Decembers (VUSTX paid 14%
    in 1992), which Yahoo doesn't separate from interest. The first payments take the first yield known.
    """
    y = 12.0 * payouts.sort_index().rolling(window, min_periods=min_payments).median()
    y = y.bfill()
    return y.groupby(month_end_label(y.index)).last()


def load_interest(settings: dict | None = None, refresh: bool = False) -> pd.DataFrame:
    """Payout yield (annual decimal) by month-end for each fund in settings `tax.interest_history`.

    A fund's own payouts come first, then those of the older share classes in its proxy chain.
    """
    settings = settings or load_settings()
    out = {}
    for fund in settings["tax"].get("interest_history", []):
        series = None
        for ticker in interest_tickers(fund, settings):
            y = payout_yield(load_payouts(ticker, refresh))
            # Proxies only come before the fund's own payouts; they don't fill months it paid nothing.
            # A fund's first few payments are irregular, so the proxy's are used until the sixth.
            series = y if series is None else pd.concat([y[y.index < series.index[6]], series.iloc[6:]])
        out[fund] = series
    return pd.DataFrame(out).sort_index()


# ---------------------------------------------------------------------------
# Inflation (CPI)
# ---------------------------------------------------------------------------
def cpi_to_month_end(cpi: pd.Series) -> pd.Series:
    """FRED labels each month by its first day; relabel each value to that month's month-end."""
    out = cpi.dropna().astype(float)
    out.index = month_end_label(out.index)
    return out[~out.index.duplicated(keep="last")].sort_index()


def load_cpi(settings: dict | None = None, refresh: bool = False) -> pd.Series:
    """Monthly CPI index level (FRED `inflation.fred_series`), labeled by calendar month-end."""
    settings = settings or load_settings()
    series_id = settings["inflation"]["fred_series"]
    raw = cached(f"cpi_{series_id}", lambda: _fetch_fred(series_id, start="1900-01-01", scale=1.0), refresh=refresh)
    return cpi_to_month_end(raw)


def monthly_rate(annual: float) -> float:
    """Monthly rate that compounds to `annual` over 12 months."""
    return (1.0 + annual) ** (1.0 / 12.0) - 1.0


def monthly_inflation(
    cpi: pd.Series, index: pd.DatetimeIndex, fallback: float
) -> tuple[pd.Series, pd.DatetimeIndex, pd.DatetimeIndex]:
    """Monthly CPI change on `index` (month-end labels), plus which months were estimated.

    The change for month M is CPI[M] / CPI[M-1] - 1. Returns (inflation, filled, interpolated):
    - `filled`: months the CPI data doesn't reach (in practice the latest, not yet published
      ones) get the `fallback` annual rate spread evenly over 12 months.
    - `interpolated`: a month missing *inside* the series (e.g. October 2025, never published
      because of the US government shutdown) gets a geometrically interpolated CPI level, so
      the known change across the gap is kept exactly. Flagged: the gap months and the month after.
    """
    cpi = cpi_to_month_end(cpi)
    full = pd.date_range(cpi.index[0], cpi.index[-1], freq="ME")
    level = cpi.reindex(full)
    gap = level.isna()
    level = np.exp(np.log(level).interpolate(limit_area="inside"))
    change = level.pct_change(fill_method=None)
    touched = gap | gap.shift(1, fill_value=False)
    index = pd.DatetimeIndex(index)
    pi = change.reindex(index)
    interpolated = index[touched.reindex(index, fill_value=False).to_numpy() & pi.notna().to_numpy()]
    filled = index[pi.isna().to_numpy()]
    pi = pi.fillna(monthly_rate(fallback)).rename("inflation")
    return pi, filled, interpolated


# ---------------------------------------------------------------------------
# Returns per source
# ---------------------------------------------------------------------------
def price_to_returns(price: pd.Series, dividend_yield: float = 0.0) -> pd.Series:
    """Daily simple returns; optionally add `dividend_yield / 252` per trading day (price-only indexes)."""
    r = price.dropna().pct_change().iloc[1:]
    if dividend_yield:
        r = r + dividend_yield / TRADING_DAYS
    return r


def _warn_outliers(name: str, r: pd.Series, limit: float = 0.5) -> None:
    bad = r[r.abs() > limit]
    if len(bad):
        log.warning("%s: %d daily returns beyond ±%.0f%% (first on %s)", name, len(bad), limit * 100, bad.index[0].date())


def source_returns(
    key: str,
    settings: dict | None = None,
    refresh: bool = False,
    *,
    include_dividends: bool = True,
) -> pd.Series:
    """Daily total returns (decimal) for a source defined under `sources` in settings.yaml."""
    settings = settings or load_settings()
    src = settings["sources"][key]
    kind = src["type"]
    if kind == "yahoo":
        r = price_to_returns(load_yahoo(src["ticker"], refresh))
    elif kind == "yahoo_index":
        dy = src.get("dividend_yield", 0.0) if include_dividends else 0.0
        r = price_to_returns(load_yahoo(src["ticker"], refresh), dy)
    elif kind == "fama_french":
        cols = src["columns"] if "columns" in src else [src["column"]]
        parts = [load_fama_french(src["dataset"], c, refresh) for c in cols]
        r = parts[0] if len(parts) == 1 else pd.concat(parts, axis=1, join="inner", sort=True).sum(axis=1)
    elif kind == "blend":
        r = blend_returns({f: build_fund(f, settings, refresh).returns for f in src["parts"]}, src["parts"])
    elif kind == "letf":
        from bt.letf import simulate_fund  # local import: letf depends on this module

        r = simulate_fund(src["fund"], settings, refresh)
    else:
        raise ValueError(f"unknown source type {kind!r} for {key}")
    r = r.rename(key)
    if kind != "letf":
        _warn_outliers(key, r)
    return r


def blend_returns(parts: dict[str, pd.Series], weights: dict[str, float]) -> pd.Series:
    """Daily returns of a mix rebalanced to fixed `weights` every day.

    Covers dates where every part has started and none has ended. On a day one part has
    no data (different exchange calendars) that part counts as unchanged.
    """
    total = float(sum(weights.values()))
    if abs(total - 1.0) > 1e-9:
        raise ValueError(f"blend weights must sum to 1 (got {total:g})")
    df = pd.concat({k: parts[k].dropna() for k in weights}, axis=1, sort=True)
    start = max(parts[k].dropna().index[0] for k in weights)
    end = min(parts[k].dropna().index[-1] for k in weights)
    df = df[(df.index >= start) & (df.index <= end)].fillna(0.0)
    w = pd.Series({k: float(v) for k, v in weights.items()})
    return (df[w.index] * w).sum(axis=1)


def source_price(key: str, settings: dict | None = None, refresh: bool = False) -> pd.Series | None:
    """Actual price series for Yahoo fund sources (used to anchor the spliced price index)."""
    settings = settings or load_settings()
    src = settings["sources"][key]
    if src["type"] == "yahoo":
        return load_yahoo(src["ticker"], refresh)
    return None


# ---------------------------------------------------------------------------
# Splicing
# ---------------------------------------------------------------------------
def splice(name: str, links: list[tuple[str, pd.Series]], anchor_price: pd.Series | None = None) -> SplicedSeries:
    """Splice daily return series, newest/real first, then proxies in fallback order.

    For each proxy, only its returns dated *before* the current spliced series' first
    return are used. If `anchor_price` is given (the real fund's price), the rebuilt
    price index is scaled to equal it on their first common date, so it matches the
    real fund from launch onward.
    """
    if not links:
        raise ValueError("splice needs at least one link")
    head_name, head = links[0]
    spliced = head.dropna().astype(float)
    if spliced.empty:
        raise ValueError(f"{name}: first link {head_name} has no data")
    covering = head_name
    segments = [(head_name, spliced.index[0], spliced.index[-1])]
    boundaries: list[Boundary] = []

    for proxy_name, proxy in links[1:]:
        proxy = proxy.dropna().astype(float)
        fill = proxy[proxy.index < spliced.index[0]]
        if fill.empty:
            log.info("%s: proxy %s adds no history before %s", name, proxy_name, spliced.index[0].date())
            continue
        boundaries.insert(0, Boundary(proxy_name, covering, fill.index[-1], spliced.index[0]))
        segments.insert(0, (proxy_name, fill.index[0], fill.index[-1]))
        spliced = pd.concat([fill, spliced])
        covering = proxy_name

    spliced = spliced.rename(name)
    levels = (1.0 + spliced).cumprod()
    if anchor_price is not None and len(anchor_price.dropna()):
        common = levels.index.intersection(anchor_price.dropna().index)
        if len(common) == 0:
            raise ValueError(f"{name}: anchor price shares no dates with spliced returns")
        d = common[0]
        if levels.loc[d] <= 0:
            raise ValueError(f"{name}: a proxy was wiped out before {d.date()}, so it can't be anchored to the real fund")
        levels = levels * (anchor_price.loc[d] / levels.loc[d])
    else:
        levels = levels * 100.0
    return SplicedSeries(name=name, returns=spliced, price=levels.rename(name), boundaries=boundaries, segments=segments)


def fund_chain(fund: str, settings: dict | None = None) -> list[str]:
    settings = settings or load_settings()
    chain = list(settings["funds"][fund]["chain"])
    if not settings.get("use_sp500tr", True):
        chain = [c for c in chain if c != "SP500TR"]
    return chain


def cached_first_date(fund: str, settings: dict | None = None) -> pd.Timestamp | None:
    """First date of a fund's own (real) price history, read from the cache only: never downloads.

    None if the fund's head source isn't a Yahoo ticker or hasn't been cached yet.
    """
    settings = settings or load_settings()
    src = settings["sources"][fund_chain(fund, settings)[0]]
    if src["type"] != "yahoo":
        return None
    path = _cache_file(f"yahoo_{src['ticker']}", cache_dir(settings))
    if not path.exists():
        return None
    try:
        return _read_series(path).index[0]
    except Exception:  # partly written or locked file: just leave the date out
        return None


def build_fund(fund: str, settings: dict | None = None, refresh: bool = False) -> SplicedSeries:
    settings = settings or load_settings()
    chain = fund_chain(fund, settings)
    links = [(key, source_returns(key, settings, refresh)) for key in chain]
    return splice(fund, links, anchor_price=source_price(chain[0], settings, refresh))


def build_universe(settings: dict | None = None, refresh: bool = False) -> dict[str, SplicedSeries]:
    settings = settings or load_settings()
    return {fund: build_fund(fund, settings, refresh) for fund in settings["funds"]}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _main() -> None:
    ap = argparse.ArgumentParser(description="Download/refresh cached data and print a summary.")
    ap.add_argument("--refresh", action="store_true", help="re-download everything, ignoring cache age")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    settings = load_settings()
    print(f"{'source':24s} {'first':>10s} {'last':>10s} {'rows':>7s}")
    for key in settings["sources"]:
        if settings["sources"][key]["type"] == "letf":
            continue
        r = source_returns(key, settings, refresh=args.refresh)
        print(f"{key:24s} {r.index[0].date()!s:>10s} {r.index[-1].date()!s:>10s} {len(r):7d}")
    rate = load_borrow_rate(settings, refresh=args.refresh)
    print(f"{'borrow rate (FRED)':24s} {rate.index[0].date()!s:>10s} {rate.index[-1].date()!s:>10s} {len(rate):7d}")
    cpi = load_cpi(settings, refresh=args.refresh)
    print(f"{'CPI (FRED)':24s} {cpi.index[0].date()!s:>10s} {cpi.index[-1].date()!s:>10s} {len(cpi):7d}")
    yoy = cpi.iloc[-1] / cpi.iloc[-13] - 1 if len(cpi) > 12 else np.nan
    print(f"  latest CPI month {cpi.index[-1]:%b %Y}, 12-month inflation {yoy:.2%}")

    for fund, y in load_interest(settings, refresh=args.refresh).items():
        y = y.dropna()
        print(f"{fund + ' payout yield':24s} {y.index[0].date()!s:>10s} {y.index[-1].date()!s:>10s} {len(y):7d}"
              f"  now {y.iloc[-1]:.2%}, highest {y.max():.2%}")

    print("\nSpliced funds:")
    for fund, s in build_universe(settings).items():
        chain = " <- ".join(f"{src} [{a.date()}..{b.date()}]" for src, a, b in reversed(s.segments))
        print(f"  {fund:5s} {s.start.date()} -> {s.end.date()}  {chain}")


if __name__ == "__main__":
    _main()
