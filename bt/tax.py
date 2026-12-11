"""Taxes in a taxable account (Phase 13, decisions D26-D28).

Accounts: `tax_deferred` (the default: no tax, so no `TaxPlan` and results are bit-identical) or
`taxable`. In a taxable account:

Dividends   Every month each fund pays yield / 12 of its value, taxed at `dividend_rate`, and what
            is left after tax is reinvested. Fund returns already include dividends, so the tax is
            a drag: growth is multiplied by 1 - yield x dividend_rate / 12. The reinvested part is
            a purchase, so it adds to the fund's cost basis (it isn't taxed again as a gain).
Gains       Average-cost basis per fund. Buys add what they cost (trading costs included); a sale
            removes its share of the fund's basis and realizes proceeds (net of trading costs)
            minus that. On each anniversary of the start date the year's net realized gains, less
            losses carried forward, are taxed at `gains_rate`; a net loss is carried forward.
            The engine pays the bill out of that step's cash: the contribution minus the tax, or
            the withdrawal plus the tax, with the rule selling as for a withdrawal when that is
            negative (D23). Gains realized by those sales are taxed the next year.
Liquidation The final step is valuation only, so `final_tax` is the bill for cashing out there:
            gains_rate x max(0, unrealized gains + gains realized since the last bill - losses
            carried forward), plus anything unpaid. Value is reported before and after it.

Taxes are like trading costs: they lower holdings and NAV and aren't an investor cash flow.
Tax is on nominal gains (D28). In real mode every dollar amount carried from month to month
(basis, realized gains, losses carried forward) is deflated by the month's inflation, so a real
run of a lump-sum plan is exactly the nominal run divided by the price level.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

ACCOUNTS = ("tax_deferred", "taxable")
MAX_BILL_SHARE = 0.99  # a bill never takes more than this share of the portfolio; the rest is owed next year


@dataclass(frozen=True)
class FundTaxes:
    """A `TaxPlan` for one portfolio's funds, in order: what `simulate` needs."""

    drag: np.ndarray  # (k,) share of each fund's value lost to dividend tax every month
    reinvested: np.ndarray  # (k,) after-tax dividend as a share of the fund's value after that drag
    gains_rate: float


@dataclass(frozen=True)
class TaxPlan:
    """Tax rates and dividend yields (annual decimals) of a taxable account. Hashable, for cache keys."""

    dividend_rate: float = 0.0
    gains_rate: float = 0.0
    yields: tuple[tuple[str, float], ...] = ()  # (fund, dividend yield)

    def __post_init__(self):
        for name in ("dividend_rate", "gains_rate"):
            if not 0 <= getattr(self, name) < 1:
                raise ValueError(f"{name} must be in [0, 1)")
        if any(not 0 <= y < 1 for _, y in self.yields):
            raise ValueError("dividend yields must be in [0, 1)")

    def for_funds(self, funds) -> FundTaxes:
        table = dict(self.yields)
        missing = [f for f in funds if f not in table]
        if missing:
            raise ValueError(f"no dividend yield for {', '.join(missing)}")
        month = np.array([table[f] for f in funds], dtype=float) / 12.0
        drag = month * self.dividend_rate
        return FundTaxes(drag=drag, reinvested=month * (1.0 - self.dividend_rate) / (1.0 - drag),
                         gains_rate=float(self.gains_rate))


def tax_plan(settings: dict, funds=None, account: str | None = None, dividend_rate: float | None = None,
             gains_rate: float | None = None, yields: dict[str, float] | None = None) -> TaxPlan | None:
    """The tax plan for `funds` from settings (`tax`), with optional overrides (UI inputs).

    None for a tax-deferred account. Funds missing from the yield table use its `default` entry.
    """
    cfg = settings.get("tax", {})
    account = account or cfg.get("account", "tax_deferred")
    if account not in ACCOUNTS:
        raise ValueError(f"account must be one of {ACCOUNTS}, not {account!r}")
    if account == "tax_deferred":
        return None
    table = {**cfg.get("dividend_yield", {}), **(yields or {})}
    funds = list(settings["funds"]) if funds is None else list(funds)
    return TaxPlan(
        dividend_rate=float(cfg["dividend_rate"] if dividend_rate is None else dividend_rate),
        gains_rate=float(cfg["capital_gains_rate"] if gains_rate is None else gains_rate),
        yields=tuple((f, float(table.get(f, table.get("default", 0.0)))) for f in funds),
    )


class TaxState:
    """Cost basis and tax bills for a batch of runs while `simulate` steps through them."""

    def __init__(self, tax: FundTaxes, n_runs: int, n_months: int, cost_rate: np.ndarray | None = None,
                 inflation: np.ndarray | None = None):
        """inflation: (n_runs, n_months) or (n_months,) CPI change per step, for real-dollar runs only."""
        k = len(tax.drag)
        self.tax = tax
        self.cost = np.zeros(k) if cost_rate is None else cost_rate
        self.inflation = None if inflation is None else np.broadcast_to(
            np.asarray(inflation, dtype=float), (n_runs, n_months))
        self.basis = np.zeros((n_runs, k))
        self.realized = np.zeros(n_runs)  # net gains realized since the last bill
        self.carryforward = np.zeros(n_runs)  # losses still to offset (>= 0)
        self.owed = np.zeros(n_runs)  # part of a bill the portfolio couldn't pay
        self.dividend_tax = np.zeros((n_runs, n_months + 1))
        self.gains_tax = np.zeros((n_runs, n_months + 1))

    def buy(self, h: np.ndarray) -> None:
        """The start date's purchase of holdings `h`."""
        self.basis = h * (1.0 + self.cost)

    def month(self, t: int, h: np.ndarray) -> None:
        """After step t's market move: `h` are holdings net of dividend tax."""
        if self.inflation is not None:
            p = 1.0 + self.inflation[:, t - 1]
            self.basis = self.basis / p[:, None]
            self.realized, self.carryforward, self.owed = self.realized / p, self.carryforward / p, self.owed / p
        self.basis = self.basis + h * self.tax.reinvested
        self.dividend_tax[:, t] = h @ (self.tax.drag / (1.0 - self.tax.drag))

    def bill(self, t: int, liquid: np.ndarray) -> np.ndarray:
        """(n_runs,) tax to pay at step t: 0 except on anniversaries. `liquid`: cash the portfolio could raise."""
        if t % 12:
            return np.zeros(len(liquid))
        net = self.realized - self.carryforward
        due = self.owed + self.tax.gains_rate * np.maximum(net, 0.0)
        pay = np.minimum(due, MAX_BILL_SHARE * np.maximum(liquid, 0.0))
        self.owed, self.carryforward = due - pay, np.maximum(-net, 0.0)
        self.realized = np.zeros_like(net)
        self.gains_tax[:, t] = pay
        return pay

    def trade(self, h: np.ndarray, trades: np.ndarray) -> None:
        """Book executed `trades` made from holdings `h`."""
        buys, sells = np.maximum(trades, 0.0), np.maximum(-trades, 0.0)
        share = np.divide(sells, h, out=np.zeros_like(h), where=h > 0)
        share = np.where(share > 1.0 - 1e-12, 1.0, share)  # a full sale removes the whole basis
        gone = self.basis * share
        self.realized = self.realized + (sells * (1.0 - self.cost) - gone).sum(axis=1)
        self.basis = self.basis - gone + buys * (1.0 + self.cost)

    def final_tax(self, h: np.ndarray) -> np.ndarray:
        """(n_runs,) bill for selling everything at the end (never more than the value)."""
        value = h.sum(axis=1)
        net = value - self.basis.sum(axis=1) + self.realized - self.carryforward
        return np.minimum(self.owed + self.tax.gains_rate * np.maximum(net, 0.0), value)
