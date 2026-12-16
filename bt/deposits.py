"""Contributions that arrive inside the month: twice a month, weekly or daily (decisions D32-D37).

The engine keeps its 12 steps a year. A month's contribution is split evenly over that month's
contribution days, which lead up to its step (after the previous step, up to and including it), so
every schedule has put in the same total by each step. Between steps a rule only places new money
(`Rule.place`) and never sells; rebalancing checks, withdrawals and tax bills stay on the steps.

`deposit_table` says which share of a month's money arrives on each trading day. `Deposits` adds the
funds' daily growth and which market months each run goes through, so rolling windows and Monte
Carlo work the same way. `DayLoop` is the part of `simulate` that walks through a month's days.
It works on arrays with the runs *last*, (k, n_runs): with few funds and many runs that is several
times faster than the engine's (n_runs, k).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

FREQUENCIES = ("monthly", "semi_monthly", "weekly", "daily")


# ---------------------------------------------------------------------------
# Which days the money arrives on
# ---------------------------------------------------------------------------
def span_days(market) -> tuple[pd.DatetimeIndex, np.ndarray, np.ndarray]:
    """(trading days, position of each day's step in `market.monthly`, its number within the span from 0).

    Days after the last step belong to no span and are left out.
    """
    days = market.daily.index
    mpos = market.monthly.index.get_indexer(market.span_labels(days))
    keep = mpos >= 0
    days, mpos = days[keep], mpos[keep]
    return days, mpos, pd.Series(mpos).groupby(mpos).cumcount().to_numpy()


@dataclass(frozen=True)
class DepositTable:
    """When each month of market data gets its contribution. S months, up to D trading days in each."""

    share: np.ndarray  # (S, D) share of the month's amount arriving on each trading day; rows sum to 1
    early: np.ndarray  # (S,) how long before the step the average dollar arrives, as a fraction of the month
    n_days: np.ndarray  # (S,) trading days in each month's span


def deposit_table(market, frequency: str) -> DepositTable:
    """The contribution days of every month in `market`, on any contribution day. Memoized on the market."""
    if frequency not in FREQUENCIES:
        raise ValueError(f"frequency must be one of {FREQUENCIES}, not {frequency!r}")
    if market.is_real and market._nominal is not None:
        return deposit_table(market._nominal, frequency)  # same days
    if frequency not in market._deposits:
        days, mpos, day = span_days(market)
        S, D = len(market.monthly.index), int(day.max()) + 1
        n_days = np.maximum(np.bincount(mpos, minlength=S), 1)
        hit = np.zeros((S, D), dtype=bool)
        hit[mpos, day] = _contribution_days(market, frequency, days, mpos)
        hit[np.arange(S), n_days - 1] |= ~hit.any(axis=1)  # a span with no contribution day: all on the step
        share = hit / hit.sum(axis=1, keepdims=True)
        left = 1.0 - (np.arange(D) + 1) / n_days[:, None]  # fraction of the span still to come after each day
        market._deposits[frequency] = DepositTable(share, (share * np.where(hit, left, 0.0)).sum(axis=1), n_days)
    return market._deposits[frequency]


def _contribution_days(market, frequency: str, days: pd.DatetimeIndex, mpos: np.ndarray) -> np.ndarray:
    """(n_days,) True on the schedule's contribution days."""
    if frequency == "daily":
        return np.ones(len(days), dtype=bool)
    if frequency == "weekly":
        return days.isin(_week_ends(market))
    is_step = np.append(mpos[1:] != mpos[:-1], True)
    if frequency == "monthly":
        return is_step
    # Semi-monthly: the step plus a partner day about half a month before it (decision D34).
    months = market.monthly.index if market.step_day is None else market.step_month
    first = months.to_period("M").to_timestamp()
    prev = (months.to_period("M") - 1).to_timestamp()
    n = market.step_day
    if n in (14, 15):  # the previous month's last trading day
        partner = days.searchsorted(first, side="left") - 1
    else:
        target = (first + pd.Timedelta(days=14) if n is None
                  else prev + pd.Timedelta(days=n + 14) if n <= 13 else first + pd.Timedelta(days=n - 16))
        partner = days.searchsorted(target, side="left")
    ok = (partner >= 0) & (partner < len(days))
    ok[ok] = mpos[partner[ok]] == np.flatnonzero(ok)  # must fall inside the month's own span
    hit = is_step.copy()
    hit[partner[ok]] = True
    return hit


def _week_ends(market) -> pd.DatetimeIndex:
    """The last trading day of every week (Monday to Sunday) in the whole trading calendar."""
    base = market if market._base is None else market._base
    cal = (market.daily if base._daily_all is None else base._daily_all).index
    week = cal.to_period("W-SUN")
    last = np.append(week[1:] != week[:-1], cal[-1].weekday() >= 4)  # an unfinished last week has none yet
    return cal[last]


# ---------------------------------------------------------------------------
# Walking through the days
# ---------------------------------------------------------------------------
@dataclass
class Deposits:
    """What `simulate` needs to add contributions inside a month (built by `bt.engine.run_deposits`)."""

    table: DepositTable
    growth: np.ndarray  # (D, k, S) growth of each fund on each day, before any dividend tax; 1 on padded days
    months: np.ndarray  # (n_runs, n_months) which market month each run's month is

    def tile(self, m: int) -> Deposits:
        """The same deposits for `m` copies of the runs, stacked."""
        return Deposits(self.table, self.growth, np.tile(self.months, (m, 1)))


def day_growth(G: np.ndarray) -> np.ndarray:
    """(D, k, S) day-by-day growth from `intramonth_growth`'s cumulative (S, D, k).

    A fund that is wiped out grows by 0 that day and by 1 afterwards (money put in later stays flat, as in
    the monthly returns).
    """
    g = np.ones_like(G)
    g[:, 0] = G[:, 0]
    np.divide(G[:, 1:], G[:, :-1], out=g[:, 1:], where=G[:, :-1] > 0)
    return np.ascontiguousarray(g.transpose(1, 2, 0))


@dataclass
class MonthBuys:
    """What was bought inside a month, for `TaxState.month`. Arrays are (n_runs, k)."""

    value: np.ndarray  # worth at the end of the month
    missed: np.ndarray  # that worth x the fraction of the month before each purchase (no dividend for it)
    basis: np.ndarray  # cost, trading costs included (deflated to the end of the month in real mode)


class DayLoop:
    """Walks a batch of runs through each month's trading days, adding contributions as they arrive."""

    def __init__(self, dep: Deposits, targets, rule, rate, drag, inflation, *, check: bool, keep_daily: bool):
        """rate: (k,) trading costs or None. drag: (n_runs, n_months, k) dividend tax, None if tax-deferred.
        inflation: (n_runs, n_months), only to deflate a taxable account's basis in real mode."""
        self.dep, self.targets, self.rule, self.rate = dep, targets, rule, rate
        self.drag, self.inflation, self.check = drag, inflation, check
        table = dep.table
        S, D = table.share.shape
        last = table.n_days - 1
        self.at_step = table.share[np.arange(S), last]  # (S,) the part arriving on the step itself
        inside = table.share.copy()
        inside[np.arange(S), last] = 0.0
        self.inside = inside.T  # (D, S)
        n_runs, n = dep.months.shape
        self.peak, self.drawdown = np.ones(n_runs), np.zeros(n_runs)  # NAV starts at 1
        self.value = np.full((n_runs, n, D), np.nan) if keep_daily else None
        self.nav = np.full((n_runs, n, D), np.nan) if keep_daily else None

    def step_cash(self, t: int, amount: float) -> np.ndarray:
        """(n_runs,) the part of step t's contribution that arrives on the step itself."""
        return amount * self.at_step[self.dep.months[:, t - 1]]

    def month(self, t: int, h: np.ndarray, units: np.ndarray, amount: float):
        """Month t, up to its step but before the step's own cash and trades.

        h: (n_runs, k) holdings after the previous step. amount: the whole month's contribution.
        Returns (holdings, units, trading costs paid, purchases (n_runs, k), MonthBuys or None).
        """
        m = self.dep.months[:, t - 1]
        G = self.dep.growth[:, :, m]  # (D, k, n_runs)
        n_days = self.dep.table.n_days[m]
        taxed = self.drag is not None
        if taxed:
            keep = (1.0 - self.drag[:, t - 1].T) ** (1.0 / n_days)  # the dividend tax, spread over the days
        arriving = self.inside[:, m] * amount if amount > 0 else None
        h = h.T.copy()
        old = h.copy() if taxed and amount > 0 else None
        bought, missed, basis = (np.zeros_like(h) for _ in range(3))
        paid = np.zeros(len(units))
        with np.errstate(divide="ignore", invalid="ignore"):  # NAV is NaN once a run is out, and 0 after a wipe-out
            for d in range(int(n_days.max())):
                g = G[d] * np.where(d < n_days, keep, 1.0) if taxed else G[d]
                h *= g
                value = h.sum(axis=0)
                nav = value / units
                np.fmax(self.peak, nav, out=self.peak)  # fmax / fmin skip NaN
                np.fmin(self.drawdown, nav / self.peak - 1.0, out=self.drawdown)
                if self.value is not None:
                    live = d < n_days
                    self.value[live, t - 1, d], self.nav[live, t - 1, d] = value[live], nav[live]
                if old is not None:
                    old *= g
                    missed *= g
                if arriving is None or not arriving[d].any():
                    continue
                cash = arriving[d]
                buys = self.rule.place(h, self.targets, cash)
                if self.check and ((buys < 0).any() or not np.allclose(buys.sum(axis=0), cash, atol=1e-6)):
                    raise AssertionError(f"{self.rule}: must place all the new money and sell nothing")
                if self.rate is not None:  # as in `apply_costs`: buys x (1 + rate) = cash
                    buys = buys * np.divide(cash, cash + self.rate @ buys, out=np.ones_like(cash), where=cash > 0)
                    paid += self.rate @ buys
                units = units + np.divide(cash, nav, out=np.zeros_like(cash), where=cash > 0)
                h += buys
                bought += buys
                if old is not None:
                    part = (d + 1) / n_days
                    missed += buys * part
                    cost = buys if self.rate is None else buys * (1.0 + self.rate[:, None])
                    if self.inflation is not None:
                        cost = cost * (1.0 + self.inflation[:, t - 1]) ** (part - 1.0)
                    basis += cost
        new = None
        if old is not None and bought.any():
            new = MonthBuys(np.where(bought > 0, np.maximum(h - old, 0.0), 0.0).T, missed.T, basis.T)
        return h.T.copy(), units, paid, bought.T, new
