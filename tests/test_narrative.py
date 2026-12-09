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
    assert "Worst drops ranged from 50% (Calendar (yearly)) to 55% (None)." in text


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


def test_leverage_takeaway():
    idx = pd.date_range("2000-01-31", periods=4, freq="ME")
    frames = {
        "buy_only": pd.DataFrame({"effective_leverage": [1.3, 1.8, 2.2, 2.0], "w_TQQQ": [0.15, 0.4, 0.6, 0.5]}, idx),
        "calendar_yearly": pd.DataFrame({"effective_leverage": [1.3, 1.5, 1.3, 1.4], "w_TQQQ": [0.15, 0.25, 0.15, 0.2]}, idx),
    }
    text = narrative.leverage("mix", 1.30, frames, "TQQQ", 0.15)
    assert "Buy-only let it reach 2.20×, with TQQQ peaking at 60% of the portfolio against a 15% target." in text
    assert "Calendar (yearly) kept it at or below 1.50×." in text


@pytest.mark.parametrize("td,fragment", [(0.001, "close enough"), (0.012, "Adjust TQQQ's borrow spread")])
def test_tracking_takeaway(td, fragment):
    rep = SimpleNamespace(start=pd.Timestamp("2010-02-11"), sim_cagr=0.35 + td, actual_cagr=0.35,
                          tracking_difference=td)
    text = narrative.tracking(rep)
    assert text.startswith("Since Feb 2010, the simulated TQQQ grew")
    assert fragment in text
