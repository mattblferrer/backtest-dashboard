"""Monte Carlo: resampled history (decisions D29, D30).

Each path is a possible future made by replaying past months in a new order: a stationary block
bootstrap (Politis & Romano). A path is a chain of blocks of consecutive historical months. Every
block starts at a random month of the pool, its length is geometric with mean `mean_block` (12), and
a block that reaches the end of the pool wraps to its start.

Whole months are sampled, the same ones for every fund: a sampled month brings each fund's return,
its daily path within the month (so drawdowns stay daily), that month's inflation and the bond funds'
payout yields. The links between funds, and with inflation, are therefore kept inside each block.
Nothing else about the engine changes: contribution day, costs, taxes, withdrawals and real dollars
work as in a rolling window, because only the returns tensor is replaced.

The pool is the months where every fund of the portfolio has data, optionally from a year on. Every
rule runs on the same paths, and so does every portfolio with the same pool.

With return assumptions (`assume`, see `bt.forecast`) every sampled month is shifted by a constant per fund,
so that the pool's average matches the assumption. Without them nothing changes.

This can only reshuffle the past. Blocks keep patterns that play out within about a year; slower ones
(multi-year crashes and recoveries, a decade of inflation) are broken up at the block edges.
"""
from __future__ import annotations

import argparse
import time
from dataclasses import dataclass

import numpy as np
import pandas as pd

from bt.deposits import FREQUENCIES
from bt.engine import (
    ContributionSchedule,
    MarketData,
    RunResult,
    cost_rates,
    cost_vector,
    intramonth_growth,
    needs_inflation,
    normalize_targets,
    run_deposits,
    simulate,
)
from bt.forecast import Assumptions, Shift, monthly_shift
from bt.rolling import (
    PERCENTILES,
    RollingTimings,
    default_rules,
    percentile_table,
    run_batch,
    run_rolling,
)
from bt.rules import Rule
from bt.tax import FundTaxes, TaxPlan, tax_plan


@dataclass(frozen=True)
class Sampling:
    """How paths are drawn. Hashable, for cache keys."""

    n_paths: int = 2000
    mean_block: float = 12.0  # average block length in months; 1 = independent months
    seed: int = 12345
    from_year: int | None = None  # sample only months from this year on (None = all of them)

    def __post_init__(self):
        if self.n_paths < 1:
            raise ValueError("n_paths must be at least 1")
        if not self.mean_block >= 1:
            raise ValueError("mean_block must be at least 1 month")


def sampling(settings: dict, **overrides) -> Sampling:
    """The sampling settings from `montecarlo` in settings.yaml, with optional overrides (UI inputs)."""
    cfg = settings["montecarlo"]
    args = dict(n_paths=int(cfg["n_paths"]), mean_block=float(cfg["mean_block_months"]), seed=int(cfg["seed"]))
    return Sampling(**{**args, **overrides})


# ---------------------------------------------------------------------------
# Sampler
# ---------------------------------------------------------------------------
def bootstrap_months(pool, n_paths: int, n_months: int, mean_block: float = 12.0, seed: int = 12345) -> np.ndarray:
    """(n_paths, n_months) months drawn from `pool` by a stationary block bootstrap.

    pool: the months to draw from, in order (positions in `MarketData.monthly`, say).
    Each month after the first starts a new block with probability 1 / mean_block, at a random month of
    the pool; otherwise it is the pool's next month (wrapping at the end). That makes block lengths
    geometric with mean `mean_block`. Vectorized: every block start is drawn at once.
    """
    pool = np.asarray(pool)
    if pool.ndim != 1 or not len(pool):
        raise ValueError("the pool of months is empty")
    if not mean_block >= 1:
        raise ValueError("mean_block must be at least 1 month")
    rng = np.random.default_rng(seed)
    shape = (n_paths, n_months)
    new = rng.random(shape) < 1.0 / mean_block
    new[:, :1] = True
    # Scaled uniforms, not random integers: one more month of data then barely changes the paths.
    start = np.minimum((rng.random(shape) * len(pool)).astype(np.int64), len(pool) - 1)
    col = np.arange(n_months)
    first = np.maximum.accumulate(np.where(new, col, 0), axis=1)  # column where each month's block began
    return pool[(np.take_along_axis(start, first, axis=1) + col - first) % len(pool)]


def history_pool(market: MarketData, funds: list[str], from_year: int | None = None) -> np.ndarray:
    """Positions in `market.monthly` of the months where every fund in `funds` has data (from `from_year` on)."""
    ok = market.monthly[list(funds)].notna().all(axis=1).to_numpy()
    if from_year is not None:
        months = market.monthly.index if market.step_month is None else market.step_month
        ok = ok & (months.year >= from_year)
    return np.flatnonzero(ok)


def pool_table(market: MarketData, portfolios: dict[str, dict[str, float]],
               from_year: int | None = None) -> pd.DataFrame:
    """Per portfolio: the first and last month of its pool and how many months it has (0 if none)."""
    months = market.monthly.index if market.step_month is None else market.step_month
    rows = {}
    for name, weights in portfolios.items():
        pool = history_pool(market, list(weights), from_year)
        rows[name] = {"first": months[pool[0]] if len(pool) else pd.NaT,
                      "last": months[pool[-1]] if len(pool) else pd.NaT, "months": len(pool)}
    return pd.DataFrame.from_dict(rows, orient="index", columns=["first", "last", "months"])


@dataclass
class Paths:
    """Everything the engine needs to run one portfolio through a set of sampled months."""

    returns: np.ndarray  # (n_paths, n_months, k)
    inflation: np.ndarray | None  # (n_paths, n_months) CPI changes, if the plan needs them
    tax: FundTaxes | None


def gather(market: MarketData, funds: list[str], months: np.ndarray, schedule: ContributionSchedule,
           tax: TaxPlan | None = None, shift: Shift | None = None) -> Paths:
    """The returns, inflation and taxes of the sampled `months` ((n_paths, n_months) positions).

    shift: moves every month's returns and inflation to a return assumption (`bt.forecast.monthly_shift`).
    """
    infl = None
    if needs_inflation(market, schedule, tax):
        infl = market.inflation.reindex(market.monthly.index).to_numpy()[months]
        if shift is not None:
            infl = shift.inflation_rates(infl)
    ftax = None
    if tax is not None:
        table = market.yield_table(funds) if tax.interest_history else None
        ftax = tax.for_funds(funds, None if table is None else table[months])
    R = market.monthly[funds].to_numpy()[months]
    return Paths(R if shift is None else shift.returns(R), infl, ftax)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------
def run_montecarlo(
    market: MarketData,
    portfolios: dict[str, dict[str, float]],
    rules: list[Rule],
    years: int,
    schedule: ContributionSchedule,
    sample: Sampling = Sampling(),
    *,
    daily_drawdown: bool = True,
    timings: RollingTimings | None = None,
    real: bool = False,
    costs: dict[str, float] | None = None,
    tax: TaxPlan | None = None,
    assume: Assumptions | None = None,
) -> pd.DataFrame:
    """One row per (variant, rule, path), with the same outcome columns as `run_rolling`.

    years is the whole run: with withdrawals, the accumulation years plus `schedule.withdraw_years`.
    Portfolios with no months in their pool are left out. With real=True, an `inflation` column holds
    each path's cumulative CPI change. assume: shift history to these returns (None: as in history).
    """
    market = market.for_mode(real)
    n = int(years * 12)
    timings = timings if timings is not None else RollingTimings()
    all_funds = sorted({f for w in portfolios.values() for f in w})
    drag, spreads = None, schedule.spreads(n)
    if tax is not None and not spreads:  # the engine applies the drag itself when it walks through the days
        drag = tax.for_funds(all_funds, market.yield_table(all_funds) if tax.interest_history else None).drag
    G_all = intramonth_growth(market, all_funds, drag) if daily_drawdown or spreads else None
    frames = []
    for variant, weights in portfolios.items():
        t0 = time.perf_counter()
        funds, targets = normalize_targets(weights)
        pool = history_pool(market, funds, sample.from_year)
        if not len(pool):
            continue
        months = bootstrap_months(pool, sample.n_paths, n, sample.mean_block, sample.seed)
        shift = None if assume is None else monthly_shift(market, funds, pool, assume)
        paths = gather(market, funds, months, schedule, tax, shift)
        G = None if G_all is None else G_all[:, :, [all_funds.index(f) for f in funds]]
        if G is not None and shift is not None:
            G = shift.growth(market, G)
        dep = run_deposits(market, funds, schedule, n, months, G)
        lev, rate = market.leverage[funds].to_numpy(), cost_vector(costs, funds)
        timings.windows += time.perf_counter() - t0
        first_df = None
        for rule in rules:
            if len(funds) == 1 and first_df is not None:  # every rule gives the same result
                df = first_df.copy()
                df["rule"] = repr(rule)
                timings.runs += len(df)
            else:
                df, _ = run_batch(paths.returns, targets, schedule, rule, lev, G if daily_drawdown else None, months,
                                  timings, funds=funds, costs=rate, inflation=paths.inflation, real=market.is_real,
                                  tax=paths.tax, deposits=dep)
                df.insert(0, "variant", variant)
                df.insert(1, "rule", repr(rule))
                df.insert(2, "path", np.arange(len(df)))
                if market.is_real:
                    pi = market.inflation.reindex(market.monthly.index).to_numpy()[months]
                    pi = pi if shift is None else shift.inflation_rates(pi)
                    df["inflation"] = np.prod(1.0 + pi, axis=1) - 1.0
                first_df = df
            frames.append(df)
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def montecarlo_paths(
    market: MarketData,
    weights: dict[str, float],
    rule: Rule,
    years: int,
    schedule: ContributionSchedule,
    sample: Sampling = Sampling(),
    *,
    real: bool = False,
    costs: dict[str, float] | None = None,
    tax: TaxPlan | None = None,
    assume: Assumptions | None = None,
) -> RunResult:
    """Every path's run for one portfolio and rule: the same paths `run_montecarlo` uses."""
    market = market.for_mode(real)
    funds, targets = normalize_targets(weights)
    pool = history_pool(market, funds, sample.from_year)
    months = bootstrap_months(pool, sample.n_paths, int(years * 12), sample.mean_block, sample.seed)
    shift = None if assume is None else monthly_shift(market, funds, pool, assume)
    paths = gather(market, funds, months, schedule, tax, shift)
    growth = None
    if shift is not None and schedule.spreads(int(years * 12)):
        growth = shift.growth(market, intramonth_growth(market, funds))
    res = simulate(paths.returns, targets, schedule, rule, market.leverage[funds].to_numpy(), funds=funds,
                   check=False, costs=cost_vector(costs, funds), inflation=paths.inflation, real=market.is_real,
                   tax=paths.tax, deposits=run_deposits(market, funds, schedule, int(years * 12), months, growth),
                   daily_drawdown=False)
    res.real, res.step_day = market.is_real, market.step_day
    return res


# ---------------------------------------------------------------------------
# Summaries
# ---------------------------------------------------------------------------
def fan_percentiles(result: RunResult, q: tuple[int, ...] = PERCENTILES) -> pd.DataFrame:
    """Value percentiles across paths after each month (index 0..n), plus the cumulative `contributed`.

    Each column is taken month by month, so no single path follows it. Values are before any tax due on
    cashing out.
    """
    out = pd.DataFrame(np.percentile(result.value, q, axis=0).T, columns=[f"p{p}" for p in q])
    out["contributed"] = result.contributed
    out.index.name = "month"
    return out


def outcome_table(results: pd.DataFrame, target: float) -> pd.DataFrame:
    """Rows: variant x rule. Shares of paths, from `run_montecarlo` rows.

    Columns: paths; reach_target (ends with at least `target`); end_below (ends with less than was put in;
    left out with withdrawals, which take money out on purpose); success (never ran out; withdrawals only).
    In a taxable account the final value is after tax.
    """
    df = results.assign(_final=results["final_after_tax" if "final_after_tax" in results else "final_value"])
    df = df.assign(reach_target=df["_final"] >= target, end_below=df["_final"] < df["contributed"])
    g = df.groupby(["variant", "rule"], sort=False)
    out = pd.DataFrame({"paths": g.size(), "reach_target": g["reach_target"].mean()})
    if "success" in results:
        out["success"] = g["success"].mean()
    else:
        out["end_below"] = g["end_below"].mean()
    return out


def sampling_margin(n_paths: int) -> float:
    """95% margin, from sampling alone, on a share of n_paths paths (worst case, a share near 50%)."""
    return 1.96 * 0.5 / np.sqrt(n_paths)


# ---------------------------------------------------------------------------
# CLI: benchmark, and Monte Carlo next to rolling windows
# ---------------------------------------------------------------------------
def _main() -> None:
    ap = argparse.ArgumentParser(description="Monte Carlo (resampled history) next to rolling windows, with timings.")
    ap.add_argument("--years", type=int, nargs="+", help="run lengths (default: defaults.window_years)")
    ap.add_argument("--paths", type=int, help="number of paths (default from settings.yaml `montecarlo`)")
    ap.add_argument("--block", type=float, help="average block length in months")
    ap.add_argument("--seed", type=int)
    ap.add_argument("--from-year", type=int, help="sample only months from this year on")
    ap.add_argument("--real", action="store_true", help="inflation-adjusted (start-date dollars)")
    ap.add_argument("--no-costs", action="store_true")
    ap.add_argument("--taxable", action="store_true")
    ap.add_argument("--withdraw", action="store_true", help="the withdrawal plan in settings.yaml defaults.withdraw")
    ap.add_argument("--day", default="month_end", help="contribution day: month_end (default) or 1-28")
    ap.add_argument("--frequency", choices=FREQUENCIES, help="how often contributions arrive (default from settings)")
    args = ap.parse_args()

    from bt.config import load_portfolios, load_settings
    from bt.engine import load_market

    settings = load_settings()
    d, w = settings["defaults"], settings["defaults"]["withdraw"]
    market = load_market(settings).for_day(args.day)
    picks = dict(n_paths=args.paths, mean_block=args.block, seed=args.seed, from_year=args.from_year)
    sample = sampling(settings, **{k: v for k, v in picks.items() if v is not None})
    plan, years_list = (d["initial"], d["monthly"], d["yearly_step"]), args.years or d["window_years"]
    freq = args.frequency or d["contribution_frequency"]
    sched = ContributionSchedule(*plan, frequency=freq)
    if args.withdraw:
        sched = ContributionSchedule(*plan, w["years"], w["strategy"], w["rate"], freq)
        years_list = [int(w["accumulate_years"]) + int(w["years"])]
    kw = dict(real=args.real, costs=None if args.no_costs else cost_rates(settings),
              tax=tax_plan(settings, account="taxable" if args.taxable else "tax_deferred"))
    ports, rules = load_portfolios(), default_rules(settings)
    pd.set_option("display.width", 250)
    pd.set_option("display.max_columns", 50)
    print(f"{sample.n_paths:,} paths, {sample.mean_block:g}-month blocks on average, seed {sample.seed}; "
          f"{freq} contributions")
    print(pool_table(market, ports, sample.from_year).to_string())
    for years in years_list:
        tm = RollingTimings()
        t0 = time.perf_counter()
        mc = run_montecarlo(market, ports, rules, years, sched, sample, timings=tm, **kw)
        wall = time.perf_counter() - t0
        print(f"\n{years} years: {tm.runs:,} runs in {tm.batches} batches, {wall:.2f}s wall (sampling {tm.windows:.2f}s, "
              f"simulate {tm.simulate:.2f}s, metrics {tm.metrics:.2f}s, daily drawdown {tm.drawdown:.2f}s)")
        rolling = run_rolling(market, ports, rules, years, sched, **kw)
        shown = (["success"] if sched.withdraws else []) + (
            ["multiple_after_tax", "irr_after_tax"] if args.taxable else ["multiple", "irr"]) + ["max_drawdown"]
        for name, res in (("Monte Carlo", mc), ("Rolling windows", rolling)):
            if len(res):
                print(f"{name}:\n{percentile_table(res, shown, (5, 50, 95)).round(3).to_string()}")


if __name__ == "__main__":
    _main()
