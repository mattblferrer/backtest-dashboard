"""Auto-written one-paragraph takeaways for each results page (no Streamlit imports).

Every sentence is built from computed numbers; nothing here is advice.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from bt.charts import ANY_RULE, fmt_chance, rule_label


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


def _price_range(lo: float, hi: float) -> str:
    """'consumer prices rose between 37% and 245%', or with falls: 'consumer prices changed by −26% to +45%'."""
    if lo >= 0:
        return f"consumer prices rose between {lo:.0%} and {hi:.0%}"
    return f"consumer prices changed by {lo:+.0%} to {hi:+.0%}".replace("-", "−")


def count_range(counts) -> str:
    """'254–947', or '254' when all the counts are the same."""
    lo, hi = int(min(counts)), int(max(counts))
    return f"{lo:,}" if lo == hi else f"{lo:,}–{hi:,}"


def independent_stretches(counts) -> str:
    """'1 independent stretch of history' or '2–4 independent stretches of history'."""
    return f"{count_range(counts)} independent stretch{'' if max(counts) == 1 else 'es'} of history"


def real_note_single(start, inflation: float) -> str:
    """Real-mode sentence for one run: which dollars, and how much prices moved over the run."""
    return (f" All amounts are in {month(start)} dollars (inflation-adjusted): consumer prices "
            f"{_prices(inflation)} over the run.")


def real_note_rolling(inflation: pd.Series, window_years: int) -> str:
    """Real-mode sentence for rolling windows: the range of cumulative inflation across windows."""
    lo, med, hi = float(inflation.min()), float(inflation.median()), float(inflation.max())
    return (f" Amounts are in each window's start-month dollars (inflation-adjusted). Over a {window_years}-year "
            f"window, {_price_range(lo, hi)} (median {med:.0%}).")


def single_run(
    variant: str, start, end, sums: dict[str, dict], target_leverage: float | None = None,
    inflation: float | None = None, withdraw: str | None = None,
) -> str:
    """sums: rule name -> summary dict with final_value, contributed, multiple, irr,
    max_drawdown, peak_leverage and trough (date of the deepest drawdown). With a withdrawal
    phase they also hold success, years_lasted, lowest_value, total_withdrawn and depleted_at, and
    in a taxable account taxes_paid, dividend_tax, gains_tax, final_tax, final_after_tax and tax_drag.

    inflation: cumulative CPI change over the run, given in real mode only.
    withdraw: the plan's withdrawals in words (`glossary.withdraw_phrase`), given with a withdrawal phase.
    """
    if withdraw is not None:
        text = _single_run_withdraw(variant, start, end, sums, withdraw)
    else:
        text = _single_run(variant, start, end, sums, target_leverage)
    text += costs_note_single(sums) + tax_note_single(sums)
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

    return text + _drawdowns(rows)


def _drawdowns(rows: pd.DataFrame) -> str:
    dd = rows["max_drawdown"].astype(float)
    troughs = {month(t) for t in rows["trough"]}
    if len(troughs) == 1:
        return f" Every rule lost at least {abs(dd.max()):.0%} at its worst point, bottoming in {troughs.pop()}."
    mild, deep = dd.idxmax(), dd.idxmin()
    return (f" Worst drops ranged from {abs(dd[mild]):.0%} ({rule_label(mild)}) "
            f"to {abs(dd[deep]):.0%} ({rule_label(deep)}).")


def _rules_list(rules) -> str:
    names = [rule_label(r) for r in rules]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _single_run_withdraw(variant: str, start, end, sums: dict[str, dict], withdraw: str) -> str:
    """One run with a withdrawal phase: did the money last, and under which rules."""
    rows = pd.DataFrame(sums).T
    contrib = float(rows["contributed"].iloc[0])
    lasted = rows["success"].astype(float) > 0
    out = rows["total_withdrawn"].astype(float)
    straight_away = "withdraw_start" in rows and pd.Timestamp(rows["withdraw_start"].iloc[0]) == pd.Timestamp(start)
    took = f"started with {money(contrib)}" if straight_away else f"took in {money(contrib)} of contributions"
    text = f"From {month(start)} to {month(end)}, {variant} {took} and then withdrew {withdraw}."
    if len(rows) == 1 or np.allclose(rows["final_value"].astype(float), float(rows["final_value"].iloc[0])):
        r = rows.iloc[0]
        if r.success:
            text += (f" The money lasted: it paid out {money(r.total_withdrawn)} and ended at {money(r.final_value)}, "
                     f"with a low of {money(r.lowest_value)} after withdrawals began.")
        else:
            text += (f" It ran out in {month(r.depleted_at)}, {r.years_lasted:.1f} years into withdrawals, "
                     f"after paying out {money(r.total_withdrawn)}.")
        return text + f" Its worst drop was {abs(r.max_drawdown):.0%}, bottoming in {month(r.trough)}."
    if lasted.all():
        fv, low = rows["final_value"].astype(float), rows["lowest_value"].astype(float)
        top, close = fv.idxmax(), low.idxmin()
        text += f" The money lasted under every rule. {rule_label(top)} ended highest, at {money(fv.max())}"
        text += (f", though it also came closest to running out, dipping to {money(low.min())}." if close == top else
                 f"; {rule_label(close)} came closest to running out, dipping to {money(low.min())}.")
    elif not lasted.any():
        dep = pd.to_datetime(rows["depleted_at"])
        first, last = dep.idxmin(), dep.idxmax()
        text += (f" The money ran out under every rule: first under {rule_label(first)} in {month(dep[first])}, "
                 f"{float(rows.loc[first, 'years_lasted']):.1f} years into withdrawals")
        text += ("." if first == last or dep[first] == dep[last]
                 else f", last under {rule_label(last)} in {month(dep[last])}.")
    else:
        failed = rows[~lasted]
        dep = pd.to_datetime(failed["depleted_at"])
        text += (f" It ran out under {_rules_list(failed.index)} (first in {month(dep.min())}) but lasted under "
                 f"{_rules_list(rows.index[lasted])}.")
    if not np.allclose(out, out.iloc[0]):
        text += f" Payouts ranged from {money(out.min())} to {money(out.max())}."
    return text + _drawdowns(rows)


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
    withdraws = "success" in rows
    if len(rows) == 1 or np.allclose(paid, paid.iloc[0]):
        r = rows.index[0]
        of_final = f" ({share[r]:.2%} of the final value)" if np.isfinite(share[r]) else ""
        return f" Trading costs came to {money(paid[r])}{of_final}."
    if turnover.max() <= 0:
        how = ("No rule sold anything to rebalance, so trading costs came only from buying and from selling to pay "
               "withdrawals" if withdraws else "No rule sold anything, so trading costs came only from buying")
        return f" {how}: {money(paid.min())} to {money(paid.max())}."
    busy, cheap = turnover.idxmax(), paid.idxmin()
    text = (f" {rule_label(busy)} traded the most (turnover {turnover[busy]:.0%} a year) and paid "
            f"{money(paid[busy])} in trading costs"
            + (f", {share[busy]:.2%} of its final value" if np.isfinite(share[busy]) else ""))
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
        if "success" in results:
            return (" Nothing was sold to rebalance, so trading costs came only from buying and from selling to "
                    f"pay withdrawals: a median {share.min():.2%} to {share.max():.2%} of the final value.")
        return (f" Nothing was ever sold, so trading costs came only from buying: a median {share.min():.2%} "
                f"to {share.max():.2%} of the final value.")
    busy, cheap = turnover.idxmax(), share.idxmin()
    text = (f" {_combo(*busy)} traded the most (median turnover {turnover[busy]:.0%} a year), and its trading "
            f"costs took a median {share[busy]:.2%} of the final value")
    if cheap != busy:
        text += f", against {share[cheap]:.2%} for {_combo(*cheap)}"
    return text + "."


def _points(x: float) -> str:
    """A yearly return difference: '0.42%'."""
    return f"{x:.2%}"


def tax_note_single(sums: dict[str, dict]) -> str:
    """Tax sentences for one run in a taxable account: which rule paid the most on the way, and where
    everyone stands after cashing out. Empty in a tax-deferred account."""
    rows = pd.DataFrame(sums).T
    if "taxes_paid" not in rows:
        return ""
    num = lambda c: rows[c].astype(float)  # noqa: E731
    paid, gains, net, drag = num("taxes_paid"), num("gains_tax"), num("final_after_tax"), num("tax_drag")
    if len(rows) == 1 or np.allclose(paid, paid.iloc[0]) and np.allclose(net, net.iloc[0]):
        split = (f" ({money(num('dividend_tax').iloc[0])} on dividends and interest, {money(gains.iloc[0])} on gains "
                 "from selling)"
                 if gains.iloc[0] >= 0.5 else " on dividends and interest")
        text = f" Taxes took {money(paid.iloc[0])}{split} along the way"
        if net.iloc[0] > 0:
            text += (f"; selling everything at the end would cost {money(num('final_tax').iloc[0])} more and leave "
                     f"{money(net.iloc[0])}")
        if np.isfinite(drag.iloc[0]):
            text += f". In all, taxes lowered the IRR by {_points(drag.iloc[0])} a year"
        return text + "."
    if gains.max() < 0.5:
        text = (f" No rule owed tax on sales before the end, so the only tax along the way was on dividends and interest: "
                f"{money(paid.min())} to {money(paid.max())}.")
    else:
        most, least = gains.idxmax(), paid.idxmin()
        text = (f" {rule_label(most)} triggered the most tax on sales, {money(gains[most])}, and paid "
                f"{money(paid[most])} of tax along the way.")
        free = list(rows.index[gains < 0.5])
        if free:
            text += f" {_rules_list(free)} paid tax only on dividends and interest."
        elif least != most:
            text += f" {rule_label(least)} paid the least, {money(paid[least])}."
    if net.max() > 0:
        best = net.idxmax()
        text += f" After selling everything and paying the tax, {rule_label(best)} ended highest, at {money(net[best])}"
        text += "." if not drag.notna().any() else f"; taxes cost {_span(drag, _points)} a year of IRR, depending on the rule."
    return text


def _span(x: pd.Series, fmt) -> str:
    """'0.3%' or '0.3% to 0.6%'."""
    lo, hi = fmt(x.min()), fmt(x.max())
    return lo if lo == hi else f"{lo} to {hi}"


def tax_note_rolling(results: pd.DataFrame) -> str:
    """Tax sentence across windows: which combination lost the most IRR to taxes, and which the least."""
    if "tax_drag" not in results:
        return ""
    drag = results.groupby(["variant", "rule"], sort=False)["tax_drag"].median().dropna()
    if not len(drag):
        return ""
    most, least = drag.idxmax(), drag.idxmin()
    if most == least or _points(drag[most]) == _points(drag[least]):
        return f" Taxes cost a median {_points(drag[most])} a year of IRR."
    return (f" Taxes cost {_combo(*most)} the most (a median {_points(drag[most])} a year of IRR) and "
            f"{_combo(*least)} the least ({_points(drag[least])}).")


def rolling(results: pd.DataFrame, window_years: int) -> str:
    """results: one row per (variant, rule, start) with a `multiple` column, plus `inflation`
    (cumulative CPI change per window) in real mode. In a taxable account outcomes are compared
    after tax (`multiple_after_tax`)."""
    taxed = "multiple_after_tax" in results
    g = results.groupby(["variant", "rule"], sort=False)["multiple_after_tax" if taxed else "multiple"]
    med, p5 = g.median(), g.quantile(0.05)
    starts = count_range(results.groupby("variant")["start"].nunique() if "start" in results else g.size())
    best, safe, worst = med.idxmax(), p5.idxmax(), p5.idxmin()
    withdraws = "success" in results
    put_in = "what you put in" + (
        f" left at the end, after withdrawals{' and taxes' if taxed else ''}" if withdraws
        else ", after selling everything and paying the taxes" if taxed else "")
    if len(med) == 1:
        text = (f"Across {starts} start months, {_combo(*best)} had a median {window_years}-year outcome of "
                f"{med[best]:.2f}× {put_in}. The worst 5% of windows ended at {p5[best]:.2f}× or less.")
    else:
        text = (f"Across {starts} start months per portfolio, {_combo(*best)} had the best median {window_years}-year "
                f"outcome: {med[best]:.2f}× {put_in}.")
        text += (f" It also held up best in the worst 5% of windows, at {p5[safe]:.2f}×." if best == safe else
                 f" In the worst 5% of windows, {_combo(*safe)} held up best, at {p5[safe]:.2f}×.")
        if worst != safe:
            text += f" The weakest bad case was {_combo(*worst)}, at {p5[worst]:.2f}×."
    if withdraws:  # whether the money lasted matters more than what was left
        text = withdraw_note_rolling(results).strip() + " " + text
    text += costs_note_rolling(results) + tax_note_rolling(results)
    if "inflation" in results:  # real mode: one inflation figure per start month
        per_start = results.drop_duplicates("start")["inflation"] if "start" in results else results["inflation"]
        text += real_note_rolling(per_start, window_years)
    return text


def montecarlo(results: pd.DataFrame, outcomes: pd.DataFrame, years: int, target: float) -> str:
    """Takeaway for the 'What might happen?' page.

    results: `run_montecarlo` rows (one per variant, rule and path); outcomes: `outcome_table` of them
    for `target`. In a taxable account outcomes are after tax.
    """
    taxed, withdraws = "multiple_after_tax" in results, "success" in results
    g = results.groupby(["variant", "rule"], sort=False)["multiple_after_tax" if taxed else "multiple"]
    med, p5 = g.median(), g.quantile(0.05)
    n = int(outcomes["paths"].iloc[0])
    paths = f"{n:,} resampled {years}-year paths"
    best, safe, worst = med.idxmax(), p5.idxmax(), p5.idxmin()
    put_in = ("what you put in" + (", after withdrawals" if withdraws else "")
              + ((" and taxes" if withdraws else ", after selling everything and paying the taxes") if taxed else ""))
    text = withdraw_note_rolling(results, "paths").strip() + " " if withdraws else ""
    if len(med) == 1:
        text += f"Across {paths}, {_combo(*best)} ended with a median {med[best]:.2f}× {put_in}."
        if p5[best] >= 0.005:  # 0.00× means the money ran out, which the success rate covers
            text += f" One path in 20 ended below {p5[best]:.2f}×."
    else:
        text += f"Across {paths}, {_combo(*best)} had the best median outcome: {med[best]:.2f}× {put_in}."
        if p5[safe] >= 0.005:
            also = "It also" if safe == best else _combo(*safe)
            text += (f" {also} held up best when things went badly: one path in 20 ended below {p5[safe]:.2f}×"
                     + (f", against {p5[worst]:.2f}× for {_combo(*worst)}." if worst != safe else "."))
    reach = outcomes["reach_target"]
    top, low = reach.idxmax(), reach.idxmin()
    if fmt_chance(reach[top]) == fmt_chance(reach[low]):
        who = _combo(*top) if len(reach) == 1 else "Every combination"
        text += f" {who} reached {money(target)} in {fmt_chance(reach[top])} of paths."
    else:
        text += (f" {_combo(*top)} reached {money(target)} most often, in {fmt_chance(reach[top])} of paths; "
                 f"{_combo(*low)} least often, in {fmt_chance(reach[low])}.")
    text += tax_note_rolling(results)
    if "inflation" in results:
        lo, hi = results["inflation"].quantile(0.05), results["inflation"].quantile(0.95)
        text += f" Amounts are in start-date dollars (inflation-adjusted): in 90% of paths, {_price_range(lo, hi)}."
    return text


def assumed_note(outcomes: pd.DataFrame, history: pd.DataFrame, target: float) -> str:
    """How the chances on assumed returns compare with replaying history as it was.

    Both are `outcome_table` results for the same plan. With withdrawals it compares how often the money lasted.
    """
    key = "success" if "success" in outcomes else "reach_target"
    what = "the money lasted" if key == "success" else f"it reached {money(target)}"
    top = outcomes[key].idxmax()
    text = (f" These are your assumed returns, not a prediction. For {_combo(*top)}, {what} in "
            f"{fmt_chance(outcomes.loc[top, key])} of paths, against {fmt_chance(history.loc[top, key])} with returns as "
            "in history.")
    gap = (outcomes[key] - history[key]).reindex(outcomes.index)
    far = gap.abs().idxmax()
    if far != top and abs(gap[far]) >= 0.005:
        text += (f" The assumptions matter most for {_combo(*far)}: {fmt_chance(outcomes.loc[far, key])} against "
                 f"{fmt_chance(history.loc[far, key])}.")
    return text


def withdraw_note_rolling(results: pd.DataFrame, unit: str = "windows") -> str:
    """Success-rate sentence across windows or resampled paths (empty when the plan has no withdrawal phase)."""
    if "success" not in results:
        return ""
    rate = results.groupby(["variant", "rule"], sort=False)["success"].mean()
    if (rate == 1).all():
        return f" With withdrawals, the money lasted in every {unit.removesuffix('s')}."
    best, worst = rate.idxmax(), rate.idxmin()
    if len(rate) == 1 or rate[best] == rate[worst]:
        return f" With withdrawals, the money lasted in {rate[best]:.0%} of {unit}."
    return (f" With withdrawals, {_combo(*best)} lasted most often ({rate[best]:.0%} of {unit}) and "
            f"{_combo(*worst)} least often ({rate[worst]:.0%}).")


def withdrawals(results: pd.DataFrame, withdraw: str) -> str:
    """Takeaway for the 'Will it last?' page. results: rolling rows with success, years_lasted,
    final_value and start (plus inflation in real mode); withdraw: the plan in words."""
    g = results.groupby(["variant", "rule"], sort=False)
    rate = g["success"].mean()
    counts = results.groupby("variant")["start"].nunique()

    def of_starts(combo) -> str:
        return f"{rate[combo]:.0%} of its {int(counts[combo[0]]):,} start months"

    best = rate.idxmax()
    text = f"Withdrawing {withdraw}, "
    if len(rate) == 1:
        text += f"{_combo(*best)} lasted in {of_starts(best)}."
    elif (rate == rate[best]).all():
        n = int(counts.min()) if counts.min() == counts.max() else None
        text += (f"every portfolio and rule lasted in {rate[best]:.0%} of "
                 + (f"its {n:,} start months." if n is not None else "their start months."))
    else:
        worst = rate.idxmin()
        text += f"{_combo(*best)} lasted most often, in {of_starts(best)}; {_combo(*worst)} lasted in {of_starts(worst)}."
    failed = results[results["success"] == 0]
    if len(failed):
        f = failed.sort_values(["years_lasted", "start"]).iloc[0]
        text += (f" The quickest failure started in {month(f.start)}: {_combo(f.variant, f.rule)} ran out after "
                 f"{f.years_lasted:.1f} years of withdrawals.")
    else:
        f = results.sort_values("final_value").iloc[0]
        text += (f" No window ran out; the lowest ending value was {money(f.final_value)} "
                 f"({_combo(f.variant, f.rule)}, starting in {month(f.start)}).")
    if "inflation" in results:
        window_years = int(round((results["end"].iloc[0] - results["start"].iloc[0]).days / 365.25))
        text += real_note_rolling(results.drop_duplicates("start")["inflation"], window_years)
    return text


def contribution_days(sums: dict[str, dict]) -> str:
    """One plan, start month and rule on several contribution days.

    sums: day label ('Month-end', 'Day 15') -> summary dict with final_value and irr (plus success
    with a withdrawal phase).
    """
    rows = pd.DataFrame(sums).T
    if len(rows) < 2:
        return ""
    fv, irr_ = rows["final_value"].astype(float), rows["irr"].astype(float)
    lo, hi = fv.idxmin(), fv.idxmax()
    if np.isclose(fv[lo], fv[hi], rtol=5e-4, atol=0.5):
        text = f"The contribution day made almost no difference: every day ended near {money(fv[hi])}"
    else:
        text = (f"Changing only the contribution day moved the final value from {money(fv[lo])} ({lo}) "
                f"to {money(fv[hi])} ({hi})")
        if fv[lo] > 0:
            text += f", {fv[hi] / fv[lo] - 1:.1%} apart"
    text += f", with IRRs from {irr_.min():.1%} to {irr_.max():.1%}."
    if "success" in rows:
        failed = [d for d in rows.index if float(rows.loc[d, "success"]) == 0]
        if failed and len(failed) < len(rows):
            text += f" The money ran out with {_and(failed)} but lasted with the other days."
        elif failed:
            text += " The money ran out whichever day was used."
    return text + (" Each run also starts and ends on its own day, so part of any gap is the market's moves "
                   "in those few weeks.")


def frequencies(sums: dict[str, dict], threshold_rule: bool = False) -> str:
    """One plan, start month and rule on several contribution schedules.

    sums: 'Monthly' first, then the other labels -> summary dict with final_value, irr and head_start
    (dollars, see `bt.metrics.head_start`), plus success with a withdrawal phase. threshold_rule: the rule
    sells when a fund crosses a limit (band, hybrid).
    """
    names = [n for n in sums if n != "Monthly"]
    if "Monthly" not in sums or not names:
        return ""
    base = float(sums["Monthly"]["final_value"])
    if base <= 0:
        return "The money ran out on the monthly schedule, so there is no final value to compare the others with."
    gap = {n: float(sums[n]["final_value"]) / base - 1 for n in names}
    start = {n: float(sums[n].get("head_start", 0.0)) / base for n in names}
    far = max(names, key=lambda n: abs(gap[n]))
    if all(abs(g) < 5e-4 for g in gap.values()):
        text = f"How often you contribute made almost no difference: every schedule ended near {money(base)}."
    else:
        text = (f"The biggest gap to contributing monthly was {gap[far]:+.1%} ({far.lower()}: "
                f"{money(float(sums[far]['final_value']))} against {money(base)}).")
    text += (f" Going in sooner accounts for about {start[far]:+.2%} of the {far.lower()} result, at this run's own "
             f"return; the other {gap[far] - start[far]:+.2%} is which days' prices the money met")
    text += (" and when the rule sold. This rule sells when a fund crosses a limit, so a small nudge can move a sale by "
             "a month, and the gap can go either way from another start month." if threshold_rule else ".")
    if "success" in sums["Monthly"]:
        failed = [n for n in sums if float(sums[n]["success"]) == 0]
        if failed:
            text += f" The money ran out with {_and([n.lower() for n in failed])} contributions."
    return text


def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def leverage(
    variant: str, target: float, frames: dict[str, pd.DataFrame], fund: str, fund_target: float,
    gross_target: float | None = None,
) -> str:
    """frames: rule name -> single-run frame with effective_leverage (and gross_leverage) and w_<fund> columns.

    gross_target is given when the portfolio holds an inverse fund; the text then also covers gross exposure.
    """
    if fund_target >= 1:  # nothing to drift against
        text = (f"{variant} holds only {fund}, so its effective leverage stays at {target:.2f}× under every rule. "
                "Pick a portfolio that mixes it with other funds to see leverage drift.")
    else:
        peaks = pd.Series({r: float(f["effective_leverage"].max()) for r, f in frames.items()})
        weights = pd.Series({r: float(f[f"w_{fund}"].max()) for r, f in frames.items()})
        hi, lo = peaks.idxmax(), peaks.idxmin()
        text = f"{variant} targets {target:.2f}× effective leverage. "
        if peaks[hi] < target + 0.005:  # such as a mix of funds that are all 3x
            hi = weights.idxmax()
            text += (f"In this run it never rose above that, but the mix still drifted: {fund} grew to as much as "
                     f"{weights[hi]:.0%} of the portfolio with {rule_label(hi)}, against a {fund_target:.0%} target.")
        else:
            text += (f"In this run it peaked at {peaks[hi]:.2f}× with {rule_label(hi)}, where {fund} grew to as much as "
                     f"{weights[hi]:.0%} of the portfolio against a {fund_target:.0%} target.")
            if lo != hi:
                text += f" With {rule_label(lo)} it never went above {peaks[lo]:.2f}×."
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
