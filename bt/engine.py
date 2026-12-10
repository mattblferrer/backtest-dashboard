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

Trading costs (optional) are a proportional cost per dollar traded on each fund. The rule
picks its trades as if trading were free; the engine then pays the costs: sale proceeds
are reduced by c_i, and the buys are scaled down so buys x (1 + c_i) = contribution +
net proceeds. Costs lower holdings and NAV; they are not an investor cash flow. With no
costs (None or all zero) the cost step is skipped, so results are bit-identical.

Real (inflation-adjusted) mode deflates the market data *before* simulating
(`MarketData.real()`), so the engine and rules are the same in both modes. Results
are then in start-date dollars and the contribution amounts are read as constant
purchasing power.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from bt.data import SplicedSeries, month_end_label, monthly_inflation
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
# Trading costs
# ---------------------------------------------------------------------------
def cost_rates(settings: dict, funds=None, commission_bps: float | None = None,
               half_spread_bps: dict[str, float] | None = None) -> dict[str, float]:
    """Cost per dollar traded for each fund: (commission + half-spread) in bps / 10,000.

    Reads `costs` from settings; `commission_bps` / `half_spread_bps` override it (UI inputs).
    Funds missing from the half-spread table use its `default` entry.
    """
    cfg = settings.get("costs", {})
    table = dict(cfg.get("half_spread_bps", {}))
    table.update(half_spread_bps or {})
    default = float(table.get("default", 0.0))
    commission = float(cfg.get("commission_bps", 0.0) if commission_bps is None else commission_bps)
    funds = list(settings["funds"]) if funds is None else list(funds)
    return {f: (commission + float(table.get(f, default))) / 1e4 for f in funds}


def apply_costs(trades: np.ndarray, cash: np.ndarray, rate: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Execute a rule's cost-free trades with proportional costs (decision D20). Batched over runs.

    Sales go through in full and their proceeds shrink by rate_i. Buys are scaled by one factor
    per run so that buys x (1 + rate_i) = cash + net proceeds. Signs are kept (a rule that never
    sells still never sells). Returns (executed trades, costs paid); the executed trades sum to
    cash - costs, and costs = sum(rate_i x |executed trade_i|).
    """
    buys = np.maximum(trades, 0.0)
    sells = np.maximum(-trades, 0.0)
    budget = cash + sells @ (1.0 - rate)
    need = buys @ (1.0 + rate)
    scale = np.divide(budget, need, out=np.ones_like(budget, dtype=float), where=need > 0)
    executed = buys * scale[:, None] - sells
    paid = sells @ rate + scale * (buys @ rate)
    return executed, paid


# ---------------------------------------------------------------------------
# Market data (monthly returns for the engine, daily returns for drawdown paths)
# ---------------------------------------------------------------------------
@dataclass
class MarketData:
    monthly: pd.DataFrame  # month-end label x fund; NaN where the fund has no full month of data
    daily: pd.DataFrame  # union trading calendar x fund; NaN before a fund starts, 0 on its missing days
    leverage: pd.Series  # fund -> leverage factor
    boundaries: dict = field(default_factory=dict)  # fund -> list[Boundary]
    inflation: pd.Series | None = None  # monthly CPI change on `monthly.index`
    inflation_filled: pd.DatetimeIndex = field(default_factory=lambda: pd.DatetimeIndex([]))  # fallback months
    inflation_interpolated: pd.DatetimeIndex = field(default_factory=lambda: pd.DatetimeIndex([]))  # gaps in CPI
    is_real: bool = False  # True for the deflated copy returned by real()
    _real: MarketData | None = field(default=None, repr=False, compare=False)

    @property
    def funds(self) -> list[str]:
        return list(self.monthly.columns)

    def real(self) -> MarketData:
        """A copy with every return deflated by CPI (start-date dollars). Built once, then reused.

        Monthly: (1 + r) / (1 + pi) - 1. Daily: each month's inflation is spread evenly
        (geometrically) over that month's trading days, so the deflated daily returns
        compound to the deflated monthly return. Written as (r - pi) / (1 + pi), which
        returns r exactly when pi is 0. NaN (no data) stays NaN, so valid start dates don't change.
        """
        if self.is_real:
            return self
        if self._real is None:
            if self.inflation is None:
                raise ValueError("no inflation data loaded: real-dollar mode needs CPI")
            pi = self.inflation.reindex(self.monthly.index)
            if pi.isna().any():
                raise ValueError("inflation series doesn't cover every month")
            monthly = self.monthly.sub(pi, axis=0).div(1.0 + pi, axis=0)
            labels = month_end_label(self.daily.index)
            n_days = pd.Series(1.0, index=self.daily.index).groupby(labels).transform("size").to_numpy()
            pi_day = pi.reindex(labels).fillna(0.0).to_numpy()
            delta = (1.0 + pi_day) ** (1.0 / n_days) - 1.0
            daily = self.daily.sub(delta, axis=0).div(1.0 + delta, axis=0)
            self._real = MarketData(
                monthly=monthly,
                daily=daily,
                leverage=self.leverage.copy(),
                boundaries=self.boundaries,
                inflation=self.inflation,
                inflation_filled=self.inflation_filled,
                inflation_interpolated=self.inflation_interpolated,
                is_real=True,
            )
        return self._real

    def for_mode(self, real: bool) -> MarketData:
        return self.real() if real else self

    def cumulative_inflation(self, starts, n_months: int) -> np.ndarray:
        """CPI rise over the n_months after each month-end start (e.g. 0.8 = prices up 80%)."""
        if self.inflation is None:
            raise ValueError("no inflation data loaded")
        pos = self.monthly.index.get_indexer(month_end_label(np.atleast_1d(pd.to_datetime(starts))))
        if (pos < 0).any() or (pos + n_months >= len(self.monthly.index)).any():
            raise ValueError("start dates outside the data range")
        growth = np.concatenate([[1.0], np.cumprod(1.0 + self.inflation.reindex(self.monthly.index).to_numpy())])
        return growth[pos + 1 + n_months] / growth[pos + 1] - 1.0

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


def prepare_market(
    universe: dict[str, SplicedSeries],
    leverage: dict[str, float] | None = None,
    cpi: pd.Series | None = None,
    inflation_fallback: float = 0.025,
) -> MarketData:
    """Build monthly + daily return tables from spliced fund series.

    The final month is dropped if the data stops before its last business day.
    `cpi` (monthly index level) is optional; without it the market has no real-dollar mode.
    """
    leverage = leverage or {}
    monthly, daily = {}, {}
    for fund, s in universe.items():
        lv = s.price.dropna()
        month_level = lv.groupby(month_end_label(lv.index)).last()
        m = month_level.pct_change(fill_method=None)
        # A simulated fund wiped out (level 0) stays at 0: 0/0 would read as "no data".
        monthly[fund] = m.mask(month_level.shift(1) == 0, 0.0)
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
    inflation, filled, interpolated = None, pd.DatetimeIndex([]), pd.DatetimeIndex([])
    if cpi is not None:
        inflation, filled, interpolated = monthly_inflation(cpi, monthly.index, inflation_fallback)
    return MarketData(
        monthly=monthly,
        daily=daily,
        leverage=pd.Series({f: float(leverage.get(f, 1.0)) for f in monthly.columns}),
        boundaries={f: s.boundaries for f, s in universe.items()},
        inflation=inflation,
        inflation_filled=filled,
        inflation_interpolated=interpolated,
    )


def load_market(settings: dict | None = None, refresh: bool = False) -> MarketData:
    """Convenience: build the full universe from config and prepare it (with CPI for real mode).

    If CPI can't be loaded (offline with no cache), the market still loads, without real mode.
    """
    import logging

    from bt.config import load_settings
    from bt.data import build_universe, load_cpi

    settings = settings or load_settings()
    universe = build_universe(settings, refresh)
    lev = {f: spec.get("leverage", 1) for f, spec in settings["funds"].items()}
    try:
        cpi = load_cpi(settings, refresh)
    except Exception as exc:  # network down and nothing cached
        logging.getLogger(__name__).warning("CPI unavailable (%s): real-dollar mode is off", exc)
        cpi = None
    return prepare_market(universe, lev, cpi, settings["inflation"]["fallback"])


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
    effective_leverage: np.ndarray  # (n_runs, n+1) net: sum of weight x leverage (negative for inverse funds)
    gross_leverage: np.ndarray | None = None  # (n_runs, n+1) gross exposure: sum of weight x |leverage|
    trades: np.ndarray | None = None  # (n_runs, n+1, k) if keep_trades
    dates: pd.DatetimeIndex | None = None  # (n+1,) month-end labels, single runs only
    starts: pd.DatetimeIndex | None = None  # (n_runs,) start labels, batched runs
    real: bool = False  # True: values are in start-date dollars (inflation-adjusted)
    costs: np.ndarray | None = None  # (n_runs, n+1) trading costs paid at each step (0 without costs)
    sold: np.ndarray | None = None  # (n_runs, n+1) dollars sold at each step (rebalancing sales)

    @property
    def n_months(self) -> int:
        return self.value.shape[1] - 1

    @property
    def total_costs(self) -> np.ndarray:
        """(n_runs,) trading costs paid over the whole run."""
        return np.zeros(self.value.shape[0]) if self.costs is None else self.costs.sum(axis=1)

    @property
    def cumulative_costs(self) -> np.ndarray:
        """(n_runs, n+1) trading costs paid up to and including each step."""
        return np.zeros_like(self.value) if self.costs is None else np.cumsum(self.costs, axis=1)

    @property
    def turnover(self) -> np.ndarray:
        """(n_runs,) yearly sales as a share of average value (the lesser of purchases and sales:
        contributions keep purchases above sales, so sales are always the lesser)."""
        if self.sold is None:
            return np.full(self.value.shape[0], np.nan)
        return self.sold.sum(axis=1) / (self.n_months / 12) / self.value.mean(axis=1)

    @property
    def gross(self) -> np.ndarray:
        """Gross exposure; equals net effective leverage when no fund is inverse."""
        return self.effective_leverage if self.gross_leverage is None else self.gross_leverage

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
                "gross_leverage": self.gross[run],
                "costs_paid": self.cumulative_costs[run],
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
    costs: np.ndarray | None = None,
) -> RunResult:
    """Simulate one or many runs. `returns` is (n_months, k) or (n_runs, n_months, k).

    costs: (k,) cost per dollar traded for each fund (0.0005 = 5 bp), or None for free trading.
    """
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
    rate = None
    if costs is not None:
        rate = np.asarray(costs, dtype=float)
        if rate.shape != (k,) or (rate < 0).any() or (rate >= 1).any() or np.isnan(rate).any():
            raise ValueError("costs must be k rates per dollar traded, each in [0, 1)")
        if not rate.any():
            rate = None  # free trading: skip the cost step so results are bit-identical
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
    paid = np.zeros((n_runs, n + 1))
    sold = np.zeros((n_runs, n + 1))

    h = np.tile(cash0 * targets, (n_runs, 1))
    if rate is not None:
        h, paid[:, 0] = apply_costs(h, np.full(n_runs, cash0), rate)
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
            sold[:, t] = np.maximum(-tr, 0.0).sum(axis=1)
            if rate is not None:
                tr, paid[:, t] = apply_costs(tr, cash, rate)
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

    w = holdings / value[..., None]
    eff = w @ lev
    gross = w @ np.abs(lev) if (lev < 0).any() else eff
    return RunResult(
        funds=funds or [f"asset{i}" for i in range(k)],
        value=value,
        holdings=holdings,
        contributed=contributed,
        nav=nav,
        units=units_hist,
        effective_leverage=eff,
        gross_leverage=gross,
        trades=trades_hist,
        costs=paid,
        sold=sold,
    )


def cost_vector(costs: dict[str, float] | None, funds: list[str]) -> np.ndarray | None:
    """Per-fund cost rates in `funds` order, or None when there are no costs."""
    if not costs:
        return None
    return np.array([float(costs.get(f, 0.0)) for f in funds])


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
    *,
    real: bool = False,
    costs: dict[str, float] | None = None,
    **kwargs,
) -> RunResult:
    """Simulate one portfolio from month-end `start` for `years` years.

    real=True runs on CPI-deflated returns (results in start-date dollars).
    costs: fund -> cost per dollar traded (see `cost_rates`); missing funds trade free.
    """
    market = market.for_mode(real)
    funds, targets = normalize_targets(weights)
    n = int(round(years * 12))
    R = market.window(funds, start, n)
    res = simulate(R, targets, schedule, rule, market.leverage[funds].to_numpy(), funds=funds,
                   costs=cost_vector(costs, funds), **kwargs)
    res.real = market.is_real
    start = month_end_label([start])[0]
    i = market.monthly.index.get_loc(start)
    res.dates = market.monthly.index[i : i + n + 1]
    return res


def daily_path(market: MarketData, result: RunResult, run: int = 0) -> pd.DataFrame:
    """Daily portfolio value and NAV for a single run (holdings fixed within each month).

    The value on each month's last trading day equals the engine's pre-trade value for that month.
    Uses the deflated daily returns if the result is in real dollars.
    """
    if result.dates is None:
        raise ValueError("daily_path needs a result from run_single (dates attached)")
    market = market.for_mode(result.real)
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
