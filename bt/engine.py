"""Monthly portfolio simulation with contributions and rebalancing rules.

Timeline for a run of n months starting at month-end t=0:
    t = 0       invest initial lump sum + first monthly contribution at target weights
    t = 1..n-1  apply month t's returns -> add contribution c[t] -> rule trades
    t = n       apply final month's returns (valuation only: no contribution, no trades)
So there are exactly 12 contributions per year of horizon.

The engine is batched: returns are shaped (n_runs, n_months, n_assets) so the
rolling runner can simulate every start date in one pass.

A time-weighted unit index (`nav`) is tracked alongside dollar value: contributions
buy units at the current NAV, so drawdowns measured on `nav` aren't masked by new money.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from bt.data import SplicedSeries
from bt.rules import Rule, StepContext

TOL = 1e-9


# ---------------------------------------------------------------------------
# Contributions
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ContributionSchedule:
    """Initial lump sum, then a monthly amount that rises by `yearly_step` on each anniversary."""

    initial: float
    monthly: float
    yearly_step: float = 0.0

    def amounts(self, n_months: int) -> np.ndarray:
        """Monthly contribution at steps t = 0..n_months-1 (step 0 is added to the initial lump sum)."""
        t = np.arange(n_months)
        return np.maximum(self.monthly + (t // 12) * self.yearly_step, 0.0)

    def total(self, n_months: int) -> float:
        """Closed-form total contributed over n_months (assumes the monthly amount never hits the 0 floor)."""
        y, rem = divmod(n_months, 12)
        m, s = self.monthly, self.yearly_step
        return self.initial + 12 * (y * m + s * y * (y - 1) / 2) + rem * (m + y * s)

    def cashflows(self, final_value: np.ndarray, n_months: int) -> np.ndarray:
        """Investor cash flows (n_runs, n_months+1): contributions negative, final value positive."""
        final_value = np.atleast_1d(final_value)
        cf = np.zeros((len(final_value), n_months + 1))
        c = self.amounts(n_months)
        cf[:, 0] = -(self.initial + c[0])
        cf[:, 1:n_months] = -c[1:]
        cf[:, n_months] += final_value
        return cf


# ---------------------------------------------------------------------------
# Market data (monthly returns for the engine, daily returns for drawdown paths)
# ---------------------------------------------------------------------------
def month_end_label(dates) -> pd.DatetimeIndex:
    """Map dates to their calendar month-end label."""
    return pd.DatetimeIndex(dates).normalize() + pd.offsets.MonthEnd(0)


@dataclass
class MarketData:
    monthly: pd.DataFrame  # month-end label x fund; NaN where the fund has no full month of data
    daily: pd.DataFrame  # union trading calendar x fund; NaN before a fund starts, 0 on its missing days
    leverage: pd.Series  # fund -> leverage factor
    boundaries: dict = field(default_factory=dict)  # fund -> list[Boundary]

    @property
    def funds(self) -> list[str]:
        return list(self.monthly.columns)

    def valid_starts(self, funds: list[str], n_months: int) -> pd.DatetimeIndex:
        """Month-end labels from which every fund in `funds` has n_months of full data."""
        ok = self.monthly[funds].notna().all(axis=1).to_numpy()
        # start i is valid if months i+1..i+n_months are all ok
        csum = np.concatenate([[0], np.cumsum(ok)])
        i = np.arange(len(ok) - n_months)
        valid = (csum[i + 1 + n_months] - csum[i + 1]) == n_months
        return self.monthly.index[i[valid]]

    def window(self, funds: list[str], start, n_months: int) -> np.ndarray:
        """Monthly returns (n_months, n_funds) for the n_months after month-end `start`."""
        start = month_end_label([start])[0]
        idx = self.monthly.index
        if start not in idx:
            raise ValueError(f"start {start.date()} is outside the data range")
        i = idx.get_loc(start)
        block = self.monthly[funds].iloc[i + 1 : i + 1 + n_months]
        if len(block) < n_months or block.isna().any().any():
            missing = block.columns[block.isna().any()].tolist()
            raise ValueError(
                f"not enough data for {n_months} months from {start.date()} "
                f"(have {len(block)} months; gaps in {missing or 'none'})"
            )
        return block.to_numpy()


def prepare_market(universe: dict[str, SplicedSeries], leverage: dict[str, float] | None = None) -> MarketData:
    """Build monthly + daily return tables from spliced fund series.

    The final month is dropped if the data stops before its last business day.
    """
    leverage = leverage or {}
    monthly, daily = {}, {}
    for fund, s in universe.items():
        lv = s.price.dropna()
        month_level = lv.groupby(month_end_label(lv.index)).last()
        monthly[fund] = month_level.pct_change(fill_method=None)
        daily[fund] = s.returns
    monthly = pd.DataFrame(monthly).sort_index()
    daily = pd.DataFrame(daily).sort_index()

    last_day = daily.index[-1]
    if last_day < (last_day + pd.offsets.BMonthEnd(0)).normalize():
        monthly = monthly.iloc[:-1] if monthly.index[-1] == month_end_label([last_day])[0] else monthly
        daily = daily[daily.index <= monthly.index[-1]]

    # After a fund starts, a missing day means "no move" (calendar mismatch between sources).
    started = daily.notna().cummax()
    daily = daily.where(~started | daily.notna(), 0.0)
    return MarketData(
        monthly=monthly,
        daily=daily,
        leverage=pd.Series({f: float(leverage.get(f, 1.0)) for f in monthly.columns}),
        boundaries={f: s.boundaries for f, s in universe.items()},
    )


def load_market(settings: dict | None = None, refresh: bool = False) -> MarketData:
    """Convenience: build the full universe from config and prepare it."""
    from bt.config import load_settings
    from bt.data import build_universe

    settings = settings or load_settings()
    universe = build_universe(settings, refresh)
    lev = {f: spec.get("leverage", 1) for f, spec in settings["funds"].items()}
    return prepare_market(universe, lev)


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------
@dataclass
class RunResult:
    funds: list[str]
    value: np.ndarray  # (n_runs, n+1) portfolio value after each step
    holdings: np.ndarray  # (n_runs, n+1, k) dollar holdings after each step's trades
    contributed: np.ndarray  # (n+1,) cumulative contributions
    nav: np.ndarray  # (n_runs, n+1) time-weighted unit value, starts at 1
    units: np.ndarray  # (n_runs, n+1) units outstanding after each step
    effective_leverage: np.ndarray  # (n_runs, n+1)
    trades: np.ndarray | None = None  # (n_runs, n+1, k) if keep_trades
    dates: pd.DatetimeIndex | None = None  # (n+1,) month-end labels, single runs only
    starts: pd.DatetimeIndex | None = None  # (n_runs,) start labels, batched runs

    @property
    def n_months(self) -> int:
        return self.value.shape[1] - 1

    @property
    def weights(self) -> np.ndarray:
        return self.holdings / self.value[..., None]

    def frame(self, run: int = 0) -> pd.DataFrame:
        """One run as a DataFrame indexed by date (or step)."""
        idx = self.dates if self.dates is not None else pd.RangeIndex(self.n_months + 1, name="step")
        df = pd.DataFrame(
            {
                "value": self.value[run],
                "contributed": self.contributed,
                "nav": self.nav[run],
                "effective_leverage": self.effective_leverage[run],
            },
            index=idx,
        )
        w = pd.DataFrame(self.weights[run], index=idx, columns=[f"w_{f}" for f in self.funds])
        return pd.concat([df, w], axis=1)


def normalize_targets(weights: dict[str, float]) -> tuple[list[str], np.ndarray]:
    funds = list(weights)
    t = np.array([float(weights[f]) for f in funds])
    if (t < 0).any() or t.sum() <= 0:
        raise ValueError("target weights must be non-negative and not all zero")
    return funds, t / t.sum()


def simulate(
    returns: np.ndarray,
    targets: np.ndarray,
    schedule: ContributionSchedule,
    rule: Rule,
    leverage: np.ndarray | None = None,
    *,
    check: bool = True,
    keep_trades: bool = False,
    funds: list[str] | None = None,
) -> RunResult:
    """Simulate one or many runs. `returns` is (n_months, k) or (n_runs, n_months, k)."""
    R = np.asarray(returns, dtype=float)
    if R.ndim == 2:
        R = R[None]
    n_runs, n, k = R.shape
    targets = np.asarray(targets, dtype=float)
    if targets.shape != (k,) or abs(targets.sum() - 1) > TOL or (targets < 0).any():
        raise ValueError("targets must be k non-negative weights summing to 1")
    if np.isnan(R).any():
        raise ValueError("returns contain NaN")
    lev = np.ones(k) if leverage is None else np.asarray(leverage, dtype=float)
    contrib = schedule.amounts(n)
    cash0 = schedule.initial + (contrib[0] if n else 0.0)
    if cash0 <= 0:
        raise ValueError("initial lump sum + first contribution must be positive")

    value = np.empty((n_runs, n + 1))
    holdings = np.empty((n_runs, n + 1, k))
    nav = np.empty((n_runs, n + 1))
    units_hist = np.empty((n_runs, n + 1))
    contributed = np.empty(n + 1)
    trades_hist = np.zeros((n_runs, n + 1, k)) if keep_trades else None

    h = np.tile(cash0 * targets, (n_runs, 1))
    units = np.full(n_runs, cash0)  # NAV starts at 1
    total_in = cash0
    holdings[:, 0], value[:, 0], nav[:, 0], units_hist[:, 0], contributed[0] = h, h.sum(1), 1.0, units, total_in
    if keep_trades:
        trades_hist[:, 0] = h

    for t in range(1, n + 1):
        h = h * (1.0 + R[:, t - 1, :])
        pre = h.sum(axis=1)
        nav[:, t] = pre / units
        if t < n:
            c = contrib[t]
            cash = np.full(n_runs, c)
            tr = rule.apply(h, targets, cash, StepContext(step=t))
            if check:
                _check_trades(tr, h, cash, rule)
            h = h + tr
            h[np.abs(h) < 1e-9] = 0.0  # tidy float noise from full rebalances
            units = units + c / nav[:, t]
            total_in += c
            if keep_trades:
                trades_hist[:, t] = tr
        holdings[:, t], value[:, t], units_hist[:, t], contributed[t] = h, h.sum(axis=1), units, total_in

    if check:
        if (holdings < -1e-7).any():
            raise AssertionError(f"{rule}: negative holdings")
        w = holdings / value[..., None]
        if not np.allclose(w.sum(axis=2), 1.0, atol=1e-9):
            raise AssertionError(f"{rule}: weights do not sum to 1")

    eff = (holdings / value[..., None]) @ lev
    return RunResult(
        funds=funds or [f"asset{i}" for i in range(k)],
        value=value,
        holdings=holdings,
        contributed=contributed,
        nav=nav,
        units=units_hist,
        effective_leverage=eff,
        trades=trades_hist,
    )


def _check_trades(trades: np.ndarray, holdings: np.ndarray, cash: np.ndarray, rule: Rule) -> None:
    if not np.allclose(trades.sum(axis=1), cash, rtol=1e-9, atol=1e-6):
        raise AssertionError(f"{rule}: trades do not sum to the contribution")
    if ((holdings + trades) < -1e-6).any():
        raise AssertionError(f"{rule}: trade would sell more than is held")


def run_single(
    market: MarketData,
    weights: dict[str, float],
    start,
    years: float,
    schedule: ContributionSchedule,
    rule: Rule,
    **kwargs,
) -> RunResult:
    """Simulate one portfolio from month-end `start` for `years` years."""
    funds, targets = normalize_targets(weights)
    n = int(round(years * 12))
    R = market.window(funds, start, n)
    res = simulate(R, targets, schedule, rule, market.leverage[funds].to_numpy(), funds=funds, **kwargs)
    start = month_end_label([start])[0]
    i = market.monthly.index.get_loc(start)
    res.dates = market.monthly.index[i : i + n + 1]
    return res


def daily_path(market: MarketData, result: RunResult, run: int = 0) -> pd.DataFrame:
    """Daily portfolio value and NAV for a single run (holdings fixed within each month).

    The value on each month's last trading day equals the engine's pre-trade value for that month.
    """
    if result.dates is None:
        raise ValueError("daily_path needs a result from run_single (dates attached)")
    dates = result.dates
    d = market.daily.loc[(market.daily.index > dates[0]) & (market.daily.index <= dates[-1]), result.funds]
    d = d.fillna(0.0)
    label = month_end_label(d.index)
    step = pd.Index(dates).get_indexer(label)  # month t covers days labelled dates[t]
    growth = (1.0 + d).groupby(label).cumprod().to_numpy()
    h_prev = result.holdings[run][step - 1]  # holdings after the previous month-end's trades
    value = (h_prev * growth).sum(axis=1)
    nav = value / result.units[run][step - 1]
    out = pd.DataFrame({"value": value, "nav": nav}, index=d.index)
    first = pd.DataFrame({"value": [result.value[run, 0]], "nav": [1.0]}, index=[dates[0]])
    return pd.concat([first, out])
