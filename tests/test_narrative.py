"""Auto-written takeaways: built only from the numbers they are given."""
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from bt import charts, narrative

START, END = pd.Timestamp("1996-12-31"), pd.Timestamp("2016-12-31")
CRASH = pd.Timestamp("2002-10-09")


def summary(fv, dd, lev, trough=CRASH, contributed=400_000.0):
    return dict(final_value=fv, contributed=contributed, multiple=fv / contributed, irr=0.11,
                max_drawdown=dd, peak_leverage=lev, trough=trough)


def test_money_words():
    assert narrative.money(400_000) == "$400,000"
    assert narrative.money(1_240_538) == "$1.24M"
    assert narrative.money(2.1e9) == "$2.10B"
    assert narrative.money(float("nan")) == "-"


def test_single_run_several_rules_same_crash():
    sums = {
        "none": summary(1_009_167, -0.87, 2.30),
        "calendar_yearly": summary(1_173_464, -0.72, 1.54),
        "buy_only": summary(1_240_538, -0.86, 2.21),
    }
    text = narrative.single_run("mix", START, END, sums, target_leverage=1.30)
    assert text.startswith("From Dec 1996 to Dec 2016, mix turned $400,000 of contributions into $1.01M to $1.24M")
    assert "Buy-only finished highest but let leverage climb to 2.21× (target 1.30×)." in text
    assert "Every rule lost at least 72% at its worst point, bottoming in Oct 2002." in text


def test_single_run_unlevered_skips_leverage_and_names_drawdown_range():
    sums = {
        "none": summary(900_000, -0.55, 1.0, pd.Timestamp("2009-03-09")),
        "calendar_yearly": summary(950_000, -0.50, 1.0, pd.Timestamp("2002-10-09")),
    }
    text = narrative.single_run("mix", START, END, sums, target_leverage=1.0)
    assert "leverage" not in text
    assert "Worst drops ranged from 50% (Calendar (yearly)) to 55% (No rebalancing)." in text


def test_single_run_identical_results_reads_as_one():
    sums = {charts.ANY_RULE: summary(743_611, -0.55, 1.0, pd.Timestamp("2009-03-09"))}
    text = narrative.single_run("100_voo", START, END, sums)
    assert "into $743,611 (1.86×, IRR 11.0%)" in text
    assert "Its worst drop was 55%, bottoming in Mar 2009." in text


def test_rolling_names_best_median_and_best_bad_case():
    starts = pd.date_range("1990-01-31", periods=101, freq="ME")
    spreads = {("a", "buy_only"): (0.5, 5.5), ("a", "none"): (1.5, 2.5), ("b", charts.ANY_RULE): (2.2, 2.8)}
    df = pd.concat(
        pd.DataFrame(dict(variant=v, rule=r, start=starts, multiple=np.linspace(lo, hi, 101)))
        for (v, r), (lo, hi) in spreads.items()
    )
    p5 = lambda lo, hi: lo + 0.05 * (hi - lo)  # noqa: E731  linear spacing: quantile is exact
    text = narrative.rolling(df, 20)
    assert text == (
        "Across 101 start months per portfolio, a with Buy-only had the best median 20-year outcome: "
        "3.00× what you put in. In the worst 5% of windows, b held up best, at "
        f"{p5(2.2, 2.8):.2f}×. The weakest bad case was a with Buy-only, at {p5(0.5, 5.5):.2f}×."
    )


def test_rolling_with_one_combination_does_not_compare_it_with_itself():
    starts = pd.date_range("1990-01-31", periods=101, freq="ME")
    df = pd.DataFrame(dict(variant="a", rule=charts.ANY_RULE, start=starts, multiple=np.linspace(1.0, 3.0, 101)))
    assert narrative.rolling(df, 20) == (
        "Across 101 start months, a had a median 20-year outcome of 2.00× what you put in. "
        "The worst 5% of windows ended at 1.10× or less.")


def test_rolling_names_each_combination_once_when_two_are_equal():
    starts = pd.date_range("1990-01-31", periods=101, freq="ME")
    df = pd.concat(pd.DataFrame(dict(variant=v, rule="none", start=starts, multiple=np.linspace(1.0, 3.0, 101)))
                   for v in ("a", "b"))
    assert "weakest" not in narrative.rolling(df, 20)


@pytest.mark.parametrize("counts,text", [([19, 19], "19"), ([2, 4], "2–4"), ([254.0, 1947.0], "254–1,947")])
def test_count_range(counts, text):
    assert narrative.count_range(pd.Series(counts)) == text


def test_independent_stretches():
    assert narrative.independent_stretches(pd.Series([1, 1])) == "1 independent stretch of history"
    assert narrative.independent_stretches(pd.Series([1, 3])) == "1–3 independent stretches of history"


def test_price_changes_that_include_falls():
    assert narrative._price_range(0.37, 2.45) == "consumer prices rose between 37% and 245%"
    assert narrative._price_range(-0.26, 0.45) == "consumer prices changed by −26% to +45%"


def test_leverage_takeaway():
    idx = pd.date_range("2000-01-31", periods=4, freq="ME")
    frames = {
        "buy_only": pd.DataFrame({"effective_leverage": [1.3, 1.8, 2.2, 2.0], "w_TQQQ": [0.15, 0.4, 0.6, 0.5]}, idx),
        "calendar_yearly": pd.DataFrame({"effective_leverage": [1.3, 1.5, 1.3, 1.4], "w_TQQQ": [0.15, 0.25, 0.15, 0.2]}, idx),
    }
    text = narrative.leverage("mix", 1.30, frames, "TQQQ", 0.15)
    assert ("In this run it peaked at 2.20× with Buy-only, where TQQQ grew to as much as 60% of the portfolio "
            "against a 15% target.") in text
    assert "With Calendar (yearly) it never went above 1.50×." in text


def test_leverage_takeaway_names_a_rule_once():
    idx = pd.date_range("2000-01-31", periods=2, freq="ME")
    same = pd.DataFrame({"effective_leverage": [1.3, 1.8], "w_TQQQ": [0.15, 0.4]}, idx)
    text = narrative.leverage("mix", 1.30, {"none": same, "buy_only": same}, "TQQQ", 0.15)
    assert "peaked at 1.80× with No rebalancing" in text and "never went above" not in text


def test_leverage_takeaway_when_every_fund_has_the_same_leverage():
    idx = pd.date_range("2000-01-31", periods=2, freq="ME")
    frames = {r: pd.DataFrame({"effective_leverage": [3.0, 3.0], "w_UPRO": [0.55, w]}, idx)
              for r, w in {"calendar_yearly": 0.6, "none": 0.77}.items()}
    text = narrative.leverage("mix", 3.0, frames, "UPRO", 0.55)
    assert ("it never rose above that, but the mix still drifted: UPRO grew to as much as 77% of the portfolio with "
            "No rebalancing, against a 55% target.") in text


def test_leverage_takeaway_for_a_single_fund():
    idx = pd.date_range("2000-01-31", periods=2, freq="ME")
    frames = {charts.ANY_RULE: pd.DataFrame({"effective_leverage": [3.0, 3.0], "w_TQQQ": [1.0, 1.0]}, idx)}
    text = narrative.leverage("tqqq", 3.0, frames, "TQQQ", 1.0)
    assert text.startswith("tqqq holds only TQQQ, so its effective leverage stays at 3.00× under every rule.")


@pytest.mark.parametrize("td,fragment", [(0.001, "close enough"), (0.012, "Adjust TQQQ's borrow spread")])
def test_tracking_takeaway(td, fragment):
    rep = SimpleNamespace(start=pd.Timestamp("2010-02-11"), sim_cagr=0.35 + td, actual_cagr=0.35,
                          tracking_difference=td)
    text = narrative.tracking(rep)
    assert text.startswith("Since Feb 2010, the simulated TQQQ grew")
    assert fragment in text


# ---------------------------------------------------------------------------
# Trading costs (Phase 10)
# ---------------------------------------------------------------------------
def with_costs(s, paid, turnover):
    return dict(s, costs_paid=paid, cost_share=paid / s["final_value"], turnover=turnover)


def test_single_run_names_the_rule_that_traded_most():
    sums = {
        "calendar_monthly": with_costs(summary(1_000_000, -0.5, 1.0), 2_000.0, 0.12),
        "buy_only": with_costs(summary(1_100_000, -0.5, 1.0), 300.0, 0.0),
    }
    text = narrative.single_run("mix", START, END, sums)
    assert ("Calendar (monthly) traded the most (turnover 12% a year) and paid $2,000 in trading costs, "
            "0.20% of its final value; Buy-only paid the least, $300.") in text


def test_single_run_without_costs_says_nothing_about_them():
    sums = {r: with_costs(summary(fv, -0.5, 1.0), 0.0, t)
            for r, fv, t in [("calendar_yearly", 1e6, 0.05), ("buy_only", 1.1e6, 0.0)]}
    assert "cost" not in narrative.single_run("mix", START, END, sums)


def test_single_run_no_sales_costs_only_from_buying():
    sums = {"none": with_costs(summary(1e6, -0.5, 1.0), 300.0, 0.0),
            "buy_only": with_costs(summary(1.1e6, -0.5, 1.0), 320.0, 0.0)}
    assert "No rule sold anything, so trading costs came only from buying: $300 to $320." in \
        narrative.single_run("mix", START, END, sums)


def test_rolling_names_the_busiest_and_cheapest_combination():
    rows = []
    for rule, turnover, share in [("calendar_monthly", 0.3, 0.004), ("buy_only", 0.0, 0.0002)]:
        for i in range(10):
            rows.append(dict(variant="mix", rule=rule, start=pd.Timestamp("1990-01-31") + pd.offsets.MonthEnd(i),
                             multiple=2.0 + i / 10, costs_paid=share * 1e6, cost_share=share, turnover=turnover))
    text = narrative.rolling(pd.DataFrame(rows), 20)
    assert ("mix with Calendar (monthly) traded the most (median turnover 30% a year), and its trading costs took "
            "a median 0.40% of the final value, against 0.02% for mix with Buy-only.") in text


# ---------------------------------------------------------------------------
# Withdrawals (Phase 11)
# ---------------------------------------------------------------------------
PLAN = "4% of the starting value a year, raised with inflation, for 30 years"


def with_withdrawals(s, lasted, years=30.0, out=1_500_000.0, low=600_000.0, dep=None, start=START):
    return dict(s, success=float(lasted), years_lasted=years, total_withdrawn=out, lowest_value=low,
                depleted_at=pd.NaT if lasted else dep, withdraw_start=start)


def test_single_run_withdrawals_lasted():
    sums = {charts.ANY_RULE: with_withdrawals(summary(2_000_000, -0.5, 1.0, contributed=1e6), True)}
    text = narrative.single_run("100_voo", START, END, sums, withdraw=PLAN)
    assert text.startswith(f"From Dec 1996 to Dec 2016, 100_voo started with $1.00M and then withdrew {PLAN}.")
    assert "The money lasted: it paid out $1.50M and ended at $2.00M, with a low of $600,000" in text


def test_single_run_withdrawals_ran_out_after_contributing():
    dep = pd.Timestamp("2009-03-31")
    sums = {charts.ANY_RULE: with_withdrawals(summary(0.0, -0.6, 1.0), False, years=12.3, out=900_000, low=0.0,
                                              dep=dep, start=pd.Timestamp("2001-12-31"))}
    text = narrative.single_run("mix", START, END, sums, withdraw=PLAN)
    assert "took in $400,000 of contributions" in text
    assert "It ran out in Mar 2009, 12.3 years into withdrawals, after paying out $900,000." in text


def test_single_run_withdrawals_some_rules_ran_out():
    sums = {
        "none": with_withdrawals(summary(0.0, -0.6, 1.0), False, 20.0, 1.2e6, 0.0, pd.Timestamp("2010-06-30")),
        "buy_only": with_withdrawals(summary(0.0, -0.6, 1.0), False, 18.0, 1.1e6, 0.0, pd.Timestamp("2008-06-30")),
        "calendar_yearly": with_withdrawals(summary(500_000, -0.5, 1.0), True, 30.0, 1.6e6, 90_000),
    }
    text = narrative.single_run("mix", START, END, sums, withdraw=PLAN)
    assert "It ran out under No rebalancing and Buy-only (first in Jun 2008) but lasted under Calendar (yearly)." in text
    assert "Payouts ranged from $1.10M to $1.60M." in text


def test_single_run_withdrawals_lasted_under_every_rule():
    sums = {"none": with_withdrawals(summary(900_000, -0.5, 1.0), True, low=300_000),
            "buy_only": with_withdrawals(summary(1_100_000, -0.5, 1.0), True, low=250_000)}
    text = narrative.single_run("mix", START, END, sums, withdraw=PLAN)
    assert ("The money lasted under every rule. Buy-only ended highest, at $1.10M, though it also came closest "
            "to running out, dipping to $250,000.") in text


def wd_rows():
    rows = []
    starts = pd.date_range("1930-01-31", periods=10, freq="ME")
    for variant, rule, fails in [("voo", charts.ANY_RULE, 3), ("mix", "buy_only", 1), ("mix", "none", 0)]:
        for i, st in enumerate(starts):
            ok = i >= fails
            rows.append(dict(variant=variant, rule=rule, start=st, end=st + pd.offsets.MonthEnd(360),
                             multiple=2.0 if ok else 0.0, success=float(ok), years_lasted=30.0 if ok else 10.0 + i,
                             final_value=1e6 * (1 + i) if ok else 0.0))
    return pd.DataFrame(rows)


def test_withdrawals_takeaway():
    text = narrative.withdrawals(wd_rows(), PLAN)
    assert text.startswith(f"Withdrawing {PLAN}, mix with No rebalancing lasted most often, in 100% of its 10 start months; "
                           "voo lasted in 70% of its 10 start months.")
    assert "The quickest failure started in Jan 1930: voo ran out after 10.0 years of withdrawals." in text


def test_withdrawals_takeaway_when_nothing_ran_out():
    df = wd_rows()
    df = df[df["variant"] == "mix"].assign(success=1.0, final_value=lambda d: 1e6 + d.index)
    text = narrative.withdrawals(df[df["rule"] == "none"], PLAN)
    assert "mix with No rebalancing lasted in 100% of its 10 start months." in text
    assert "No window ran out; the lowest ending value was" in text


def test_rolling_takeaway_leads_with_success_when_withdrawing():
    text = narrative.rolling(wd_rows(), 30)
    assert text.startswith("With withdrawals, mix with No rebalancing lasted most often (100% of windows) and voo least "
                           "often (70%).")
    assert "what you put in left at the end, after withdrawals." in text
    assert "With withdrawals" not in narrative.rolling(wd_rows().drop(columns="success"), 30)


def test_costs_note_when_the_money_ran_out():
    s = with_costs(summary(1.0, -0.5, 1.0), 12.0, 0.0)
    s["final_value"], s["cost_share"] = 0.0, float("nan")
    assert narrative.costs_note_single({"none": s}) == " Trading costs came to $12."


# ---------------------------------------------------------------------------
# Taxes (Phase 13)
# ---------------------------------------------------------------------------
def _taxed(dividend, gains, final_tax, net, drag):
    return dict(taxes_paid=dividend + gains, dividend_tax=dividend, gains_tax=gains, final_tax=final_tax,
                final_after_tax=net, tax_drag=drag)


def test_tax_note_compares_selling_rules_with_buy_only():
    text = narrative.tax_note_single({
        "calendar_monthly": _taxed(1_000.0, 9_000.0, 5_000.0, 190_000.0, 0.0062),
        "buy_only": _taxed(1_100.0, 0.0, 12_000.0, 205_000.0, 0.0031),
        "none": _taxed(1_200.0, 0.0, 13_000.0, 200_000.0, 0.0035),
    })
    assert "Calendar (monthly) triggered the most tax on sales, $9,000, and paid $10,000" in text
    assert "Buy-only and No rebalancing paid tax only on dividends and interest." in text
    assert "Buy-only ended highest, at $205,000; taxes cost 0.31% to 0.62% a year of IRR" in text


def test_tax_note_when_nothing_is_sold_or_one_rule():
    sold = {"buy_only": _taxed(1_100.0, 0.0, 12_000.0, 205_000.0, 0.0031),
            "none": _taxed(1_200.0, 0.0, 13_000.0, 200_000.0, 0.0035)}
    assert "No rule owed tax on sales" in narrative.tax_note_single(sold)
    one = narrative.tax_note_single({"any rule": _taxed(1_100.0, 0.0, 12_000.0, 205_000.0, 0.0031)})
    assert one == (" Taxes took $1,100 on dividends and interest along the way; selling everything at the end would cost $12,000 "
                   "more and leave $205,000. In all, taxes lowered the IRR by 0.31% a year.")
    gains = narrative.tax_note_single({"hybrid_k1.5": _taxed(1_100.0, 400.0, 0.0, 0.0, np.nan)})
    assert gains == " Taxes took $1,500 ($1,100 on dividends and interest, $400 on gains from selling) along the way."


def test_no_tax_note_in_a_tax_deferred_account():
    assert narrative.tax_note_single({"none": dict(final_value=1.0)}) == ""
    assert narrative.tax_note_rolling(pd.DataFrame({"variant": ["a"], "rule": ["none"]})) == ""


def test_rolling_compares_after_tax_in_a_taxable_account():
    df = pd.DataFrame({
        "variant": ["m"] * 4, "rule": ["calendar_yearly"] * 2 + ["buy_only"] * 2,
        "start": pd.to_datetime(["2000-01-31", "2000-02-29"] * 2),
        "multiple": [3.0, 3.2, 2.9, 3.1], "multiple_after_tax": [2.5, 2.6, 2.7, 2.8],
        "tax_drag": [0.008, 0.009, 0.004, 0.005],
    })
    text = narrative.rolling(df, 20)
    assert "m with Buy-only had the best median 20-year outcome: 2.75× what you put in, after selling everything" in text
    assert "Taxes cost m with Calendar (yearly) the most (a median 0.85% a year of IRR)" in text
    untaxed = narrative.rolling(df.drop(columns=["multiple_after_tax", "tax_drag"]), 20)
    assert "m with Calendar (yearly) had the best median 20-year outcome: 3.10× what you put in." in untaxed
    assert "Taxes" not in untaxed


def _mc(combos, n=200, contributed=100.0, **cols):
    """Monte Carlo rows: each combo's multiples run evenly from lo to hi over n paths."""
    df = pd.concat(
        pd.DataFrame(dict(variant=v, rule=r, path=range(n), multiple=np.linspace(lo, hi, n), contributed=contributed))
        for (v, r), (lo, hi) in combos.items()
    ).assign(**cols)
    return df.assign(final_value=df["multiple"] * contributed)


def test_montecarlo_takeaway_several_combinations():
    from bt.montecarlo import outcome_table

    df = _mc({("a", "buy_only"): (0.5, 5.5), ("a", "none"): (1.5, 2.5), ("b", charts.ANY_RULE): (0.2, 2.0)})
    text = narrative.montecarlo(df, outcome_table(df, 250.0), 20, 250.0)
    assert text == ("Across 200 resampled 20-year paths, a with Buy-only had the best median outcome: 3.00× what you "
                    "put in. a with No rebalancing held up best when things went badly: one path in 20 ended below 1.55×, "
                    "against 0.29× for b. a with Buy-only reached $250 most often, in 60% of paths; b least often, "
                    "in 0%.")


def test_montecarlo_takeaway_one_combination_real_dollars():
    from bt.montecarlo import outcome_table

    df = _mc({("voo", charts.ANY_RULE): (1.0, 3.0)}).assign(inflation=np.linspace(0.2, 1.2, 200))
    text = narrative.montecarlo(df, outcome_table(df, 50.0), 30, 50.0)
    assert text.startswith("Across 200 resampled 30-year paths, voo ended with a median 2.00× what you put in. "
                           "One path in 20 ended below 1.10×. voo reached $50 in 100% of paths.")
    assert "consumer prices rose between 25% and 115%" in text


def test_montecarlo_takeaway_with_withdrawals_and_taxes():
    from bt.montecarlo import outcome_table

    df = _mc({("a", "none"): (0.0, 5.0), ("b", "none"): (0.0, 1.0)}, contributed=100.0)
    df["success"] = (df["path"] >= np.where(df["variant"] == "a", 20, 100)).astype(float)
    df["multiple_after_tax"] = np.where(df["path"] >= 20, df["multiple"] * 0.9, 0.0)
    df["final_after_tax"], df["tax_drag"] = df["multiple_after_tax"] * 100, np.where(df["variant"] == "a", 0.01, 0.02)
    text = narrative.montecarlo(df, outcome_table(df, 1_000.0), 30, 1_000.0)
    assert text.startswith("With withdrawals, a with No rebalancing lasted most often (90% of paths) and b with No rebalancing least often "
                           "(50%). Across 200 resampled 30-year paths, a with No rebalancing had the best median outcome: 2.25× "
                           "what you put in, after withdrawals and taxes.")
    assert "held up best" not in text  # both bad cases ran out: 0.00× says nothing
    assert "Every combination reached $1,000 in 0% of paths." in text
    assert "Taxes cost b with No rebalancing the most (a median 2.00% a year of IRR)" in text
    lasted = df.assign(success=1.0)
    assert narrative.montecarlo(lasted, outcome_table(lasted, 0), 30, 0).startswith(
        "With withdrawals, the money lasted in every path.")
