"""Monthly portfolio simulation with contributions and rebalancing rules.

Timeline for a run of n months starting at month-end t=0:
    t = 0       invest initial lump sum + first monthly contribution at target weights
    t = 1..n-1  apply month t's returns -> add contribution c[t] -> rule trades
    t = n       apply final month's returns (valuation only: no contribution, no trades)
So there are exactly 12 contributions per year of horizon.

Withdrawals (optional, decisions D21-D24): with `withdraw_years` W > 0 the last W years of the
run are a withdrawal phase. From step s = n - 12W on, contributions stop and each step takes a
withdrawal instead (negative cash for the rule); with s = 0 the first withdrawal comes out of the
lump sum on the start date. Units are redeemed at NAV. If a withdrawal is more than what's left,
it takes whatever is left: the run is depleted, its value stays 0, NAV is frozen and weights are
NaN from then on.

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

Contribution timing (decision D25) is a property of the market data, not the engine: by default
each month's step is its calendar month-end. `MarketData.for_day(N)` gives the same market with
each month's step on the first trading day on or after day N, labeled by that date; its
"monthly" returns compound the daily returns between consecutive steps. The whole step moves
(returns, then contribution or withdrawal, then trades), so the engine runs unchanged.

Taxes (optional, decisions D26-D28; see `bt.tax`): in a taxable account dividend tax is a monthly
drag on returns, and on each anniversary the tax on the year's realized gains comes out of that
step's cash (contribution minus tax, or withdrawal plus tax), so the rule sells for it when the cash
turns negative. Like costs, taxes lower holdings and NAV and aren't an investor cash flow. With no
tax (a tax-deferred account) the step is skipped, so results are bit-identical.

Contribution schedules (optional, decisions D32-D37; see `bt.deposits`): a month's contribution can
also arrive twice a month, weekly or daily, on days leading up to its step. Only that part changes:
the engine walks through the days of each month instead of applying its return at once. A monthly
schedule doesn't use any of it, so results are bit-identical.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

from bt.config import load_settings
from bt.data import (SplicedSeries, build_universe, load_borrow_rate, load_cpi, load_interest, month_end_label,
                     monthly_inflation)
from bt.deposits import FREQUENCIES, DayLoop, Deposits, day_growth, deposit_table, span_days
from bt.letf import align_rate
from bt.rules import Rule, StepContext
from bt.tax import FundTaxes, TaxPlan, TaxState

log = logging.getLogger(__name__)

TOL = 1e-9
MAX_DAY_MARKETS = 6  # contribution days a market keeps built: each takes ~6 MB (11 with real dollars), 0.03 s to build
WITHDRAW_STRATEGIES = ("fixed_rate", "percent_of_value")


# ---------------------------------------------------------------------------
# Contributions
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ContributionSchedule:
    """The plan: an initial lump sum, then a monthly amount that rises by `yearly_step` on each
    anniversary; optionally followed by a withdrawal phase.

    With `withdraw_years` W > 0 the last W years of a run are withdrawals (decision D21): a run
    of n months has n - 12W accumulation steps, then 12W withdrawal steps, then the valuation-only
    final month-end. The accumulation years are therefore the run length minus W.
    Withdrawal amounts (decision D22), with `withdraw_rate` x a year:
      fixed_rate        x of the value when withdrawals start, paid monthly (x / 12), and raised
                        by CPI on each anniversary (the "4% rule").
      percent_of_value  x of the value at the last anniversary, paid in 12 equal monthly parts.
    Both are actual-dollar amounts; in real mode they are restated in start-date dollars.

    frequency: how often the money arrives (`bt.deposits.FREQUENCIES`). `monthly` stays the month's total:
    the other schedules split it evenly over the days leading up to each monthly step.
    """

    initial: float
    monthly: float
    yearly_step: float = 0.0
    withdraw_years: int = 0
    withdraw_strategy: str = "fixed_rate"
    withdraw_rate: float = 0.04
    frequency: str = "monthly"

    def __post_init__(self):
        if self.frequency not in FREQUENCIES:
            raise ValueError(f"frequency must be one of {FREQUENCIES}")
        if self.withdraw_strategy not in WITHDRAW_STRATEGIES:
            raise ValueError(f"withdraw_strategy must be one of {WITHDRAW_STRATEGIES}")
        if self.withdraw_years < 0 or int(self.withdraw_years) != self.withdraw_years:
            raise ValueError("withdraw_years must be a whole number of years >= 0")
        if not self.withdraw_rate >= 0:
            raise ValueError("withdraw_rate must be >= 0")

    @property
    def withdraws(self) -> bool:
        return self.withdraw_years > 0

    def spreads(self, n_months: int) -> bool:
        """True if a run of n_months has contributions inside its months (so `simulate` needs `deposits`)."""
        return self.frequency != "monthly" and bool(self.amounts(n_months)[1:].any())

    def withdraw_start(self, n_months: int) -> int:
        """First withdrawal step: n_months - 12 x withdraw_years (n_months when there are no withdrawals)."""
        s = n_months - 12 * int(self.withdraw_years)
        if s < 0:
            raise ValueError(f"a {n_months}-month run is shorter than {self.withdraw_years} withdrawal years")
        return s

    def amounts(self, n_months: int) -> np.ndarray:
        """Monthly contribution at steps t = 0..n_months-1 (step 0 is added to the initial lump sum).

        Zero from the first withdrawal step on.
        """
        t = np.arange(n_months)
        c = np.maximum(self.monthly + (t // 12) * self.yearly_step, 0.0)
        if self.withdraws:
            c[self.withdraw_start(n_months):] = 0.0
        return c

    def total(self, n_months: int) -> float:
        """Closed-form total contributed over n_months (assumes the monthly amount never hits the 0 floor)."""
        y, rem = divmod(self.withdraw_start(n_months), 12)
        m, s = self.monthly, self.yearly_step
        return self.initial + 12 * (y * m + s * y * (y - 1) / 2) + rem * (m + y * s)

    def cashflows(self, final_value: np.ndarray, n_months: int, withdrawn: np.ndarray | None = None) -> np.ndarray:
        """Investor cash flows (n_runs, n_months+1): contributions negative, withdrawals and final value positive.

        withdrawn: (n_runs, n_months+1) amounts paid out at each step (`RunResult.withdrawn`).
        """
        final_value = np.atleast_1d(final_value)
        cf = np.zeros((len(final_value), n_months + 1))
        c = self.amounts(n_months)
        cf[:, 0] = -(self.initial + (c[0] if n_months else 0.0))
        cf[:, 1:n_months] = -c[1:]
        if withdrawn is not None:
            cf += withdrawn
        cf[:, n_months] += final_value
        return cf


def withdrawal_factors(schedule: ContributionSchedule, n_months: int, inflation: np.ndarray | None,
                       real: bool, n_runs: int) -> np.ndarray:
    """(n_runs, n_months+1) multiplier on each step's base withdrawal (rate x reference value / 12).

    inflation: (n_runs, n_months) or (n_months,) monthly CPI change for months 1..n (None = no inflation).
    With P the CPI level relative to the start and a the last withdrawal anniversary:
      fixed_rate:       P(a) / P(s)   (raised by CPI each anniversary; s = first withdrawal step)
      percent_of_value: 1             (reference value = the value at the last anniversary)
    In real mode every amount is also divided by P(t) / P(reference step), restating the actual
    dollars paid in start-date dollars. Values before the first withdrawal step are unused.
    """
    s = schedule.withdraw_start(n_months)
    t = np.arange(n_months + 1)
    anniv = np.maximum(s + ((t - s) // 12) * 12, 0)
    if inflation is None:
        P = np.ones((n_runs, n_months + 1))
    else:
        pi = np.broadcast_to(np.asarray(inflation, dtype=float), (n_runs, n_months))
        P = np.concatenate([np.ones((n_runs, 1)), np.cumprod(1.0 + pi, axis=1)], axis=1)
    if schedule.withdraw_strategy == "fixed_rate":
        factor = P[:, anniv] / P[:, [s]]
        return factor * (P[:, [s]] / P) if real else factor
    return P[:, anniv] / P if real else np.ones((n_runs, n_months + 1))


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


def apply_costs(trades: np.ndarray, cash: np.ndarray, rate: np.ndarray,
                holdings: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Execute a rule's cost-free trades with proportional costs (decisions D20, D23). Batched over runs.

    Contributions (cash >= 0): sales go through in full and their proceeds shrink by rate_i. Buys
    are scaled by one factor per run so that buys x (1 + rate_i) = cash + net proceeds.
    Withdrawals (cash < 0, needs `holdings`): buys go through in full and the sales are grossed up
    by one factor per run so that net proceeds - buys x (1 + rate_i) = the withdrawal. If that would
    sell more of a fund than is held (only when a rule sells nearly all of a fund), the run sells
    pro rata to its holdings instead. The withdrawal must not exceed sum(holdings x (1 - rate)).
    Signs are kept (a rule that never sells still never sells, a sell-only rule never buys).
    Returns (executed trades, costs paid); the executed trades sum to cash - costs, and
    costs = sum(rate_i x |executed trade_i|).
    """
    buys = np.maximum(trades, 0.0)
    sells = np.maximum(-trades, 0.0)
    budget = cash + sells @ (1.0 - rate)
    need = buys @ (1.0 + rate)
    scale = np.divide(budget, need, out=np.ones_like(budget, dtype=float), where=need > 0)
    executed = buys * scale[:, None] - sells
    paid = sells @ rate + scale * (buys @ rate)
    neg = cash < 0
    if neg.any():
        if holdings is None:
            raise ValueError("withdrawals need the holdings to gross up sales")
        proceeds = sells @ (1.0 - rate)
        gross = np.divide(need - cash, proceeds, out=np.ones_like(proceeds), where=proceeds > 0)
        out = buys - sells * gross[:, None]
        over = neg & ((holdings + out) < -1e-9).any(axis=1)
        if over.any():
            liquid = holdings @ (1.0 - rate)
            frac = np.divide(-cash, liquid, out=np.zeros_like(liquid), where=liquid > 0)
            out = np.where(over[:, None], -holdings * np.minimum(frac, 1.0)[:, None], out)
        executed = np.where(neg[:, None], out, executed)
        paid = np.where(neg, np.abs(out) @ rate, paid)
    return executed, paid


# ---------------------------------------------------------------------------
# Contribution timing (decision D25)
# ---------------------------------------------------------------------------
def parse_step_day(day) -> int | None:
    """The contribution day as the engine uses it: None for month-end, else the day of the month (1-28).

    Accepts "month_end" or None (month-end), or a whole number 1-28 (also as a string).
    """
    if day is None or day == "month_end":
        return None
    if isinstance(day, str) and day.isdigit():
        day = int(day)
    if isinstance(day, bool) or not isinstance(day, (int, np.integer)) or not 1 <= day <= 28:
        raise ValueError(f"contribution day must be 'month_end' or a day of the month from 1 to 28, not {day!r}")
    return int(day)


def step_dates(calendar, day: int) -> tuple[pd.DatetimeIndex, pd.DatetimeIndex]:
    """(step dates, month-end label of each step's month) for contributions on day `day` of every month.

    A month's step is the first date in `calendar` (trading days, sorted) on or after its day N,
    so it can fall in the next month's first days (February with N = 27 or 28). Months whose
    step can't be known are left out: day N before the calendar starts, or no trading day on or
    after it yet. Steps are strictly increasing (a duplicate, which needs a market closure of a
    month or more, keeps the earlier month).
    """
    cal = pd.DatetimeIndex(calendar)
    months = month_end_label(cal).unique()
    target = months.to_period("M").to_timestamp() + pd.Timedelta(days=day - 1)
    pos = cal.searchsorted(target, side="left")
    ok = (target >= cal[0]) & (pos < len(cal))
    steps, months = cal[pos[ok]], months[ok]
    first = ~steps.duplicated()
    return steps[first], months[first]


# ---------------------------------------------------------------------------
# Market data (monthly returns for the engine, daily returns for drawdown paths)
# ---------------------------------------------------------------------------
_DAYS_LOCK = threading.Lock()


@dataclass
class MarketData:
    # One return per month, labeled by step: the calendar month-end by default, or the actual step date
    # with a contribution day (`for_day`). NaN where the fund has no full span of data.
    monthly: pd.DataFrame
    # union trading calendar x fund; 0 on a fund's missing days, NaN before its first price and after its last one
    daily: pd.DataFrame
    leverage: pd.Series  # fund -> leverage factor
    boundaries: dict = field(default_factory=dict)  # fund -> list[Boundary]
    inflation: pd.Series | None = None  # CPI change over each step's span, on `monthly.index`
    inflation_filled: pd.DatetimeIndex = field(default_factory=lambda: pd.DatetimeIndex([]))  # fallback months
    inflation_interpolated: pd.DatetimeIndex = field(default_factory=lambda: pd.DatetimeIndex([]))  # gaps in CPI
    is_real: bool = False  # True for the deflated copy returned by real()
    step_day: int | None = None  # None: month-end steps; N: the first trading day on or after day N
    step_month: pd.DatetimeIndex | None = None  # contribution day only: month-end label of each step's month
    daily_inflation: pd.Series | None = None  # contribution day only: per-day CPI rate on `daily.index`
    interest: pd.DataFrame | None = None  # bond funds' payout yield (annual) by month-end x fund, for taxes
    tbill: pd.Series | None = None  # T-bill rate (annual decimal) on every trading day, for return assumptions
    _deposits: dict = field(default_factory=dict, repr=False, compare=False)  # frequency -> DepositTable
    _real: MarketData | None = field(default=None, repr=False, compare=False)
    # The nominal month-end market a real copy or contribution-day market comes from (None on that market itself).
    # A day's market isn't linked from its real copy, or the two would keep each other in memory once dropped.
    _base: MarketData | None = field(default=None, repr=False, compare=False)
    _days: dict = field(default_factory=dict, repr=False, compare=False)  # month-end market: day N -> market
    _daily_all: pd.DataFrame | None = field(default=None, repr=False, compare=False)  # daily, unfinished month kept
    _cpi: pd.Series | None = field(default=None, repr=False, compare=False)  # CPI levels as loaded (FRED labels)
    _inflation_fallback: float = field(default=0.025, repr=False, compare=False)

    @property
    def funds(self) -> list[str]:
        return list(self.monthly.columns)

    def real(self) -> MarketData:
        """A copy with every return deflated by CPI (start-date dollars). Built once, then reused.

        Monthly: (1 + r) / (1 + pi) - 1. Daily: each month's inflation is spread evenly
        (geometrically) over that month's trading days, so the deflated daily returns
        compound to the deflated monthly return. Written as (r - pi) / (1 + pi), which
        returns r exactly when pi is 0. NaN (no data) stays NaN, so valid start dates don't change.
        With a contribution day, each step's pi is its span's inflation (the product of those daily rates).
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
            if self.daily_inflation is not None:
                delta = self.daily_inflation.reindex(self.daily.index).fillna(0.0).to_numpy()
            else:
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
                step_day=self.step_day,
                step_month=self.step_month,
                daily_inflation=self.daily_inflation,
                interest=self.interest,
                tbill=self.tbill,
                _base=self if self._base is None else self._base,
            )
        return self._real

    def nominal(self) -> MarketData:
        """The market a real copy was made from (this one, if it isn't a real copy)."""
        return self._base.for_day(self.step_day) if self.is_real else self

    def for_mode(self, real: bool) -> MarketData:
        return self.real() if real else self

    def for_day(self, day) -> MarketData:
        """This market with each month's step on `day`: "month_end" (or None) or 1-28 (decision D25).

        A contribution-day market is built from the month-end market's daily data, then reused while it is among
        the `MAX_DAY_MARKETS` used last. Called on a real copy, it returns the real copy of that day's market.
        """
        day = parse_step_day(day)
        if day == self.step_day:
            return self
        if self._base is not None:
            return self._base.for_day(day).for_mode(self.is_real)
        with _DAYS_LOCK:  # visitors to the public site share one market
            built = self._days.pop(day, None) or _step_market(self, day)
            self._days[day] = built  # last = used last
            while len(self._days) > MAX_DAY_MARKETS:
                del self._days[next(iter(self._days))]
        return built

    def stopped(self) -> dict[str, pd.Timestamp]:
        """Funds whose prices end before the last step -> their last price's date. It means that newer prices
        couldn't be downloaded: their returns end with the last step they reach."""
        missing = self.daily.columns[self.daily.iloc[-1].isna()]
        return {f: last for f in missing if (last := self.daily[f].last_valid_index()) is not None}

    def step_label(self, dates) -> pd.DatetimeIndex:
        """The step each date stands for, as a label of `monthly.index` (NaT if there is no such step).

        Month-end steps: the date's month-end. With a contribution day, a step date stands for
        itself and any other date for its month's step (which may fall early the next month).
        """
        months = month_end_label(dates)
        if self.step_day is None:
            return months
        idx = self.monthly.index
        own = idx.get_indexer(pd.DatetimeIndex(dates).normalize())
        pos = np.where(own >= 0, own, self.step_month.get_indexer(months))
        return pd.DatetimeIndex(idx[np.maximum(pos, 0)]).where(pos >= 0)

    def span_labels(self, dates) -> pd.DatetimeIndex:
        """For each trading day, the label of the step whose return covers it: the first step on or
        after it (NaT after the last step). Month-end steps: the day's month-end."""
        if self.step_day is None:
            return month_end_label(dates)
        idx = self.monthly.index
        pos = idx.searchsorted(pd.DatetimeIndex(dates), side="left")
        return pd.DatetimeIndex(idx[np.minimum(pos, len(idx) - 1)]).where(pos < len(idx))

    def _inflation_from(self, starts, n_months: int) -> tuple[np.ndarray, np.ndarray]:
        """(CPI change over each step of `monthly`, position of each start in it), checking that the data
        covers n_months steps after every start."""
        if self.inflation is None:
            raise ValueError("no inflation data loaded")
        index = self.monthly.index
        pos = index.get_indexer(self.step_label(np.atleast_1d(pd.to_datetime(starts))))
        if (pos < 0).any() or (pos + n_months >= len(index)).any():
            raise ValueError("start dates outside the data range")
        return self.inflation.reindex(index).to_numpy(), pos

    def inflation_windows(self, starts, n_months: int) -> np.ndarray:
        """(n_starts, n_months) CPI change over each of the n_months steps after each start."""
        pi, pos = self._inflation_from(starts, n_months)
        return sliding_window_view(pi[1:], n_months)[pos]

    def cumulative_inflation(self, starts, n_months: int) -> np.ndarray:
        """CPI rise over the n_months steps after each start (e.g. 0.8 = prices up 80%)."""
        pi, pos = self._inflation_from(starts, n_months)
        growth = np.concatenate([[1.0], np.cumprod(1.0 + pi)])
        return growth[pos + 1 + n_months] / growth[pos + 1] - 1.0

    def yield_table(self, funds: list[str]) -> np.ndarray | None:
        """(n_steps, n_funds) payout yields of the bond funds whose actual history is known, aligned with
        `monthly` (each step's month); NaN elsewhere. None if no fund in `funds` has any."""
        if self.interest is None or not set(funds) & set(self.interest.columns):
            return None
        months = self.monthly.index if self.step_month is None else self.step_month
        return self.interest.reindex(index=months, columns=list(funds)).ffill().to_numpy(dtype=float)

    def tbill_by_step(self) -> np.ndarray:
        """(n_steps,) average T-bill rate (annual decimal) over each step's span."""
        if self.tbill is None:
            raise ValueError("no T-bill rate loaded")
        days, mpos, _ = span_days(self)
        return (pd.Series(self.tbill.reindex(days).to_numpy()).groupby(mpos).mean()
                .reindex(range(len(self.monthly.index))).to_numpy())

    def valid_starts(self, funds: list[str], n_months: int) -> pd.DatetimeIndex:
        """Step labels from which every fund in `funds` has n_months of full data."""
        ok = self.monthly[funds].notna().all(axis=1).to_numpy()
        # start i is valid if months i+1..i+n_months are all ok
        csum = np.concatenate([[0], np.cumsum(ok)])
        i = np.arange(len(ok) - n_months)
        valid = (csum[i + 1 + n_months] - csum[i + 1]) == n_months
        return self.monthly.index[i[valid]]

    def window(self, funds: list[str], start, n_months: int) -> np.ndarray:
        """Monthly returns (n_months, n_funds) for the n_months steps after `start` (see `step_label`)."""
        label = self.step_label([start])[0]
        if label not in self.monthly.index:  # NaT isn't either
            raise ValueError(f"start {pd.Timestamp(start).date()} is outside the data range")
        i = self.monthly.index.get_loc(label)
        block = self.monthly[funds].iloc[i + 1 : i + 1 + n_months]
        if len(block) < n_months or block.isna().any().any():
            missing = block.columns[block.isna().any()].tolist()
            raise ValueError(
                f"not enough data for {n_months} months from {label.date()} "
                f"(have {len(block)} months; gaps in {missing or 'none'})"
            )
        return block.to_numpy()


def prepare_market(
    universe: dict[str, SplicedSeries],
    leverage: dict[str, float] | None = None,
    cpi: pd.Series | None = None,
    inflation_fallback: float = 0.025,
    step_day=None,
    interest: pd.DataFrame | None = None,
    tbill: pd.Series | float | None = None,
    tbill_fallback: float = 0.0,
) -> MarketData:
    """Build monthly + daily return tables from spliced fund series.

    The final month is dropped if the data stops before its last business day.
    `cpi` (monthly index level) is optional; without it the market has no real-dollar mode.
    step_day: "month_end" / None (default), or 1-28 for each month's step on the first trading day
    on or after that day (the same as `prepare_market(...).for_day(step_day)`).
    interest: bond funds' payout yields by month-end x fund (`bt.data.load_interest`), used only for taxes.
    tbill: annual T-bill rate, used only to move leveraged funds' returns with a return assumption
    (`bt.forecast`); tbill_fallback where it has no data.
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

    # Between a fund's first and last price, a missing day means "no move" (calendar mismatch between sources).
    # After its last price there is no data, so a month it doesn't reach the end of doesn't count.
    has = daily.notna()
    covered = has.cummax() & has[::-1].cummax()[::-1]
    daily_all = daily.where(has | ~covered, 0.0)  # kept whole for contribution-day markets
    monthly = monthly.where(covered.groupby(month_end_label(covered.index)).last())
    daily = daily_all
    last_day = daily.index[-1]
    if last_day < (last_day + pd.offsets.BMonthEnd(0)).normalize():
        monthly = monthly.iloc[:-1] if monthly.index[-1] == month_end_label([last_day])[0] else monthly
        daily = daily[daily.index <= monthly.index[-1]]

    inflation, filled, interpolated = None, pd.DatetimeIndex([]), pd.DatetimeIndex([])
    if cpi is not None:
        inflation, filled, interpolated = monthly_inflation(cpi, monthly.index, inflation_fallback)

    market = MarketData(
        monthly=monthly,
        daily=daily,
        leverage=pd.Series({f: float(leverage.get(f, 1.0)) for f in monthly.columns}),
        boundaries={f: s.boundaries for f, s in universe.items()},
        inflation=inflation,
        inflation_filled=filled,
        inflation_interpolated=interpolated,
        interest=interest,
        tbill=None if tbill is None else align_rate(tbill, daily_all.index, tbill_fallback),
        _daily_all=daily_all,
        _cpi=cpi,
        _inflation_fallback=inflation_fallback,
    )
    return market.for_day(step_day)


def _step_market(base: MarketData, day: int) -> MarketData:
    """The month-end market `base` with each month's step on day `day` (decision D25).

    Step returns compound the daily returns after one step up to and including the next. A fund's
    return for a span counts only if it has data at both steps (as a month-end return needs both
    month-ends' prices). Days after the last step are an unfinished span and are dropped.

    Inflation: each calendar month's CPI change is spread evenly (geometrically) over its trading days, and a
    span's inflation is the product of its days' rates.
    """
    daily_all = base._daily_all if base._daily_all is not None else base.daily
    funds = list(base.monthly.columns)
    daily_all = daily_all[funds]
    cal = daily_all.index
    steps, months = step_dates(cal, day)
    if len(steps) < 2:
        raise ValueError(f"not enough data for contributions on day {day}")
    span = steps.searchsorted(cal, side="left")  # each day's step: the first one on or after it
    keep = span < len(steps)
    daily, span = daily_all[keep], span[keep]

    growth = (1.0 + daily.fillna(0.0)).groupby(span).prod().to_numpy()
    covered = daily.notna().to_numpy()[daily.index.get_indexer(steps)]  # (steps, funds): has data at each step
    R = growth - 1.0
    R[1:][~(covered[:-1] & covered[1:])] = np.nan
    R[0] = np.nan
    monthly = pd.DataFrame(R, index=steps, columns=funds)

    inflation, daily_infl = None, None
    filled, interpolated = pd.DatetimeIndex([]), pd.DatetimeIndex([])
    if base._cpi is not None:
        cal_month = month_end_label(cal)
        pi_m, filled_m, interp_m = monthly_inflation(base._cpi, cal_month.unique(), base._inflation_fallback)
        n_days = pd.Series(1, index=cal).groupby(cal_month).size()
        last = cal[-1]
        if last < (last + pd.offsets.BMonthEnd(0)).normalize():  # unfinished month: assume every weekday trades
            m = n_days.index[-1]
            n_days.loc[m] = max(int(n_days.loc[m]), len(pd.bdate_range(m - pd.offsets.MonthBegin(1), m)))
        lab = month_end_label(daily.index)
        delta = (1.0 + pi_m.reindex(lab).to_numpy()) ** (1.0 / n_days.reindex(lab).to_numpy()) - 1.0
        daily_infl = pd.Series(delta, index=daily.index, name="inflation")
        inflation = pd.Series((1.0 + daily_infl).groupby(span).prod().to_numpy() - 1.0, index=steps, name="inflation")
        used = lab.unique()
        filled, interpolated = filled_m[filled_m.isin(used)], interp_m[interp_m.isin(used)]

    return MarketData(
        monthly=monthly,
        daily=daily,
        leverage=base.leverage.copy(),
        boundaries=base.boundaries,
        inflation=inflation,
        inflation_filled=filled,
        inflation_interpolated=interpolated,
        step_day=day,
        step_month=months,
        daily_inflation=daily_infl,
        interest=base.interest,
        tbill=base.tbill,
        _base=base,
    )


def load_market(settings: dict | None = None, refresh: bool = False, step_day=None) -> MarketData:
    """Convenience: build the full universe from config and prepare it (with CPI for real mode).

    If CPI can't be loaded (offline with no cache), the market still loads, without real mode; without
    the bond funds' payouts, their interest is taxed at their constant yields.
    step_day: the contribution day ("month_end" / None, or 1-28); see `MarketData.for_day`.
    """
    settings = settings or load_settings()
    universe = build_universe(settings, refresh)
    lev = {f: spec.get("leverage", 1) for f, spec in settings["funds"].items()}
    try:
        cpi = load_cpi(settings, refresh)
    except Exception as exc:  # network down and nothing cached
        log.warning("CPI unavailable (%s): real-dollar mode is off", exc)
        cpi = None
    try:
        interest = load_interest(settings, refresh)
    except Exception as exc:
        log.warning("bond payouts unavailable (%s): using constant yields", exc)
        interest = None
    return prepare_market(universe, lev, cpi, settings["inflation"]["fallback"], step_day=step_day, interest=interest,
                          tbill=load_borrow_rate(settings), tbill_fallback=settings["letf"]["borrow_rate"]["fallback"])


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
    # (n_runs, n+1, k) if keep_trades; with contributions inside the month, includes what they bought since the
    # previous step
    trades: np.ndarray | None = None
    dates: pd.DatetimeIndex | None = None  # (n+1,) step labels (month-ends by default), single runs only
    starts: pd.DatetimeIndex | None = None  # (n_runs,) start labels, batched runs
    real: bool = False  # True: values are in start-date dollars (inflation-adjusted)
    step_day: int | None = None  # contribution day of the market it ran on (None = month-end)
    costs: np.ndarray | None = None  # (n_runs, n+1) trading costs paid at each step (0 without costs)
    sold: np.ndarray | None = None  # (n_runs, n+1) dollars sold to rebalance (sales beyond what a withdrawal needs)
    withdrawn: np.ndarray | None = None  # (n_runs, n+1) amount paid out at each step; None without withdrawals
    withdraw_start: int | None = None  # first withdrawal step (None without withdrawals)
    depleted_step: np.ndarray | None = None  # (n_runs,) step at which the run ran out, -1 if it never did
    retire_value: np.ndarray | None = None  # (n_runs,) value at the first withdrawal step, before it is taken
    # Taxable accounts only (None in a tax-deferred account):
    dividend_tax: np.ndarray | None = None  # (n_runs, n+1) dividend tax paid over each step's month
    gains_tax: np.ndarray | None = None  # (n_runs, n+1) tax on realized gains, paid on anniversaries
    final_tax: np.ndarray | None = None  # (n_runs,) tax due if everything is sold at the end
    basis: np.ndarray | None = None  # (n_runs, k) cost basis at the end
    dividend_drag: np.ndarray | None = None  # (n_runs, n, k) monthly dividend-tax drag, for daily paths
    # Contributions inside the month only (None on a monthly schedule). Holdings then change between steps, so
    # the engine measures the daily drawdown itself:
    daily_drawdown: np.ndarray | None = None  # (n_runs,) daily max drawdown of the NAV (if asked for)
    daily_value: np.ndarray | None = None  # (n_runs, n, max days) value before each day's contribution, if keep_daily
    daily_nav: np.ndarray | None = None  # the same for the NAV
    flow_times: np.ndarray | None = None  # (n_runs, n+1) when each step's cash flow happens, in months, for IRR

    @property
    def n_months(self) -> int:
        return self.value.shape[1] - 1

    @property
    def withdraws(self) -> bool:
        return self.withdrawn is not None

    @property
    def taxable(self) -> bool:
        return self.final_tax is not None

    @property
    def taxes(self) -> np.ndarray:
        """(n_runs, n+1) taxes paid at each step (0 in a tax-deferred account); excludes the final bill."""
        return self.dividend_tax + self.gains_tax if self.taxable else np.zeros_like(self.value)

    @property
    def after_tax_value(self) -> np.ndarray:
        """(n_runs,) final value left after selling everything and paying the tax due."""
        return self.value[:, -1] - self.final_tax if self.taxable else self.value[:, -1]

    @property
    def depleted(self) -> np.ndarray:
        """(n_runs,) True for runs that ran out of money."""
        if self.depleted_step is None:
            return np.zeros(self.value.shape[0], dtype=bool)
        return self.depleted_step >= 0

    @property
    def alive(self) -> np.ndarray:
        """(n_runs, n+1) True up to (not including) the step at which a run ran out."""
        steps = np.arange(self.n_months + 1)
        if self.depleted_step is None:
            return np.ones(self.value.shape, dtype=bool)
        return (self.depleted_step[:, None] < 0) | (steps[None, :] < self.depleted_step[:, None])

    @property
    def total_withdrawn(self) -> np.ndarray:
        """(n_runs,) everything paid out over the run (0 without withdrawals)."""
        return np.zeros(self.value.shape[0]) if self.withdrawn is None else self.withdrawn.sum(axis=1)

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
        """(n_runs, n+1, k); NaN once a run has run out (value 0)."""
        with np.errstate(divide="ignore", invalid="ignore"):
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
                **({"withdrawn": np.cumsum(self.withdrawn[run])} if self.withdraws else {}),
                **({"taxes_paid": np.cumsum(self.taxes[run])} if self.taxable else {}),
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
    inflation: np.ndarray | None = None,
    real: bool = False,
    withdraw_rate: np.ndarray | float | None = None,
    tax: FundTaxes | None = None,
    deposits: Deposits | None = None,
    daily_drawdown: bool = True,
    keep_daily: bool = False,
) -> RunResult:
    """Simulate one or many runs. `returns` is (n_months, k) or (n_runs, n_months, k).

    costs: (k,) cost per dollar traded for each fund (0.0005 = 5 bp), or None for free trading.
    Withdrawals only (the schedule has withdrawal years):
      inflation: (n_runs, n_months) or (n_months,) monthly CPI change for months 1..n, used to raise
                 fixed_rate amounts and, with real=True, to restate amounts in start-date dollars.
                 None means no inflation.
      real:      the returns are CPI-deflated (start-date dollars).
      withdraw_rate: per-run override of schedule.withdraw_rate, shape (n_runs,) or scalar.
    tax: a taxable account's rates for these funds (`TaxPlan.for_funds`), or None for no tax. With
      real=True it needs `inflation` too, because tax is on nominal gains.
    deposits: for a schedule that adds money inside the month (see `run_deposits`); its daily growth must
      compound to `returns`. Then only:
      daily_drawdown: also walk through the days of months without contributions, to fill
                      `RunResult.daily_drawdown` (False is faster with withdrawal years).
      keep_daily: keep every day's value and NAV (single runs, for `daily_path`).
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
    taxes = None
    if tax is not None:
        if tax.drag.shape not in {(k,), (n_runs, n, k)}:
            raise ValueError("tax must hold one entry per fund, or one per run, month and fund")
        if real and inflation is None:
            raise ValueError("taxes in real dollars need inflation: gains are taxed in nominal dollars")
        taxes = TaxState(tax, n_runs, n, rate, inflation if real else None)
        if tax.drag.any():
            R = (1.0 + R) * (1.0 - tax.drag) - 1.0  # dividend tax, before everything else
    contrib = schedule.amounts(n)
    s = schedule.withdraw_start(n)  # first withdrawal step; n when there are no withdrawals
    withdrawing = s < n
    cash0 = schedule.initial + (contrib[0] if s > 0 else 0.0)
    if cash0 <= 0:
        raise ValueError("initial lump sum + first contribution must be positive")

    loop = None
    if schedule.spreads(n):
        if deposits is None:
            raise ValueError(f"a {schedule.frequency} schedule needs `deposits` (see `run_deposits`)")
        if deposits.months.shape != (n_runs, n):
            raise ValueError("deposits must name one market month per run and month")
        loop = DayLoop(deposits, targets, rule, rate, None if taxes is None else taxes.drag,
                       None if taxes is None else taxes.inflation, check=check, keep_daily=keep_daily)
    by_day = daily_drawdown or keep_daily

    value = np.empty((n_runs, n + 1))
    holdings = np.empty((n_runs, n + 1, k))
    nav = np.empty((n_runs, n + 1))
    units_hist = np.empty((n_runs, n + 1))
    contributed = np.empty(n + 1)
    trades_hist = np.zeros((n_runs, n + 1, k)) if keep_trades else None
    paid = np.zeros((n_runs, n + 1))
    sold = np.zeros((n_runs, n + 1))

    wd = None
    if withdrawing:
        wrate = schedule.withdraw_rate if withdraw_rate is None else withdraw_rate
        wd = _Withdrawals(
            rate=np.broadcast_to(np.asarray(wrate, dtype=float), (n_runs,)).copy(),
            factor=withdrawal_factors(schedule, n, inflation, real, n_runs),
            percent=schedule.withdraw_strategy == "percent_of_value",
            start=s,
            n_runs=n_runs,
            n=n,
        )
        if (wd.rate < 0).any():
            raise ValueError("withdraw_rate must be >= 0")

    if withdrawing and s == 0:
        # No accumulation years: the first withdrawal comes straight out of the lump sum.
        w0 = wd.amount(0, np.full(n_runs, cash0))
        invest = cash0 - w0
        wd.withdrawn[:, 0] = w0
        wd.retire_value[:] = cash0
        h = invest[:, None] * targets[None, :]
        if rate is not None:
            h, paid[:, 0] = apply_costs(h, invest, rate)
        units = invest.copy()  # NAV starts at 1
    else:
        h = np.tile(cash0 * targets, (n_runs, 1))
        if rate is not None:
            h, paid[:, 0] = apply_costs(h, np.full(n_runs, cash0), rate)
        units = np.full(n_runs, cash0)  # NAV starts at 1
    if taxes is not None:
        taxes.buy(h)
    total_in = cash0
    holdings[:, 0], value[:, 0], nav[:, 0], units_hist[:, 0], contributed[0] = h, h.sum(1), 1.0, units, total_in
    if keep_trades:
        trades_hist[:, 0] = h

    for t in range(1, n + 1):
        new, inside = None, None
        if loop is not None and (t < s and t < n or by_day):
            h, units, paid_inside, inside, new = loop.month(t, h, units, contrib[t] if t < s and t < n else 0.0)
        else:
            h = h * (1.0 + R[:, t - 1, :])
        pre = h.sum(axis=1)
        if wd is not None and not wd.live.all():
            with np.errstate(divide="ignore", invalid="ignore"):
                nav[:, t] = np.where(wd.live, pre / units, nav[:, t - 1])  # frozen once a run is out
        else:
            nav[:, t] = pre / units
        bill = None
        if taxes is not None:
            taxes.month(t, h, new)
            if t < n:
                bill = taxes.bill(t, pre if rate is None else h @ (1.0 - rate))
        if t < s:
            c = contrib[t]
            at_step = c if loop is None else loop.step_cash(t, c)
            cash = np.full(n_runs, c) if loop is None else at_step
            if bill is not None:
                cash = cash - bill
            tr = rule.apply(h, targets, cash, StepContext(step=t))
            if check:
                _check_trades(tr, h, cash, rule)
            sold[:, t] = np.maximum(-tr, 0.0).sum(axis=1)
            if bill is not None:  # sales that only raise cash for a tax bill aren't rebalancing
                sold[:, t] = np.where(cash < 0, np.maximum(tr, 0.0).sum(axis=1), sold[:, t])
            if rate is not None:
                tr, paid[:, t] = apply_costs(tr, cash, rate, h)
            if taxes is not None:
                taxes.trade(t, h, tr)
            h = h + tr
            h[np.abs(h) < 1e-9] = 0.0  # tidy float noise from full rebalances
            if loop is None:
                units = units + c / nav[:, t]
            else:
                units = units + np.divide(at_step, nav[:, t], out=np.zeros(n_runs), where=at_step > 0)
                paid[:, t] += paid_inside
            total_in += c
            if keep_trades:
                trades_hist[:, t] = tr if loop is None else tr + inside
        elif t < n:
            held = h
            h, units, tr, paid[:, t], sold[:, t] = wd.step(t, h, pre, units, nav[:, t], targets, rule, rate, check,
                                                           bill)
            if taxes is not None:
                taxes.trade(t, held, tr)
            if keep_trades:
                trades_hist[:, t] = tr
        holdings[:, t], value[:, t], units_hist[:, t], contributed[t] = h, h.sum(axis=1), units, total_in

    alive = np.ones((n_runs, n + 1), dtype=bool)
    if wd is not None:
        alive = (wd.depleted_step[:, None] < 0) | (np.arange(n + 1)[None, :] < wd.depleted_step[:, None])
    with np.errstate(divide="ignore", invalid="ignore"):
        w = holdings / value[..., None]  # NaN once a run is out
    if check:
        if (holdings < -1e-7).any():
            raise AssertionError(f"{rule}: negative holdings")
        if not np.allclose(w.sum(axis=2)[alive], 1.0, atol=1e-9):
            raise AssertionError(f"{rule}: weights do not sum to 1")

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
        withdrawn=None if wd is None else wd.withdrawn,
        withdraw_start=None if wd is None else s,
        depleted_step=None if wd is None else wd.depleted_step,
        retire_value=None if wd is None else wd.retire_value,
        **({} if taxes is None else dict(
            dividend_tax=taxes.dividend_tax, gains_tax=taxes.gains_tax, final_tax=taxes.final_tax(h),
            basis=taxes.basis, dividend_drag=taxes.drag)),
        **({} if loop is None else dict(
            daily_drawdown=loop.drawdown if by_day else None, daily_value=loop.value, daily_nav=loop.nav,
            flow_times=_flow_times(deposits, n, s))),
    )


def _flow_times(deposits: Deposits, n: int, s: int) -> np.ndarray:
    """(n_runs, n+1) month at which each step's cash flow counts for IRR: a contribution step's money on its
    average day (decision D37), everything else on the step."""
    times = np.tile(np.arange(n + 1, dtype=float), (len(deposits.months), 1))
    last = min(s, n)
    times[:, 1:last] -= deposits.table.early[deposits.months[:, :last - 1]]
    return times


class _Withdrawals:
    """State of the withdrawal phase for a batch of runs (decisions D22-D24)."""

    def __init__(self, rate, factor, percent, start, n_runs, n):
        self.rate, self.factor, self.percent, self.start = rate, factor, percent, start
        self.base = np.zeros(n_runs)  # rate x reference value / 12
        self.live = np.ones(n_runs, dtype=bool)
        self.withdrawn = np.zeros((n_runs, n + 1))
        self.depleted_step = np.full(n_runs, -1)
        self.retire_value = np.zeros(n_runs)

    def amount(self, t: int, pre: np.ndarray) -> np.ndarray:
        """This step's withdrawal per run. The base is reset from the pre-trade value on the first
        withdrawal step (fixed_rate) or on every withdrawal anniversary (percent_of_value)."""
        if t == self.start or (self.percent and (t - self.start) % 12 == 0):
            self.base = np.where(self.live, self.rate * pre / 12.0, 0.0)
        if t == self.start:
            self.retire_value = pre.copy()
        return np.where(self.live, self.base * self.factor[:, t], 0.0)

    def step(self, t, h, pre, units, nav_t, targets, rule, rate, check, bill=None):
        """One withdrawal step. Returns (holdings, units, executed trades, costs, rebalancing sales).

        bill: (n_runs,) tax due now (less than the cash the run could raise). It is paid first, and the
        sales raise it on top of the withdrawal.
        """
        w = self.amount(t, pre)
        liquid = pre if rate is None else h @ (1.0 - rate)
        if bill is not None:
            liquid = liquid - bill  # what's left for the withdrawal
        # Runs out now: the withdrawal takes whatever is left. "Left" allows for float dust, so a
        # withdrawal that would leave less than a millionth of a dollar empties the run cleanly.
        out = self.live & (w >= liquid - (1e-6 + 1e-12 * pre))
        cash = -np.where(out, 0.0, w)
        if bill is not None:
            cash = cash - np.where(out, 0.0, bill)
        tr = rule.apply(h, targets, cash, StepContext(step=t))
        if check:
            _check_trades(tr, h, cash, rule)
        sold = np.maximum(tr, 0.0).sum(axis=1)  # sales beyond the withdrawal (and tax) = the rule's purchases
        paid = np.zeros(len(h))
        if rate is not None:
            tr, paid = apply_costs(tr, cash, rate, h)
        if out.any():
            tr = np.where(out[:, None], -h, tr)
            if rate is not None:
                paid = np.where(out, h @ rate, paid)
            w = np.where(out, liquid, w)
            sold = np.where(out, 0.0, sold)
            self.depleted_step[out] = t
        h = h + tr
        h[np.abs(h) < 1e-9] = 0.0
        h[out] = 0.0
        with np.errstate(divide="ignore", invalid="ignore"):
            units = np.where(self.live & ~out, units - w / nav_t, 0.0)  # redeemed at NAV
        self.withdrawn[:, t] = w
        self.live = self.live & ~out
        return h, units, tr, paid, sold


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
    tax: TaxPlan | None = None,
    **kwargs,
) -> RunResult:
    """Simulate one portfolio from `start` for `years` years.

    start: a step label of `market`, or any date in a month for that month's step (month-end by
    default; with a contribution day, see `MarketData.for_day`).
    years is the whole run: with withdrawals, the accumulation years plus `schedule.withdraw_years`.
    real=True runs on CPI-deflated returns (results in start-date dollars).
    costs: fund -> cost per dollar traded (see `cost_rates`); missing funds trade free.
    tax: a taxable account's tax plan (see `bt.tax.tax_plan`), or None for a tax-deferred account.
    """
    market = market.for_mode(real)
    funds, targets = normalize_targets(weights)
    n = int(round(years * 12))
    R = market.window(funds, start, n)
    start = market.step_label([start])[0]
    infl = step_inflation(market, schedule, [start], n, tax)
    i = market.monthly.index.get_loc(start)
    dep = run_deposits(market, funds, schedule, n, np.array([i]))
    res = simulate(R, targets, schedule, rule, market.leverage[funds].to_numpy(), funds=funds,
                   costs=cost_vector(costs, funds), inflation=infl, real=market.is_real,
                   tax=fund_taxes(tax, market, funds, [start], n), deposits=dep, keep_daily=dep is not None, **kwargs)
    res.real = market.is_real
    res.step_day = market.step_day
    res.dates = market.monthly.index[i : i + n + 1]
    return res


def run_deposits(market: MarketData, funds: list[str], schedule: ContributionSchedule, n_months: int,
                 pos: np.ndarray, growth: np.ndarray | None = None) -> Deposits | None:
    """What `simulate` needs for contributions inside the month, or None on a monthly schedule.

    pos: which market months each run goes through, as in `intramonth_max_drawdown`: (n_runs,) start
    positions, or (n_runs, n_months) positions. growth: `intramonth_growth(market, funds)` without dividend
    tax (the engine applies it), if already computed.
    """
    if not schedule.spreads(n_months):
        return None
    growth = intramonth_growth(market, funds) if growth is None else growth
    months = pos[:, None] + np.arange(1, n_months + 1) if pos.ndim == 1 else pos
    return Deposits(deposit_table(market, schedule.frequency), day_growth(growth), months)


def fund_taxes(tax: TaxPlan | None, market: MarketData, funds: list[str], starts, n_months: int) -> FundTaxes | None:
    """A tax plan's rates for `funds` over the n_months steps after each start, or None for a tax-deferred account."""
    if tax is None:
        return None
    table = market.yield_table(funds) if tax.interest_history else None
    if table is None:
        return tax.for_funds(funds)
    pos = market.monthly.index.get_indexer(market.step_label(np.atleast_1d(pd.to_datetime(starts))))
    return tax.for_funds(funds, sliding_window_view(table[1:], n_months, axis=0)[pos].transpose(0, 2, 1))


def step_inflation(market: MarketData, schedule: ContributionSchedule, starts, n_months: int,
                   tax: TaxPlan | None = None):
    """CPI changes the engine needs for a plan ((n_starts, n_months)), or None when it needs none.

    Withdrawals: fixed_rate amounts rise with CPI, and real mode restates amounts in start-date
    dollars; percent_of_value in nominal dollars needs none. Taxes: real mode needs CPI, because
    tax is on nominal gains.
    """
    if not needs_inflation(market, schedule, tax):
        return None
    return market.inflation_windows(starts, n_months)


def needs_inflation(market: MarketData, schedule: ContributionSchedule, tax: TaxPlan | None = None) -> bool:
    """True when the engine needs CPI changes to run a plan (see `step_inflation`); raises if none are loaded."""
    withdrawals = schedule.withdraws and (schedule.withdraw_strategy == "fixed_rate" or market.is_real)
    if not withdrawals and not (tax is not None and market.is_real):
        return False
    if market.inflation is None:
        raise ValueError("withdrawals raised with inflation need CPI data, and none is loaded")
    return True


def dividend_decay(labels: pd.DatetimeIndex, drag: np.ndarray) -> np.ndarray:
    """(n_days, k) factor that spreads each step's dividend-tax drag evenly (geometrically) over its days:
    (1 - drag) ^ (days so far / days in the span). `labels` are the days' steps (`MarketData.span_labels`);
    drag is (k,), or (n_days, k) with each day's step's drag."""
    s = pd.Series(1.0, index=range(len(labels)))
    by = s.groupby(np.asarray(labels))
    share = (by.cumsum() / by.transform("size")).to_numpy()
    return (1.0 - np.asarray(drag)) ** share[:, None]


def intramonth_growth(market: MarketData, funds: list[str], drag: np.ndarray | None = None) -> np.ndarray:
    """(n_months_total, max_days, k): cumulative growth of each fund within each step's span
    (a calendar month by default; the days after the previous step up to this one with a contribution day).

    Days past a span's last trading day repeat the final value (no effect on min/max).
    drag: (k,) or (n_months_total, k) monthly dividend-tax drag of a taxable account, spread over each
    span's days.
    """
    days, mpos, day = span_days(market)
    d = market.daily[funds].loc[days].fillna(0.0)
    labels = market.monthly.index[mpos]
    growth = (1.0 + d).groupby(labels).cumprod().to_numpy()
    if drag is not None:
        growth = growth * dividend_decay(labels, drag if drag.ndim == 1 else drag[mpos])

    n_days = int(day.max()) + 1 if len(day) else 1
    G = np.full((len(market.monthly.index), n_days, len(funds)), np.nan)
    G[mpos, day] = growth
    G[:, 0][np.isnan(G[:, 0])] = 1.0  # months with no daily data
    for j in range(1, n_days):  # pad short months with their last value
        gap = np.isnan(G[:, j])
        G[:, j][gap] = G[:, j - 1][gap]
    return G


def daily_path(market: MarketData, result: RunResult, run: int = 0) -> pd.DataFrame:
    """Daily portfolio value and NAV for a single run (holdings fixed between steps, except for
    contributions inside the month: those values come from the engine, before each day's contribution).

    The value on each step's trading day (a month's last one by default) equals the engine's pre-trade
    value for that step. Uses the result's contribution day, the deflated daily returns if the
    result is in real dollars, and in a taxable account the dividend tax spread over each span's days.
    """
    if result.dates is None:
        raise ValueError("daily_path needs a result from run_single (dates attached)")
    market = market.for_day(result.step_day).for_mode(result.real)
    dates = result.dates
    d = market.daily.loc[(market.daily.index > dates[0]) & (market.daily.index <= dates[-1]), result.funds]
    d = d.fillna(0.0)
    label = market.span_labels(d.index)
    step = pd.Index(dates).get_indexer(label)  # step t covers the days labeled dates[t]
    first = pd.DataFrame({"value": [result.value[run, 0]], "nav": [1.0]}, index=[dates[0]])
    if result.flow_times is not None:
        if result.daily_value is None:
            raise ValueError("daily_path needs a run simulated with keep_daily=True")
        day = pd.Series(step).groupby(step).cumcount().to_numpy()
        value, nav = (x[run, step - 1, day] for x in (result.daily_value, result.daily_nav))
        nav = np.where(np.isnan(nav), result.nav[run][step], nav)  # frozen once a run is out
        return pd.concat([first, pd.DataFrame({"value": value, "nav": nav}, index=d.index)])
    growth = (1.0 + d).groupby(label).cumprod().to_numpy()
    if result.dividend_drag is not None:
        growth = growth * dividend_decay(label, result.dividend_drag[run][step - 1])
    h_prev = result.holdings[run][step - 1]  # holdings after the previous step's trades
    value = (h_prev * growth).sum(axis=1)
    units = result.units[run][step - 1]
    with np.errstate(divide="ignore", invalid="ignore"):  # no units left once a run is out: NAV frozen
        nav = np.where(units > 0, value / units, result.nav[run][step])
    out = pd.DataFrame({"value": value, "nav": nav}, index=d.index)
    return pd.concat([first, out])
