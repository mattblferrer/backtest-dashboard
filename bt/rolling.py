"""Rolling-window runner: every valid monthly start date x portfolio variant x rule.

For each window the engine runs once per rule over a batch of all start dates.
Max drawdown is measured **daily** (exactly): within each month the holdings are fixed,
so the daily NAV is the start-of-month holdings times each fund's within-month growth.
The month-end-only drawdown is kept too (`max_drawdown_monthly`).

With `costs` (fund -> cost per dollar traded) every trade pays its bid/ask spread and
commission; results then include the costs paid and turnover.

With `tax` (a `bt.tax.TaxPlan`) every window runs in a taxable account, and the results add the
taxes paid, the after-tax final value, multiple and IRR, and `tax_drag`: the IRR given up to taxes,
measured against the same window without tax (one extra simulation per batch).

With real=True every window runs on CPI-deflated returns (start-date dollars) and the
results gain an `inflation` column: the CPI rise over each window.

With a withdrawal phase in the schedule, each window is the accumulation years plus the
withdrawal years, and the results add `success`, `years_lasted`, `retire_value`,
`lowest_value`, `total_withdrawn` and `depleted_at`. `success_by_rate` sweeps the withdrawal
rate across every window; `value_paths` returns every window's value path for charts.

The contribution day comes with the market: pass `market.for_day(N)` to run every window with
each month's step on the first trading day on or after day N. Windows then start on step dates,
and "months" below are the spans between steps.

The contribution schedule (monthly, twice a month, weekly or daily) comes with the plan. Off monthly,
holdings change inside a month, so the engine measures the daily drawdown itself.
"""
from __future__ import annotations

import argparse
import time
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

from bt.config import load_portfolios, load_settings
from bt.deposits import FREQUENCIES
from bt.engine import (
    ContributionSchedule,
    MarketData,
    RunResult,
    cost_rates,
    cost_vector,
    fund_taxes,
    intramonth_growth,
    load_market,
    normalize_targets,
    run_deposits,
    simulate,
    step_inflation,
)
from bt.metrics import summarize
from bt.rules import Rule, make_rule
from bt.tax import FundTaxes, TaxPlan, tax_plan

PERCENTILES = (5, 25, 50, 75, 95)
METRICS = ["final_value", "multiple", "irr", "max_drawdown", "peak_leverage"]
TAX_METRICS = ["final_after_tax", "multiple_after_tax", "irr_after_tax", "taxes_paid", "final_tax", "tax_drag"]
SHARE_METRICS = {"success"}  # 0/1 per window: tables show the share of windows, not percentiles


# ---------------------------------------------------------------------------
# Windows
# ---------------------------------------------------------------------------
def window_tensor(
    market: MarketData, funds: list[str], n_months: int, starts: pd.DatetimeIndex | None = None
) -> tuple[pd.DatetimeIndex, np.ndarray, np.ndarray]:
    """Return (starts, start positions, returns tensor of shape (n_starts, n_months, k)).

    Uses a strided view so the windows aren't built one at a time.
    """
    if starts is None:
        starts = market.valid_starts(funds, n_months)
    pos = market.monthly.index.get_indexer(starts)
    if (pos < 0).any():
        raise ValueError("some start dates are not month-end labels in the data")
    arr = market.monthly[funds].to_numpy()
    if len(starts) == 0:
        return starts, pos, np.empty((0, n_months, len(funds)))
    view = sliding_window_view(arr[1:], n_months, axis=0)  # view[i] = months i+1 .. i+n_months
    R = view[pos].transpose(0, 2, 1)
    if np.isnan(R).any():
        raise ValueError("windows contain missing months")
    return starts, pos, np.ascontiguousarray(R)


def intramonth_max_drawdown(
    result: RunResult, G: np.ndarray, pos: np.ndarray, max_elems: int = 40_000
) -> np.ndarray:
    """Exact daily max drawdown of the unit NAV for each run (negative fraction).

    G: within-month growth of each fund (`intramonth_growth`). pos: which of G's months each run goes
    through: (n_runs,) start positions, for runs of consecutive months, or (n_runs, n_months) positions.
    Vectorized over all months at once, processed in chunks of runs so the gathered
    (runs, months, days, k) growth tensor stays under ~`max_elems` floats. Small chunks
    that stay in CPU cache are fastest (benchmarked: 30k-60k elements; 4M was ~3x slower).
    """
    n_runs, n = result.value.shape[0], result.n_months
    _, n_days, k = G.shape
    chunk = max(1, max_elems // max(1, n * n_days * k))
    months = pos[:, None] + np.arange(1, n + 1) if pos.ndim == 1 else pos
    out = np.empty(n_runs)
    for a in range(0, n_runs, chunk):
        b = min(a + chunk, n_runs)
        g = G[months[a:b]]  # (r, n, days, k): month t of each run
        h = result.holdings[a:b, :-1]  # holdings after the previous step's trades
        units = result.units[a:b, :-1, None]
        if result.depleted[a:b].any():  # no units left once a run is out: NAV frozen
            with np.errstate(divide="ignore", invalid="ignore"):
                nav = np.where(units > 0, np.einsum("rtk,rtdk->rtd", h, g) / units, result.nav[a:b, 1:, None])
        else:
            nav = np.einsum("rtk,rtdk->rtd", h, g) / units
        nav = nav.reshape(b - a, n * n_days)
        peak = np.maximum(np.maximum.accumulate(nav, axis=1), 1.0)  # NAV starts at 1
        out[a:b] = np.minimum((nav / peak).min(axis=1) - 1.0, 0.0)
    return out


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------
@dataclass
class RollingTimings:
    windows: float = 0.0
    simulate: float = 0.0
    metrics: float = 0.0
    drawdown: float = 0.0
    runs: int = 0
    batches: int = 0


def growth_lookup(market: MarketData, portfolios: dict[str, dict[str, float]], schedule: ContributionSchedule,
                  n_months: int, tax: TaxPlan | None, daily_drawdown: bool) -> Callable[[list[str]], np.ndarray | None]:
    """funds -> their growth within each month (`intramonth_growth`), computed once for every portfolio's funds.

    Gives None when nothing needs it: no daily drawdown, and no contributions inside the month.
    """
    spreads = schedule.spreads(n_months)
    if not daily_drawdown and not spreads:
        return lambda funds: None
    all_funds = sorted({f for w in portfolios.values() for f in w})
    drag = None
    if tax is not None and not spreads:  # the engine applies the drag itself when it walks through the days
        drag = tax.for_funds(all_funds, market.yield_table(all_funds) if tax.interest_history else None).drag
    growth = intramonth_growth(market, all_funds, drag)
    return lambda funds: growth[:, :, [all_funds.index(f) for f in funds]]


def run_rolling(
    market: MarketData,
    portfolios: dict[str, dict[str, float]],
    rules: list[Rule],
    window_years: int,
    schedule: ContributionSchedule,
    *,
    daily_drawdown: bool = True,
    timings: RollingTimings | None = None,
    real: bool = False,
    costs: dict[str, float] | None = None,
    tax: TaxPlan | None = None,
) -> pd.DataFrame:
    """One row per (variant, rule, start date) with outcome metrics for that window.

    window_years is the whole window: with withdrawals, the accumulation years plus
    `schedule.withdraw_years`. Start and end dates are the market's step labels.
    """
    market = market.for_mode(real)
    n = int(window_years * 12)
    timings = timings if timings is not None else RollingTimings()
    growth = growth_lookup(market, portfolios, schedule, n, tax, daily_drawdown)
    frames = []
    for variant, weights in portfolios.items():
        t0 = time.perf_counter()
        funds, targets = normalize_targets(weights)
        starts, pos, R = window_tensor(market, funds, n)
        timings.windows += time.perf_counter() - t0
        if len(starts) == 0:
            continue
        lev = market.leverage[funds].to_numpy()
        rate = cost_vector(costs, funds)
        infl = step_inflation(market, schedule, starts, n, tax)
        ftax = fund_taxes(tax, market, funds, starts, n)
        G = growth(funds)
        deposits = run_deposits(market, funds, schedule, n, pos, G)
        first_df = None
        for rule in rules:
            if len(funds) == 1 and first_df is not None:  # every rule gives the same result
                df = first_df.copy()
                df["rule"] = repr(rule)
                timings.runs += len(df)
            else:
                df, res = run_batch(R, targets, schedule, rule, lev, G if daily_drawdown else None, pos, timings,
                                    funds=funds, costs=rate, inflation=infl, real=market.is_real, tax=ftax,
                                    deposits=deposits)
                df.insert(0, "variant", variant)
                df.insert(1, "rule", repr(rule))
                df.insert(2, "start", starts)
                df.insert(3, "end", market.monthly.index[pos + n])
                if res.withdraws:
                    dep = res.depleted_step
                    df["depleted_at"] = pd.DatetimeIndex(
                        np.where(dep >= 0, market.monthly.index[pos + np.maximum(dep, 0)], pd.NaT))
                if market.is_real:
                    df["inflation"] = market.cumulative_inflation(starts, n)
                first_df = df
            frames.append(df)
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def run_batch(R: np.ndarray, targets: np.ndarray, schedule: ContributionSchedule, rule: Rule, lev: np.ndarray,
              G: np.ndarray | None, pos: np.ndarray, timings: RollingTimings, *, tax: FundTaxes | None = None,
              **sim) -> tuple[pd.DataFrame, RunResult]:
    """Simulate one batch of runs (R: n_runs x n_months x k) and measure each: (one row per run, RunResult).

    G, pos: for the daily drawdown (see `intramonth_max_drawdown`); G = None keeps the monthly one. With
    `deposits` in `sim` the engine has already measured it.
    sim: more `simulate` arguments. With `tax` the batch is run again without it, for the tax drag.
    """
    t0 = time.perf_counter()
    res = simulate(R, targets, schedule, rule, lev, check=False, tax=tax, **sim)
    untaxed = None if tax is None else simulate(R, targets, schedule, rule, lev, check=False, **sim)
    t1 = time.perf_counter()
    df = summarize(res, schedule, untaxed)
    df["max_drawdown_monthly"] = df["max_drawdown"]
    t2 = time.perf_counter()
    if G is not None:
        df["max_drawdown"] = (intramonth_max_drawdown(res, G, pos) if res.daily_drawdown is None
                              else res.daily_drawdown)
    timings.simulate += t1 - t0
    timings.metrics += t2 - t1
    timings.drawdown += time.perf_counter() - t2
    timings.runs += len(df)
    timings.batches += 1
    return df, res


# ---------------------------------------------------------------------------
# Summaries
# ---------------------------------------------------------------------------
def percentile_table(
    results: pd.DataFrame, metrics: list[str] = METRICS, q: tuple[int, ...] = PERCENTILES
) -> pd.DataFrame:
    """Rows: variant x rule. Columns: (metric, pXX) plus the window count (or path count, for Monte Carlo).

    Note: for drawdown, p5 is the *worst* 5% (most negative). `success` (0 or 1 per window)
    gets one column, ("success", "share"): the share of windows that never ran out.
    """
    g = results.groupby(["variant", "rule"], sort=False)
    spread = [m for m in metrics if m not in SHARE_METRICS]
    qs = g[spread].quantile([p / 100 for p in q]).unstack() if spread else None
    cols = {("windows", "n"): g.size()}
    for m in metrics:
        if m in SHARE_METRICS:
            cols[(m, "share")] = g[m].mean()
        else:
            cols.update({(m, f"p{p}"): qs[(m, p / 100)] for p in q})
    return pd.DataFrame(cols)


def withdrawal_table(results: pd.DataFrame) -> pd.DataFrame:
    """Rows: variant x rule. How often and how soon the plan ran out across windows.

    Columns: windows, success (share that never ran out), failures, shortest (fewest years
    of withdrawals paid in full), median final value, and the start month of the worst window.
    """
    g = results.groupby(["variant", "rule"], sort=False)
    # worst window: fewest years lasted, then the lowest final value
    worst = (results.sort_values(["years_lasted", "final_value"], kind="stable")
             .drop_duplicates(["variant", "rule"]).set_index(["variant", "rule"]))
    out = pd.DataFrame({
        "windows": g.size(),
        "success": g["success"].mean(),
        "failures": g["success"].agg(lambda x: int((x == 0).sum())),
        "shortest": g["years_lasted"].min(),
        "final_p50": g["final_value"].median(),
        "final_p5": g["final_value"].quantile(0.05),
    })
    out["worst_start"] = worst["start"].reindex(out.index)
    return out


def success_by_rate(
    market: MarketData,
    portfolios: dict[str, dict[str, float]],
    rules: list[Rule],
    window_years: int,
    schedule: ContributionSchedule,
    rates,
    *,
    real: bool = False,
    costs: dict[str, float] | None = None,
    tax: TaxPlan | None = None,
    max_elems: int = 6_000_000,
) -> pd.DataFrame:
    """Share of windows that never ran out, for each withdrawal rate (one row per variant x rule x rate).

    Every (window, rate) pair is one run of a single batched simulation (chunked to stay under
    ~`max_elems` floats of returns), so a sweep costs a few simulations, not one per rate.
    """
    if not schedule.withdraws:
        raise ValueError("success_by_rate needs a schedule with withdrawal years")
    market = market.for_mode(real)
    n = int(window_years * 12)
    rates = np.asarray(rates, dtype=float)
    rows = []
    for variant, weights in portfolios.items():
        funds, targets = normalize_targets(weights)
        starts, pos, R = window_tensor(market, funds, n)
        if len(starts) == 0:
            continue
        lev = market.leverage[funds].to_numpy()
        rate = cost_vector(costs, funds)
        infl = step_inflation(market, schedule, starts, n, tax)
        ftax = fund_taxes(tax, market, funds, starts, n)
        dep = run_deposits(market, funds, schedule, n, pos)
        n_s = len(starts)
        per_chunk = max(1, max_elems // max(1, n_s * n * len(funds)))  # rates per simulation
        first = None
        for rule in rules:
            if len(funds) == 1 and first is not None:  # every rule gives the same result
                rows += [{**r, "rule": repr(rule)} for r in first]
                continue
            out = []
            for a in range(0, len(rates), per_chunk):
                chunk = rates[a:a + per_chunk]
                m = len(chunk)
                res = simulate(np.tile(R, (m, 1, 1)), targets, schedule, rule, lev, check=False, costs=rate,
                               inflation=None if infl is None else np.tile(infl, (m, 1)), real=market.is_real,
                               withdraw_rate=np.repeat(chunk, n_s),
                               tax=None if ftax is None else ftax.tile(m),
                               deposits=None if dep is None else dep.tile(m), daily_drawdown=False)
                ok = ~res.depleted.reshape(m, n_s)
                out += [{"variant": variant, "rule": repr(rule), "rate": float(x), "windows": n_s,
                         "success": float(o.mean())} for x, o in zip(chunk, ok)]
            rows += out
            first = out
    return pd.DataFrame(rows, columns=["variant", "rule", "rate", "windows", "success"])


def value_paths(
    market: MarketData,
    weights: dict[str, float],
    rule: Rule,
    window_years: int,
    schedule: ContributionSchedule,
    *,
    real: bool = False,
    costs: dict[str, float] | None = None,
    tax: TaxPlan | None = None,
) -> tuple[pd.DatetimeIndex, RunResult]:
    """Every window's run for one portfolio and rule: (start dates, batched RunResult)."""
    market = market.for_mode(real)
    n = int(window_years * 12)
    funds, targets = normalize_targets(weights)
    starts, pos, R = window_tensor(market, funds, n)
    res = simulate(R, targets, schedule, rule, market.leverage[funds].to_numpy(), funds=funds, check=False,
                   costs=cost_vector(costs, funds), inflation=step_inflation(market, schedule, starts, n, tax),
                   real=market.is_real, tax=fund_taxes(tax, market, funds, starts, n),
                   deposits=run_deposits(market, funds, schedule, n, pos), daily_drawdown=False)
    res.starts, res.real = starts, market.is_real
    return starts, res


def crash_overlap(
    market: MarketData,
    portfolios: dict[str, dict[str, float]],
    window_years: int,
    crashes: dict[str, dict],
) -> pd.DataFrame:
    """Per variant: window count, date range, ~independent windows, and how many windows touch each crash.

    A portfolio with too little history for one window gets zeros and no dates.
    """
    n = int(window_years * 12)
    rows = {}
    for variant, weights in portfolios.items():
        starts = market.valid_starts(list(weights), n)
        ends = market.monthly.index[market.monthly.index.get_indexer(starts) + n]
        any_window = len(starts) > 0
        rows[variant] = {
            "windows": len(starts),
            "first_start": starts[0].date() if any_window else None,
            "last_start": starts[-1].date() if any_window else None,
            "independent_windows": (len(starts) - 1 + n) // n if any_window else 0,
            **{label: int(((starts < pd.Timestamp(c["end"])) & (ends > pd.Timestamp(c["start"]))).sum())
               for label, c in crashes.items()},
        }
    return pd.DataFrame.from_dict(rows, orient="index")


def default_rules(settings: dict) -> list[Rule]:
    d = settings["defaults"]["rules"]
    return [
        make_rule("none"),
        make_rule("calendar", **d["calendar"]),
        make_rule("band", **d["band"]),
        make_rule("buy_only"),
        make_rule("hybrid", **d["hybrid"]),
    ]


# ---------------------------------------------------------------------------
# CLI benchmark
# ---------------------------------------------------------------------------
def _main() -> None:
    ap = argparse.ArgumentParser(description="Rolling-window runner benchmark / summary.")
    ap.add_argument("--bench", action="store_true", help="time all portfolios x default rules x window lengths")
    ap.add_argument("--no-daily-dd", action="store_true", help="skip the exact daily drawdown")
    ap.add_argument("--real", action="store_true", help="inflation-adjusted (start-date dollars)")
    ap.add_argument("--no-costs", action="store_true", help="free trading (no bid/ask spreads or commissions)")
    ap.add_argument("--taxable", action="store_true",
                    help="taxable account, at the rates and yields in settings.yaml `tax` (default: tax-deferred)")
    ap.add_argument("--withdraw", action="store_true",
                    help="withdrawal plan from settings.yaml defaults.withdraw: success rates per portfolio and rule")
    ap.add_argument("--rate", type=float, help="with --withdraw: withdrawal rate, e.g. 0.04")
    ap.add_argument("--strategy", choices=["fixed_rate", "percent_of_value"], help="with --withdraw")
    ap.add_argument("--day", default="month_end",
                    help="contribution day: month_end (default) or 1-28 (first trading day on or after it)")
    ap.add_argument("--frequency", choices=FREQUENCIES, help="how often contributions arrive (default from settings)")
    args = ap.parse_args()
    if not args.withdraw and not args.bench:
        ap.print_help()
        return

    settings = load_settings()
    costs = None if args.no_costs else cost_rates(settings)
    tax = tax_plan(settings, account="taxable" if args.taxable else "tax_deferred")
    pd.set_option("display.width", 250)
    pd.set_option("display.max_columns", 50)
    (_withdraw_report if args.withdraw else _bench)(args, settings, costs, tax)


def _bench(args, settings: dict, costs: dict[str, float] | None, tax: TaxPlan | None) -> None:
    t0 = time.perf_counter()
    market = load_market(settings)
    t_load = time.perf_counter() - t0
    t0 = time.perf_counter()
    market = market.for_day(args.day)
    t_day = time.perf_counter() - t0
    portfolios = load_portfolios()
    rules = default_rules(settings)
    d = settings["defaults"]
    freq = args.frequency or d["contribution_frequency"]
    sched = ContributionSchedule(d["initial"], d["monthly"], d["yearly_step"], frequency=freq)
    print(f"data load (cache): {t_load:.2f}s; {len(portfolios)} variants x {len(rules)} rules; "
          f"{'real (start-date) dollars' if args.real else 'nominal dollars'}; "
          f"{'no trading costs' if costs is None else 'trading costs from settings.yaml'}; "
          f"{'taxable' if tax else 'tax-deferred'} account; "
          f"{freq} contributions, {_day_words(market.step_day)}" + (f" (built in {t_day:.2f}s)" if market.step_day else ""))

    for years in d["window_years"]:
        tm = RollingTimings()
        t0 = time.perf_counter()
        res = run_rolling(market, portfolios, rules, years, sched, daily_drawdown=not args.no_daily_dd, timings=tm,
                          real=args.real, costs=costs, tax=tax)
        wall = time.perf_counter() - t0
        print(
            f"\n{years}-yr windows: {tm.runs:,} runs in {tm.batches} batches, {wall:.2f}s wall "
            f"(windows {tm.windows:.2f}s, simulate {tm.simulate:.2f}s, metrics {tm.metrics:.2f}s, "
            f"daily drawdown {tm.drawdown:.2f}s)"
        )
        print(crash_overlap(market, portfolios, years, settings["crashes"]).to_string())
        shown = ["multiple", "irr", "max_drawdown", "peak_leverage"] + ([] if costs is None else ["cost_share"])
        if tax is not None:
            shown = ["multiple", "multiple_after_tax", "irr_after_tax", "tax_drag"]
        tab = percentile_table(res, shown, (5, 50, 95))
        print(tab.round(3).to_string())


def _withdraw_report(args, settings: dict, costs: dict[str, float] | None, tax: TaxPlan | None) -> None:
    d, w = settings["defaults"], settings["defaults"]["withdraw"]
    market = load_market(settings).for_day(args.day)
    sched = ContributionSchedule(d["initial"], d["monthly"], d["yearly_step"], withdraw_years=w["years"],
                                 withdraw_strategy=args.strategy or w["strategy"],
                                 withdraw_rate=w["rate"] if args.rate is None else args.rate,
                                 frequency=args.frequency or d["contribution_frequency"])
    years = int(w["accumulate_years"]) + int(w["years"])
    t0 = time.perf_counter()
    res = run_rolling(market, load_portfolios(), default_rules(settings), years, sched, real=args.real, costs=costs,
                      tax=tax)
    print(f"{w['accumulate_years']} years contributing, then {sched.withdraw_years} years withdrawing "
          f"{sched.withdraw_rate:.2%} ({sched.withdraw_strategy}); "
          f"{'real' if args.real else 'nominal'} dollars; {'taxable' if tax else 'tax-deferred'} account; "
          f"{_day_words(market.step_day)}; "
          f"{time.perf_counter() - t0:.2f}s")
    tab = withdrawal_table(res)
    print(tab.round({c: 3 for c in tab.select_dtypes("number")}).to_string())


def _day_words(day: int | None) -> str:
    return "steps at month-end" if day is None else f"steps on the first trading day on or after day {day}"


if __name__ == "__main__":
    _main()
