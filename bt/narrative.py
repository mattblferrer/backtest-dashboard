"""Auto-written one-paragraph takeaways for each results page (no Streamlit imports).

Every sentence is built from computed numbers; nothing here is advice.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from bt.charts import ANY_RULE, rule_label


def money(x: float) -> str:
    """$400,000 below a million, $1.24M / $2.10B above."""
    if not np.isfinite(x):
        return "-"
    if abs(x) >= 1e9:
        return f"${x / 1e9:.2f}B"
    if abs(x) >= 1e6:
        return f"${x / 1e6:.2f}M"
    return f"${x:,.0f}"


def month(d) -> str:
    return f"{pd.Timestamp(d):%b %Y}"


def _combo(variant: str, rule: str) -> str:
    return variant if rule == ANY_RULE else f"{variant} with {rule_label(rule)}"


def _prices(change: float) -> str:
    """'rose 85%' / 'fell 3%'."""
    return f"{'rose' if change >= 0 else 'fell'} {abs(change):.0%}"


def real_note_single(start, inflation: float) -> str:
    """Real-mode sentence for one run: which dollars, and how much prices moved over the run."""
    return (f" All amounts are in {month(start)} dollars (inflation-adjusted): consumer prices "
            f"{_prices(inflation)} over the run.")


def real_note_rolling(inflation: pd.Series, window_years: int) -> str:
    """Real-mode sentence for rolling windows: the range of cumulative inflation across windows."""
    lo, med, hi = float(inflation.min()), float(inflation.median()), float(inflation.max())
    return (f" Amounts are in each window's start-month dollars (inflation-adjusted). Over a {window_years}-year "
            f"window, consumer prices rose between {lo:.0%} and {hi:.0%} (median {med:.0%}).")


def single_run(
    variant: str, start, end, sums: dict[str, dict], target_leverage: float | None = None,
    inflation: float | None = None,
) -> str:
    """sums: rule name -> summary dict with final_value, contributed, multiple, irr,
    max_drawdown, peak_leverage and trough (date of the deepest drawdown).

    inflation: cumulative CPI change over the run, given in real mode only.
    """
    text = _single_run(variant, start, end, sums, target_leverage)
    text += costs_note_single(sums)
    if inflation is not None:
        text += real_note_single(start, inflation)
    return text


def _single_run(variant: str, start, end, sums: dict[str, dict], target_leverage: float | None) -> str:
    rows = pd.DataFrame(sums).T
    contrib = float(rows["contributed"].iloc[0])
    head = f"From {month(start)} to {month(end)}, {variant} turned {money(contrib)} of contributions into "
    if len(rows) == 1 or np.allclose(rows["final_value"].astype(float), float(rows["final_value"].iloc[0])):
        r = rows.iloc[0]
        return (head + f"{money(r.final_value)} ({r.multiple:.2f}×, IRR {r.irr:.1%}). "
                f"Its worst drop was {abs(r.max_drawdown):.0%}, bottoming in {month(r.trough)}.")

    fv = rows["final_value"].astype(float)
    best = fv.idxmax()
    text = head + f"{money(fv.min())} to {money(fv.max())}, depending on the rule. {rule_label(best)} finished highest"
    peak = float(rows.loc[best, "peak_leverage"])
    if target_leverage is not None and target_leverage > 1.0 and peak > target_leverage + 0.1:
        text += f" but let leverage climb to {peak:.2f}× (target {target_leverage:.2f}×)"
    text += "."

    dd = rows["max_drawdown"].astype(float)
    troughs = {month(t) for t in rows["trough"]}
    if len(troughs) == 1:
        text += f" Every rule lost at least {abs(dd.max()):.0%} at its worst point, bottoming in {troughs.pop()}."
    else:
        mild, deep = dd.idxmax(), dd.idxmin()
        text += (f" Worst drops ranged from {abs(dd[mild]):.0%} ({rule_label(mild)}) "
                 f"to {abs(dd[deep]):.0%} ({rule_label(deep)}).")
    return text


def costs_note_single(sums: dict[str, dict]) -> str:
    """Trading-cost sentence for one run: which rule traded the most and what costs came to.

    Empty when the run paid no costs (costs off) or the summaries have no cost columns.
    """
    rows = pd.DataFrame(sums).T
    if "costs_paid" not in rows or not (rows["costs_paid"].astype(float) > 0).any():
        return ""
    paid = rows["costs_paid"].astype(float)
    share = rows["cost_share"].astype(float)
    turnover = rows["turnover"].astype(float)
    if len(rows) == 1 or np.allclose(paid, paid.iloc[0]):
        r = rows.index[0]
        return f" Trading costs came to {money(paid[r])} ({share[r]:.2%} of the final value)."
    if turnover.max() <= 0:
        return (f" No rule sold anything, so trading costs came only from buying: {money(paid.min())} to "
                f"{money(paid.max())}.")
    busy, cheap = turnover.idxmax(), paid.idxmin()
    text = (f" {rule_label(busy)} traded the most (turnover {turnover[busy]:.0%} a year) and paid "
            f"{money(paid[busy])} in trading costs, {share[busy]:.2%} of its final value")
    if cheap != busy:
        text += f"; {rule_label(cheap)} paid the least, {money(paid[cheap])}"
    return text + "."


def costs_note_rolling(results: pd.DataFrame) -> str:
    """Trading-cost sentence across windows: the combination that traded the most and the cheapest one."""
    if "costs_paid" not in results or not (results["costs_paid"] > 0).any():
        return ""
    g = results.groupby(["variant", "rule"], sort=False)
    turnover, share = g["turnover"].median(), g["cost_share"].median()
    if len(share) == 1:
        return f" Trading costs took a median {share.iloc[0]:.2%} of the final value."
    if turnover.max() <= 0:
        return (f" Nothing was ever sold, so trading costs came only from buying: a median {share.min():.2%} "
                f"to {share.max():.2%} of the final value.")
    busy, cheap = turnover.idxmax(), share.idxmin()
    text = (f" {_combo(*busy)} traded the most (median turnover {turnover[busy]:.0%} a year), and its trading "
            f"costs took a median {share[busy]:.2%} of the final value")
    if cheap != busy:
        text += f", against {share[cheap]:.2%} for {_combo(*cheap)}"
    return text + "."


def rolling(results: pd.DataFrame, window_years: int) -> str:
    """results: one row per (variant, rule, start) with a `multiple` column, plus `inflation`
    (cumulative CPI change per window) in real mode."""
    g = results.groupby(["variant", "rule"], sort=False)["multiple"]
    med, p5 = g.median(), g.quantile(0.05)
    counts = results.groupby("variant")["start"].nunique() if "start" in results else g.size()
    lo, hi = int(counts.min()), int(counts.max())
    starts = f"{lo:,}" if lo == hi else f"{lo:,}–{hi:,}"
    (bv, br), (sv, sr) = med.idxmax(), p5.idxmax()
    text = (f"Across {starts} start months per portfolio, {_combo(bv, br)} had the best median "
            f"{window_years}-year outcome: {med.max():.2f}× what you put in.")
    if (bv, br) == (sv, sr):
        text += f" It also held up best in the worst 5% of windows, at {p5.max():.2f}×."
    else:
        text += f" In the worst 5% of windows, {_combo(sv, sr)} held up best, at {p5.max():.2f}×."
    worst = p5.idxmin()
    text += f" The weakest bad case was {_combo(*worst)}, at {p5.min():.2f}×."
    text += costs_note_rolling(results)
    if "inflation" in results:  # real mode: one inflation figure per start month
        per_start = results.drop_duplicates("start")["inflation"] if "start" in results else results["inflation"]
        text += real_note_rolling(per_start, window_years)
    return text


def leverage(
    variant: str, target: float, frames: dict[str, pd.DataFrame], fund: str, fund_target: float,
    gross_target: float | None = None,
) -> str:
    """frames: rule name -> single-run frame with effective_leverage (and gross_leverage) and w_<fund> columns.

    gross_target is given when the portfolio holds an inverse fund; the text then also covers gross exposure.
    """
    peaks = pd.Series({r: float(f["effective_leverage"].max()) for r, f in frames.items()})
    hi = peaks.idxmax()
    w_peak = float(frames[hi][f"w_{fund}"].max())
    text = (f"{variant} targets {target:.2f}× effective leverage. In this run {rule_label(hi)} let it reach "
            f"{peaks[hi]:.2f}×, with {fund} peaking at {w_peak:.0%} of the portfolio against a {fund_target:.0%} target.")
    if len(peaks) > 1:
        lo = peaks.idxmin()
        text += f" {rule_label(lo)} kept it at or below {peaks[lo]:.2f}×."
    if gross_target is not None:
        gross = pd.Series({r: float(f["gross_leverage"].max()) for r, f in frames.items()})
        text += (f" Because it holds an inverse fund, its gross exposure (target {gross_target:.2f}×) is higher than "
                 f"its net leverage; gross peaked at {gross.max():.2f}× under {rule_label(gross.idxmax())}.")
    return text


def tracking(rep, fund: str = "TQQQ") -> str:
    text = (f"Since {month(rep.start)}, the simulated {fund} grew {rep.sim_cagr:.1%} a year against "
            f"{rep.actual_cagr:.1%} for the real fund, a gap of {rep.tracking_difference:+.2%} a year.")
    if abs(rep.tracking_difference) < 0.005:
        text += " That's close enough for the simulation to stand in for the years before the fund existed."
    else:
        text += f" Adjust {fund}'s borrow spread above to close the gap."
    return text
