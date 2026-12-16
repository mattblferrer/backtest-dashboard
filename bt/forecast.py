"""Return assumptions: resampled history shifted to the returns you assume (decisions D38-D42).

This doesn't predict markets. History's own average is already an assumption, and a generous one for
some funds; here it is replaced by a stated one. Each fund's monthly growth is multiplied by a constant
so that its compound return over a portfolio's pool of months equals the assumption. Volatility,
crashes and the links between funds stay as they were, and so do contributions, rules, costs and taxes.

An assumption is a compound yearly return in actual dollars. Unleveraged funds take their group's
(stocks, bonds, long Treasuries) unless set on their own. Leveraged and inverse funds can't be set. Their
yearly log return changes by L x (the underlying fund's change) + (1 - L) x (change in the T-bill rate):
a 3x fund moves three times as much as its index, and pays more when borrowing costs more.

`python -m bt.forecast --check` looks at how such forecasts would have done in the past, each made from
only the data before it.
"""
from __future__ import annotations

import argparse
import logging
from dataclasses import dataclass, replace

import numpy as np
import pandas as pd

from bt.data import cached, load_fred, month_end_label
from bt.deposits import span_days

log = logging.getLogger(__name__)
NUMBERS = ("stocks", "bonds", "long_treasuries", "tbills", "inflation")


# ---------------------------------------------------------------------------
# The assumptions
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Assumptions:
    """Yearly numbers as decimals, in actual dollars. Hashable, for cache keys."""

    returns: tuple[tuple[str, float], ...]  # (unleveraged fund, compound return)
    tbills: float  # the rate leveraged funds borrow at and inverse funds earn
    inflation: float
    underlying: tuple[tuple[str, str], ...] = ()  # (leveraged or inverse fund, the unleveraged fund it follows)

    def __post_init__(self):
        if any(not r > -1 for _, r in self.returns) or not self.inflation > -1:
            raise ValueError("assumed returns and inflation must be above -100%")


def assumptions(settings: dict, numbers: dict[str, float], own: dict[str, float] | None = None) -> Assumptions:
    """Build `Assumptions` from a number for each group, `tbills` and `inflation`.

    own: {fund: return} for funds that don't take their group's number (unleveraged funds only).
    """
    cfg, own = settings["forecast"], own or {}
    wrong = sorted(set(own) - set(cfg["fund_group"]))
    if wrong:
        raise ValueError(f"{', '.join(wrong)}: only unleveraged funds can be set on their own")
    returns = {f: float(own.get(f, numbers[g])) for f, g in cfg["fund_group"].items()}
    return Assumptions(tuple(returns.items()), float(numbers["tbills"]), float(numbers["inflation"]),
                       tuple(cfg["underlying"].items()))


def group_of(settings: dict, fund: str) -> str:
    """The group a fund's return comes from (through its underlying fund if it is leveraged or inverse)."""
    cfg = settings["forecast"]
    return cfg["fund_group"][cfg["underlying"].get(fund, fund)]


def move_group(assume: Assumptions, settings: dict, group: str, points: float) -> Assumptions:
    """The same assumptions with every fund of `group` returning `points` (0.02 = 2 points) more a year."""
    groups = settings["forecast"]["fund_group"]
    return replace(assume, returns=tuple((f, r + points if groups[f] == group else r) for f, r in assume.returns))


@dataclass
class Numbers:
    """Suggested numbers, and where they come from."""

    values: dict[str, float]  # one per NUMBERS
    dates: dict[str, pd.Timestamp]  # date of each value that came from FRED
    missing: list[str]  # FRED series that couldn't be loaded (settings.yaml's dated values are used)


def starting_numbers(settings: dict, valuation: bool = False, load=load_fred) -> Numbers:
    """Today's yields and breakeven inflation, and stocks' long-run real return plus that inflation.

    valuation: use 1 / CAPE as stocks' real return instead.
    """
    cfg = settings["forecast"]
    values, dates, missing = {k: float(v) for k, v in cfg["start"].items()}, {}, []
    for key, series_id in cfg["fred"].items():
        try:
            s = load(series_id).dropna()
            values[key], dates[key] = round(float(s.iloc[-1]), 6), s.index[-1]
        except Exception as exc:  # offline with nothing cached
            log.warning("%s unavailable (%s): using settings.yaml's number", series_id, exc)
            missing.append(series_id)
    real = values.pop("stocks_real")
    if valuation:
        real = float(cfg["valuation"]["stocks_real"])
    values["stocks"] = (1.0 + real) * (1.0 + values["inflation"]) - 1.0
    return Numbers({k: values[k] for k in NUMBERS}, dates, missing)


def history_numbers(market, settings: dict, pool: np.ndarray) -> dict[str, float]:
    """What each number was over the months in `pool`, taking each group's `reference` fund."""
    market = _nominal(market)
    out = {}
    for group, spec in settings["forecast"]["groups"].items():
        r = market.monthly[spec["reference"]].to_numpy()[pool]
        out[group] = _annual(np.nanmean(np.log1p(r)))
    out["tbills"] = float(np.mean(market.tbill_by_step()[pool]))
    out["inflation"] = 0.0 if market.inflation is None else _annual(np.mean(np.log1p(_inflation(market)[pool])))
    return out


# ---------------------------------------------------------------------------
# Applying them
# ---------------------------------------------------------------------------
def _nominal(market):
    return market._nominal if market.is_real else market


def _inflation(market) -> np.ndarray:
    return market.inflation.reindex(market.monthly.index).to_numpy()


def _annual(monthly_log: float) -> float:
    return float(np.expm1(12.0 * monthly_log))


@dataclass(frozen=True)
class Shift:
    """Constants that move one portfolio's history to the assumptions, as monthly log growth."""

    funds: np.ndarray  # (k,) in the market's own dollars (start-date dollars for a real market)
    inflation: float

    def returns(self, R: np.ndarray) -> np.ndarray:
        """Shifted monthly returns; the last axis is the funds."""
        return (1.0 + R) * np.exp(self.funds) - 1.0

    def inflation_rates(self, pi: np.ndarray) -> np.ndarray:
        return (1.0 + pi) * np.exp(self.inflation) - 1.0

    def growth(self, market, G: np.ndarray) -> np.ndarray:
        """`intramonth_growth`'s (S, D, k) table, with the shift spread evenly over each month's days."""
        _, mpos, _ = span_days(market)
        n_days = np.maximum(np.bincount(mpos, minlength=G.shape[0]), 1)
        part = np.minimum((np.arange(G.shape[1]) + 1) / n_days[:, None], 1.0)
        return G * np.exp(part[:, :, None] * self.funds)


def monthly_shift(market, funds: list[str], pool: np.ndarray, assume: Assumptions) -> Shift:
    """How far to move each of `funds` (and inflation) so the months in `pool` match the assumptions.

    market may be nominal or real: the assumptions are in actual dollars either way.
    """
    nominal = _nominal(market)
    returns, underlying = dict(assume.returns), dict(assume.underlying)

    def unleveraged(fund: str) -> float:
        if fund not in returns:
            raise ValueError(f"no return assumption for {fund}")
        return np.log1p(returns[fund]) / 12.0 - np.nanmean(np.log1p(nominal.monthly[fund].to_numpy()[pool]))

    out = []
    for fund in funds:
        if fund not in underlying:
            out.append(unleveraged(fund))
            continue
        L = float(nominal.leverage[fund])
        rate = (assume.tbills - nominal.tbill_by_step()[pool].mean()) / 12.0
        out.append(L * unleveraged(underlying[fund]) + (1.0 - L) * rate)
    prices = 0.0
    if nominal.inflation is not None:
        prices = np.log1p(assume.inflation) / 12.0 - np.mean(np.log1p(_inflation(nominal)[pool]))
    return Shift(np.array(out) - (prices if market.is_real else 0.0), float(prices))


def assumption_table(market, funds: list[str], pool: np.ndarray, assume: Assumptions) -> pd.DataFrame:
    """Compound yearly return of each fund over `pool` (`history`) and with the assumptions (`assumed`), in
    actual dollars, plus rows for `T-bills` and `Inflation`."""
    market = _nominal(market)
    shift = monthly_shift(market, funds, pool, assume)
    with np.errstate(divide="ignore"):  # a fund that was wiped out: -100% either way
        logs = np.log1p(market.monthly[funds].to_numpy()[pool]).mean(axis=0)
    rows = {f: (_annual(a), _annual(a + s)) for f, a, s in zip(funds, logs, shift.funds)}
    if market.tbill is not None:
        rows["T-bills"] = (float(market.tbill_by_step()[pool].mean()), assume.tbills)
    if market.inflation is not None:
        rows["Inflation"] = (_annual(np.mean(np.log1p(_inflation(market)[pool]))), assume.inflation)
    return pd.DataFrame.from_dict(rows, orient="index", columns=["history", "assumed"])


# ---------------------------------------------------------------------------
# Track record: the same kind of forecast, made in the past
# ---------------------------------------------------------------------------
def past_forecasts(returns: pd.Series, guide: pd.Series, years: int, min_history: int = 12) -> pd.DataFrame:
    """Forecasts of the next `years` years' compound return, one row per past month-end.

    returns: monthly returns. guide: the yearly return a guide (a bond yield, say) pointed to at each
    month-end. Columns: guide, average (the compound return so far, after at least `min_history` months)
    and actual. The two forecasts use nothing after their own month-end.
    """
    r = np.log1p(returns.dropna())
    n = years * 12
    so_far = np.expm1(r.expanding(min_history).mean() * 12)
    ahead = np.expm1(r.rolling(n).sum().shift(-n) / years)
    return pd.DataFrame({"guide": guide.reindex(r.index), "average": so_far, "actual": ahead}).dropna()


def typical_miss(forecasts: pd.DataFrame) -> pd.Series:
    """Root-mean-square miss of each forecast, in return a year."""
    miss = forecasts[["guide", "average"]].sub(forecasts["actual"], axis=0)
    return np.sqrt((miss ** 2).mean())


def range_record(returns: pd.Series, years: int, first_start, *, n_paths: int = 500, mean_block: float = 12.0,
                 seed: int = 12345, every: int = 3) -> pd.DataFrame:
    """Where what happened fell in the range resampled from only the months before each start.

    One row per start (every `every` months from `first_start`): `rank`, the share of paths that ended below
    the actual return of the next `years` years (0.05 to 0.95 is inside the 5th-95th percentile range).
    """
    from bt.montecarlo import bootstrap_months

    r = np.log1p(returns.dropna())
    x, n = r.to_numpy(), years * 12
    first = r.index.searchsorted(pd.Timestamp(first_start))
    rows = {}
    for i in range(first, len(x) - n, every):  # start at month-end i: months 0..i are known
        months = bootstrap_months(np.arange(i + 1), n_paths, n, mean_block, seed)
        rows[r.index[i]] = float((x[months].sum(axis=1) < x[i + 1:i + 1 + n].sum()).mean())
    return pd.DataFrame({"rank": rows})


def shiller_returns(table: pd.DataFrame) -> pd.Series:
    """Monthly S&P returns after inflation, dividends included, from Shiller's table (1871 on)."""
    price, cpi = table["SP500"], table["Consumer Price Index"]
    r = (price + table["Dividend"] / 12.0) / price.shift(1) * cpi.shift(1) / cpi - 1.0
    return r.dropna()


def load_shiller(settings: dict, refresh: bool = False) -> tuple[pd.Series, pd.Series]:
    """(CAPE ratio, monthly real S&P returns) by month-end, from a public copy of Robert Shiller's data.

    Used only for the track record.
    """
    def column(pick):
        def fetch() -> pd.Series:
            d = pd.read_csv(settings["forecast"]["cape_url"], parse_dates=["Date"]).set_index("Date")
            d.index = d.index.as_unit("ns")
            return pick(d)
        return fetch

    cape = cached("shiller_cape", column(lambda d: d["PE10"][d["PE10"] > 0].dropna()), refresh=refresh)
    real = cached("shiller_real_returns", column(shiller_returns), refresh=refresh)
    for s in (cape, real):
        s.index = month_end_label(s.index)
    return cape, real


def track_record(market, settings: dict) -> dict[str, pd.DataFrame]:
    """The three checks: `bonds` and `stocks` (typical miss of each forecast) and `range` (how often what
    happened fell inside the 5th-95th percentile range). `stocks` is the S&P after inflation in Shiller's data,
    whose average so far goes back to 1871; `range` is 100% VOO's chain after inflation."""
    market = _nominal(market).for_day(None)
    cfg = settings["forecast"]
    bonds = {}
    for group in ("bonds", "long_treasuries"):
        fund = cfg["groups"][group]["reference"]
        y = load_fred(cfg["fred"][group])
        y.index = month_end_label(y.index)
        f = past_forecasts(market.monthly[fund], y, 10)
        bonds[fund] = {"starts": len(f), "first": f.index[0], "last": f.index[-1], **typical_miss(f)}
    stocks = {}
    try:
        cape, shiller = load_shiller(settings)
    except Exception as exc:
        log.warning("Shiller's data unavailable (%s): leaving that check out", exc)
    else:
        f = past_forecasts(shiller, 1.0 / cape, 20)
        for since in ("1926-01-01", "1985-01-01"):
            part = f[f.index >= since]
            stocks[f"Starts since {since[:4]}"] = {"starts": len(part), "first": part.index[0],
                                                         "last": part.index[-1], **typical_miss(part)}
    inside, real = {}, market.real().monthly["VOO"]
    for years in (10, 20):
        rank = range_record(real, years, "1947-12-31")["rank"]
        inside[years] = {"starts": len(rank), "inside": float(rank.between(0.05, 0.95).mean()),
                         "below": float((rank < 0.05).mean()), "above": float((rank > 0.95).mean()),
                         "middle": float(rank.median()),
                         "separate": (rank.index[-1] - rank.index[0]).days / 365.25 / years + 1}
    return {"bonds": pd.DataFrame(bonds).T, "stocks": pd.DataFrame(stocks).T, "range": pd.DataFrame(inside).T}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _main() -> None:
    ap = argparse.ArgumentParser(description="Return assumptions: today's starting numbers and their track record.")
    ap.add_argument("--check", action="store_true", help="how such forecasts would have done in the past")
    args = ap.parse_args()

    from bt.config import load_portfolios, load_settings
    from bt.engine import load_market
    from bt.montecarlo import history_pool

    settings = load_settings()
    market = load_market(settings)
    pd.set_option("display.width", 200)
    nums = {"starting": starting_numbers(settings).values,
            "valuation": starting_numbers(settings, valuation=True).values}
    print(pd.DataFrame(nums).mul(100).round(2).to_string())
    assume = assumptions(settings, nums["starting"])
    for name, weights in load_portfolios().items():
        table = assumption_table(market, list(weights), history_pool(market, list(weights)), assume)
        print(f"\n{name} (% a year)\n{table.mul(100).round(2).to_string()}")
    if args.check:
        for name, table in track_record(market, settings).items():
            print(f"\n{name}\n{table.to_string()}")


if __name__ == "__main__":
    _main()
