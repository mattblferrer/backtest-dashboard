"""Performance metrics. All functions accept batched arrays (runs along axis 0, time along the last axis)."""
from __future__ import annotations

import numpy as np
import pandas as pd

from bt.engine import ContributionSchedule, RunResult


def cagr(nav: np.ndarray, n_months: int | None = None) -> np.ndarray:
    """Annualized time-weighted return from a unit-value path (first point = start)."""
    nav = np.asarray(nav, dtype=float)
    n = nav.shape[-1] - 1 if n_months is None else n_months
    return (nav[..., -1] / nav[..., 0]) ** (12.0 / n) - 1.0


def max_drawdown(x: np.ndarray) -> np.ndarray:
    """Largest peak-to-trough fall along the last axis, as a negative fraction (e.g. -0.35)."""
    x = np.asarray(x, dtype=float)
    peak = np.maximum.accumulate(x, axis=-1)
    return (x / peak - 1.0).min(axis=-1)


def drawdown_series(x: pd.Series) -> pd.Series:
    return x / x.cummax() - 1.0


def irr(
    cashflows: np.ndarray,
    periods_per_year: int = 12,
    tol: float = 1e-12,
    max_iter: int = 100,
    guess: np.ndarray | float | None = None,
    times: np.ndarray | None = None,
) -> np.ndarray:
    """Annualized money-weighted return for each row of periodic cash flows.

    Vectorized Newton iteration on the per-period rate (optionally seeded with a
    per-row `guess`, e.g. the time-weighted rate); rows that don't converge fall
    back to a bracketed root search.
    times: when each flow happens, in periods, same shape as `cashflows` (default: 0, 1, 2, ...).
    """
    cf = np.atleast_2d(np.asarray(cashflows, dtype=float))
    t = np.arange(cf.shape[1], dtype=float) if times is None else np.atleast_2d(np.asarray(times, dtype=float))
    r = np.full(cf.shape[0], 0.005) if guess is None else np.broadcast_to(np.asarray(guess, float), cf.shape[0]).copy()
    r = np.where(np.isfinite(r), np.clip(r, -0.5, 1.0), 0.005)
    converged = np.zeros(cf.shape[0], dtype=bool)
    active = np.arange(cf.shape[0])  # rows still iterating: a few slow ones mustn't cost a pass over all of them
    for _ in range(max_iter):
        c, x = cf[active], r[active]
        when = t if times is None else t[active]
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            disc = np.exp(-when * np.log1p(x)[:, None])
            npv = (c * disc).sum(axis=1)
            dnpv = (-when * c * disc).sum(axis=1) / (1.0 + x)
            step = npv / dnpv
        # overflowed near -99%/month: left to the root search
        bad = ~(np.isfinite(npv) & np.isfinite(dnpv))
        step = np.nan_to_num(step, nan=0.0, posinf=0.0, neginf=0.0)
        r[active] = np.clip(x - step, -0.99, 10.0)
        done = (np.abs(step) < tol) & ~bad
        converged[active[done]] = True
        active = active[~(done | bad)]
        if not len(active):
            break

    def npv_at(rate, row, when):
        with np.errstate(over="ignore", invalid="ignore"):
            return float((row * (1.0 + rate) ** -when).sum())

    stragglers = np.flatnonzero(~converged | ~np.isfinite(r))
    if len(stragglers):
        from scipy.optimize import brentq  # lazy: rarely needed, and scipy import costs ~2 s
    for i in stragglers:
        # Bracket from -50%/month first: at -99%/month, (1 + r)**-t overflows over long
        # horizons, so near-total losses (e.g. 3x funds through 2000-02) would come back NaN.
        r[i] = np.nan
        for lo, hi in ((-0.5, 10.0), (-0.99, -0.5)):
            try:
                r[i] = brentq(npv_at, lo, hi, args=(cf[i], t if times is None else t[i]), xtol=1e-14)
                break
            except ValueError:
                continue
    return (1.0 + r) ** periods_per_year - 1.0


def _run_irr(result: RunResult, schedule: ContributionSchedule, final: np.ndarray) -> np.ndarray:
    """IRR of each run if it ends with `final`."""
    n = result.n_months
    return irr(schedule.cashflows(final, n, result.withdrawn),
               guess=(result.nav[:, -1] / result.nav[:, 0]) ** (1.0 / n) - 1.0, times=result.flow_times)


def head_start(result: RunResult, schedule: ContributionSchedule) -> np.ndarray:
    """(n_runs,) part of each final value that comes from contributions arriving before their monthly step.

    Each month's money is on average a little earlier than on a monthly schedule; this is what that extra
    time is worth at the run's own IRR. 0 on a monthly schedule and for runs that ran out.
    """
    n = result.n_months
    if result.flow_times is None:
        return np.zeros(len(result.value))
    growth = (1.0 + _run_irr(result, schedule, result.value[:, -1])[:, None]) ** (1.0 / 12.0)
    left = n - np.arange(1, n, dtype=float)
    early = growth ** (n - result.flow_times[:, 1:n]) - growth ** left
    return np.where(result.depleted, 0.0, early @ schedule.amounts(n)[1:])


def summarize(result: RunResult, schedule: ContributionSchedule, untaxed: RunResult | None = None) -> pd.DataFrame:
    """One row per run: final value, contributed, multiple, IRR, TWR CAGR, max drawdown, peak net and gross
    leverage, trading costs paid (in dollars and as a share of final value) and turnover.

    With a withdrawal phase it adds: success (1 if the run never ran out, else 0), years_lasted (years of
    withdrawals paid in full), retire_value (value when withdrawals began), lowest_value (lowest month-end
    value from then on) and total_withdrawn. IRR counts withdrawals as money coming back to you.

    In a taxable account it adds: taxes_paid (during the run) and its parts dividend_tax and gains_tax,
    final_tax (due if everything is sold at the end), and final_after_tax, multiple_after_tax and
    irr_after_tax, which settle that bill. The plain final_value, multiple and irr don't. With
    `untaxed` (the same runs without tax) it also adds tax_drag = untaxed IRR - after-tax IRR.
    """
    n = result.n_months
    final = result.value[:, -1]
    contributed = result.contributed[-1]
    lev, gross = result.effective_leverage, result.gross
    if result.depleted.any():  # NaN after a run ran out
        lev, gross = np.where(np.isnan(lev), -np.inf, lev), np.where(np.isnan(gross), -np.inf, gross)
    df = pd.DataFrame(
        {
            "final_value": final,
            "contributed": contributed,
            "multiple": final / contributed,
            "irr": _run_irr(result, schedule, final),
            "twr_cagr": cagr(result.nav),
            "max_drawdown": max_drawdown(result.nav),
            "peak_leverage": lev.max(axis=1),
            "peak_gross_leverage": gross.max(axis=1),
            "costs_paid": result.total_costs,
            "cost_share": np.divide(result.total_costs, final, out=np.full_like(final, np.nan), where=final > 0),
            "turnover": result.turnover,
        }
    )
    if result.withdraws:
        s, dep = result.withdraw_start, result.depleted_step
        df["success"] = (dep < 0).astype(float)
        df["years_lasted"] = np.where(dep < 0, n - s, dep - s) / 12.0
        df["retire_value"] = result.retire_value
        df["lowest_value"] = result.value[:, s:].min(axis=1)
        df["total_withdrawn"] = result.total_withdrawn
    if result.taxable:
        net = result.after_tax_value
        df["taxes_paid"] = result.taxes.sum(axis=1)
        df["dividend_tax"] = result.dividend_tax.sum(axis=1)
        df["gains_tax"] = result.gains_tax.sum(axis=1)
        df["final_tax"] = result.final_tax
        df["final_after_tax"] = net
        df["multiple_after_tax"] = net / contributed
        df["irr_after_tax"] = _run_irr(result, schedule, net)
        if untaxed is not None:
            df["tax_drag"] = _run_irr(untaxed, schedule, untaxed.value[:, -1]) - df["irr_after_tax"]
    if result.starts is not None:
        df.index = pd.Index(result.starts, name="start")
    return df
