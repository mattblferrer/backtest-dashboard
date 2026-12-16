"""Taxes in a taxable account (Phase 13, decisions D26-D28).

Accounts: `tax_deferred` (the default: no tax, so no `TaxPlan` and results are bit-identical) or
`taxable`. In a taxable account:

Dividends   Every month each fund pays yield / 12 of its value, and what is left after tax is
            reinvested. Each fund has the share of its payouts taxed as ordinary income (bond
            interest: all of it); that share is taxed at `ordinary_rate` and the rest at
            `dividend_rate`. Fund returns already include payouts, so the tax is a drag: growth is
            multiplied by 1 - yield x rate / 12. The reinvested part is a purchase, so it adds to
            the fund's cost basis (it isn't taxed again as a gain). Yields are constant, except
            that bond funds can use what they actually paid (`interest_history`,
            `MarketData.yield_table`).
Gains       Average-cost basis per fund. Buys add what they cost (trading costs included); a sale
            removes its share of the fund's basis and realizes proceeds (net of trading costs)
            minus that. Shares sold are the oldest first (FIFO), which is how the IRS counts
            holding periods under average cost: a gain on shares bought less than 12 steps ago is
            short-term, taxed at `ordinary_rate`; the rest is long-term, taxed at `gains_rate`.
            On each anniversary of the start date the year's gains are taxed, after netting
            (`net_gains`); net losses carry forward, short- and long-term separately.
            The engine pays the bill out of that step's cash: the contribution minus the tax, or
            the withdrawal plus the tax, with the rule selling as for a withdrawal when that is
            negative (D23). Gains realized by those sales are taxed the next year.
Liquidation The final step is valuation only, so `final_tax` is the bill for cashing out there:
            the tax on unrealized gains plus gains realized since the last bill, net of losses
            carried forward, plus anything unpaid. Value is reported before and after it.

Taxes are like trading costs: they lower holdings and NAV and aren't an investor cash flow.
Tax is on nominal gains (D28). In real mode every dollar amount carried from month to month
(basis, realized gains, losses carried forward) is deflated by the month's inflation, so a real
run of a lump-sum plan is exactly the nominal run divided by the price level.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from bt.deposits import MonthBuys

ACCOUNTS = ("tax_deferred", "taxable")
MAX_BILL_SHARE = 0.99  # a bill never takes more than this share of the portfolio; the rest is owed next year
LONG_TERM_STEPS = 12  # shares held this many monthly steps are long-term


@dataclass(frozen=True)
class FundTaxes:
    """A `TaxPlan` for one portfolio's funds, in order: what `simulate` needs.

    The two arrays are (k,) when every yield is constant, else (n_runs, n_months, k).
    """

    drag: np.ndarray  # share of each fund's value lost to dividend tax each month
    reinvested: np.ndarray  # after-tax dividend as a share of the fund's value after that drag
    gains_rate: float  # long-term gains
    short_rate: float | None = None  # short-term gains (None: the same as gains_rate)

    def tile(self, m: int) -> FundTaxes:
        """The same taxes for `m` copies of the runs, stacked."""
        if self.drag.ndim < 3:
            return self
        return FundTaxes(np.tile(self.drag, (m, 1, 1)), np.tile(self.reinvested, (m, 1, 1)), self.gains_rate,
                         self.short_rate)


@dataclass(frozen=True)
class TaxPlan:
    """Tax rates and dividend yields (annual decimals) of a taxable account. Hashable, for cache keys.

    ordinary_rate: on short-term gains and on the `ordinary` share of each fund's payouts. None: no
    separate rate (short-term gains pay gains_rate and all payouts pay dividend_rate).
    """

    dividend_rate: float = 0.0
    gains_rate: float = 0.0
    yields: tuple[tuple[str, float], ...] = ()  # (fund, dividend yield)
    ordinary_rate: float | None = None
    ordinary: tuple[tuple[str, float], ...] = ()  # (fund, share of payouts taxed as ordinary income)
    interest_history: bool = False  # bond funds' actual past payouts instead of their constant yield

    def __post_init__(self):
        for name in ("dividend_rate", "gains_rate", "ordinary_rate"):
            rate = getattr(self, name)
            if rate is not None and not 0 <= rate < 1:
                raise ValueError(f"{name} must be in [0, 1)")
        if any(not 0 <= y < 1 for _, y in self.yields):
            raise ValueError("dividend yields must be in [0, 1)")
        if any(not 0 <= x <= 1 for _, x in self.ordinary):
            raise ValueError("ordinary-income shares must be in [0, 1]")

    def for_funds(self, funds, yields: np.ndarray | None = None) -> FundTaxes:
        """yields: (..., k) yields that replace the constant ones where they aren't NaN (bond funds'
        actual payouts; see `MarketData.yield_table`)."""
        table, ordinary = dict(self.yields), dict(self.ordinary)
        missing = [f for f in funds if f not in table]
        if missing:
            raise ValueError(f"no dividend yield for {', '.join(missing)}")
        y = np.array([table[f] for f in funds], dtype=float)
        if yields is not None:
            y = np.where(np.isnan(yields), y, yields)
        rate = np.array([self.payout_rate(ordinary.get(f, 0.0)) for f in funds])
        drag = y / 12.0 * rate
        return FundTaxes(drag=drag, reinvested=y / 12.0 * (1.0 - rate) / (1.0 - drag),
                         gains_rate=float(self.gains_rate), short_rate=self.ordinary_rate)

    def payout_rate(self, ordinary_share: float) -> float:
        """Tax rate on a fund's payouts, given the share of them taxed as ordinary income."""
        if self.ordinary_rate is None:
            return self.dividend_rate
        return (1.0 - ordinary_share) * self.dividend_rate + ordinary_share * self.ordinary_rate


def tax_plan(settings: dict, funds=None, account: str | None = None, dividend_rate: float | None = None,
             gains_rate: float | None = None, yields: dict[str, float] | None = None,
             ordinary_rate: float | None = None, ordinary: dict[str, float] | None = None,
             interest_history: bool = True) -> TaxPlan | None:
    """The tax plan for `funds` from settings (`tax`), with optional overrides (UI inputs).

    None for a tax-deferred account. Funds missing from the yield and ordinary-income tables use their
    `default` entries. interest_history: use the actual payouts of the bond funds settings list for it
    (no effect unless one of `funds` is among them).
    """
    cfg = settings.get("tax", {})
    account = account or cfg.get("account", "tax_deferred")
    if account not in ACCOUNTS:
        raise ValueError(f"account must be one of {ACCOUNTS}, not {account!r}")
    if account == "tax_deferred":
        return None
    funds = list(settings["funds"]) if funds is None else list(funds)

    def per_fund(table: dict) -> tuple[tuple[str, float], ...]:
        return tuple((f, float(table.get(f, table.get("default", 0.0)))) for f in funds)

    def pick(override, key):
        return float(cfg[key] if override is None else override)

    return TaxPlan(
        dividend_rate=pick(dividend_rate, "dividend_rate"),
        gains_rate=pick(gains_rate, "capital_gains_rate"),
        yields=per_fund({**cfg.get("dividend_yield", {}), **(yields or {})}),
        ordinary_rate=pick(ordinary_rate, "ordinary_rate"),
        ordinary=per_fund({**cfg.get("ordinary_share", {}), **(ordinary or {})}),
        interest_history=interest_history and bool(set(funds) & set(cfg.get("interest_history", []))),
    )


def net_gains(short: np.ndarray, long: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """A net loss of one kind cancels gains of the other. Returns (short, long) after that."""
    a = np.minimum(np.maximum(short, 0.0), np.maximum(-long, 0.0))  # long losses against short gains
    b = np.minimum(np.maximum(long, 0.0), np.maximum(-short, 0.0))  # short losses against long gains
    return short - a + b, long + a - b


class TaxState:
    """Cost basis, share ages and tax bills for a batch of runs while `simulate` steps through them."""

    def __init__(self, tax: FundTaxes, n_runs: int, n_months: int, cost_rate: np.ndarray | None = None,
                 inflation: np.ndarray | None = None):
        """inflation: (n_runs, n_months) or (n_months,) CPI change per step, for real-dollar runs only."""
        k = tax.drag.shape[-1]
        self.gains_rate = tax.gains_rate
        self.short_rate = tax.gains_rate if tax.short_rate is None else tax.short_rate
        self.drag = np.broadcast_to(tax.drag, (n_runs, n_months, k))
        self.reinvested = np.broadcast_to(tax.reinvested, (n_runs, n_months, k))
        self.cost = np.zeros(k) if cost_rate is None else cost_rate
        self.inflation = None if inflation is None else np.broadcast_to(
            np.asarray(inflation, dtype=float), (n_runs, n_months))
        self.basis = np.zeros((n_runs, k))
        # Share counts, in arbitrary units that market moves don't change. `recent[t % 12]` holds the shares
        # bought at step t, until they turn long-term 12 steps later. Sales needn't be taken out of it: the
        # oldest shares go first, so the young ones left are min(shares, recent.sum()).
        self.shares = np.zeros((n_runs, k))
        self.recent = np.zeros((LONG_TERM_STEPS, n_runs, k))
        self.realized = np.zeros(n_runs)  # net long-term gains realized since the last bill
        self.realized_short = np.zeros(n_runs)  # net short-term gains
        self.carryforward = np.zeros(n_runs)  # long-term losses still to offset (>= 0)
        self.carryforward_short = np.zeros(n_runs)
        self.owed = np.zeros(n_runs)  # part of a bill the portfolio couldn't pay
        self.dividend_tax = np.zeros((n_runs, n_months + 1))
        self.gains_tax = np.zeros((n_runs, n_months + 1))

    def buy(self, h: np.ndarray) -> None:
        """The start date's purchase of holdings `h`."""
        self.basis = h * (1.0 + self.cost)
        self.shares = h.copy()
        self.recent[0] = h

    def month(self, t: int, h: np.ndarray, new: MonthBuys | None = None) -> None:
        """After step t's market move: `h` are holdings net of dividend tax.

        new: what contributions bought inside the month (included in `h`). It is taxed on the part of the
        month's dividend it was held for, and its shares count as bought at step t.
        """
        if self.inflation is not None:
            p = 1.0 + self.inflation[:, t - 1]
            self.basis = self.basis / p[:, None]
            self.realized, self.realized_short = self.realized / p, self.realized_short / p
            self.carryforward, self.carryforward_short = self.carryforward / p, self.carryforward_short / p
            self.owed = self.owed / p
        drag, reinvested = self.drag[:, t - 1], self.reinvested[:, t - 1]
        if new is None:
            bought = self.shares * (reinvested / (1.0 - reinvested))
        else:
            added = self._new_shares(h, new.value)
            self.basis = self.basis + new.basis
            full, h = h, h - new.missed  # from here on, `h` is what earned the month's dividend
            self.shares = self.shares + added
            part = reinvested * np.divide(h, full, out=np.zeros_like(h), where=full > 0)
            bought = added + self.shares * (part / (1.0 - part))
            self.shares = self.shares - added
        self.basis = self.basis + h * reinvested
        self.shares = self.shares + bought
        self.recent[t % LONG_TERM_STEPS] = bought  # replaces the shares that just turned long-term
        self.dividend_tax[:, t] = (h * (drag / (1.0 - drag))).sum(axis=1)

    def _new_shares(self, h: np.ndarray, value: np.ndarray) -> np.ndarray:
        """Shares that purchases now worth `value` got, at the price of the shares already held."""
        old = h - value
        dead = old <= 1e-12 * h  # nothing was held, or it was wiped out: start a new count
        self.shares = np.where(dead, 0.0, self.shares)
        self.recent = np.where(dead, 0.0, self.recent)
        return np.where(dead, value, value * np.divide(self.shares, old, out=np.zeros_like(h), where=~dead))

    def bill(self, t: int, liquid: np.ndarray) -> np.ndarray:
        """(n_runs,) tax to pay at step t: 0 except on anniversaries. `liquid`: cash the portfolio could raise."""
        if t % 12:
            return np.zeros(len(liquid))
        short, long = net_gains(self.realized_short - self.carryforward_short, self.realized - self.carryforward)
        due = self.owed + self._tax(short, long)
        pay = np.minimum(due, MAX_BILL_SHARE * np.maximum(liquid, 0.0))
        self.owed = due - pay
        self.carryforward_short, self.carryforward = np.maximum(-short, 0.0), np.maximum(-long, 0.0)
        self.realized, self.realized_short = np.zeros_like(long), np.zeros_like(short)
        self.gains_tax[:, t] = pay
        return pay

    def _tax(self, short: np.ndarray, long: np.ndarray) -> np.ndarray:
        return self.short_rate * np.maximum(short, 0.0) + self.gains_rate * np.maximum(long, 0.0)

    def trade(self, t: int, h: np.ndarray, trades: np.ndarray) -> None:
        """Book step t's executed `trades`, made from holdings `h`."""
        buys, sells = np.maximum(trades, 0.0), np.maximum(-trades, 0.0)
        if sells.any():
            share = np.divide(sells, h, out=np.zeros_like(h), where=h > 0)
            share = np.where(share > 1.0 - 1e-12, 1.0, share)  # a full sale removes the whole basis
            gone = self.basis * share
            gain = sells * (1.0 - self.cost) - gone
            short = gain * self._sell_shares(share)
            self.realized_short = self.realized_short + short.sum(axis=1)
            self.realized = self.realized + (gain - short).sum(axis=1)
            self.basis = self.basis - gone
        self.basis = self.basis + buys * (1.0 + self.cost)
        # A fund worth nothing (wiped out) has no price: what is bought next starts a new count.
        dead = h <= 0
        if dead.any():
            self.shares[dead] = 0.0
            self.recent[:, dead] = 0.0
        bought = np.where(dead, buys, buys * np.divide(self.shares, h, out=np.zeros_like(h), where=~dead))
        self.shares = self.shares + bought
        self.recent[t % LONG_TERM_STEPS] += bought

    def _sell_shares(self, share: np.ndarray) -> np.ndarray:
        """Sell `share` of every fund's shares, oldest first. Returns the part of each sale that is short-term."""
        sold = share * self.shares
        short = sold - np.maximum(self.shares - self.recent.sum(axis=0), 0.0)
        short = np.where(short > 1e-9 * self.shares, short, 0.0)  # ignore float dust
        self.shares = self.shares - sold
        return np.divide(short, sold, out=np.zeros_like(sold), where=sold > 0)

    def final_tax(self, h: np.ndarray) -> np.ndarray:
        """(n_runs,) bill for selling everything at the end (never more than the value)."""
        gain = h - self.basis
        share = np.divide(self.recent.sum(axis=0), self.shares, out=np.zeros_like(h), where=self.shares > 0)
        young = gain * np.minimum(share, 1.0)
        short, long = net_gains(young.sum(axis=1) + self.realized_short - self.carryforward_short,
                                (gain - young).sum(axis=1) + self.realized - self.carryforward)
        return np.minimum(self.owed + self._tax(short, long), h.sum(axis=1))
