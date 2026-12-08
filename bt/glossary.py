"""Plain-language explanations for the dashboard's terms (no Streamlit imports).

Technical names stay the primary labels in the UI; the `help` text is what a
reader sees on hover.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Term:
    label: str
    help: str


METRICS: dict[str, Term] = {
    "final_value": Term("Final value", "Portfolio value at the end of the run, in nominal dollars."),
    "contributed": Term("Contributed", "Everything you put in: the lump sum plus every monthly contribution."),
    "multiple": Term("Final ÷ contributed", "Money multiple: final value divided by everything you put in."),
    "irr": Term("IRR", "Your annual return, counting when each dollar went in (money-weighted)."),
    "twr_cagr": Term(
        "TWR CAGR",
        "Yearly growth rate of the portfolio itself, ignoring when money was added (time-weighted).",
    ),
    "max_drawdown": Term(
        "Max drawdown",
        "Worst fall from a peak, measured daily on the time-weighted unit value, so new contributions "
        "don't hide losses.",
    ),
    "max_drawdown_monthly": Term(
        "Max drawdown (month-end)", "Worst fall from a peak, using month-end values only."
    ),
    "peak_leverage": Term(
        "Peak leverage",
        "Highest effective leverage at any month-end. Effective leverage is the sum of each fund's "
        "weight times its leverage, so a 3× fund counts three times.",
    ),
}

TERMS: dict[str, Term] = {
    "effective_leverage": Term(
        "Effective leverage",
        "Sum of each fund's weight times its leverage. 15% in a 3× fund plus 85% unlevered is 1.30×.",
    ),
    "window": Term(
        "Rolling window",
        "One run of your plan for a fixed number of years. A window starts at every month-end with "
        "enough data, so neighbouring windows share most of their history.",
    ),
    "percentiles": Term(
        "p5 … p95",
        "Percentiles across windows. p50 is the median window; p5 is the 5% mark from the bottom.",
    ),
    "independent": Term(
        "≈ Independent",
        "The history all windows cover, divided by the window length: roughly how many "
        "non-overlapping windows fit.",
    ),
    "proxy": Term(
        "Proxy",
        "A similar index or simulated series used for dates before a fund existed.",
    ),
    "tracking_difference": Term(
        "Tracking difference",
        "Simulated CAGR minus the real fund's CAGR over the same dates. Near zero means the "
        "simulation's cost assumptions match reality.",
    ),
    "tracking_error": Term(
        "Tracking error",
        "Annualized standard deviation of the daily gap between simulated and real returns.",
    ),
    "expense_ratio": Term("Expense ratio", "The fund's yearly fee, taken out daily."),
    "borrow_spread": Term(
        "Borrow spread",
        "Extra yearly cost of the fund's leverage on top of the 3-month T-bill rate.",
    ),
    "borrow_fallback": Term(
        "Fallback borrow rate",
        "T-bill rate used for dates the FRED DTB3 series doesn't cover.",
    ),
    "log_scale": Term("Log scale", "Equal distances mean equal percentage changes, so early years stay readable."),
}

RULE_NAMES = {"none": "None", "calendar": "Calendar", "band": "Band", "buy_only": "Buy-only", "hybrid": "Hybrid"}

_FREQ_WORDS = {"monthly": "every month", "quarterly": "every quarter", "yearly": "on each anniversary of the start"}


def rule_hint(kind: str, *, freq: str = "yearly", abs_band: float | None = 0.05,
              rel_band: float | None = None, k: float = 1.5) -> str:
    """One-line plain-English description of a rebalancing rule."""
    if kind == "none":
        return "Never rebalance. New money goes in at target weights and the mix drifts with the market."
    if kind == "calendar":
        return f"Reset every fund to its target {_FREQ_WORDS.get(freq, freq)}."
    if kind == "band":
        parts = []
        if abs_band is not None:
            parts.append(f"±{abs_band * 100:g} points")
        if rel_band is not None:
            parts.append(f"±{rel_band * 100:g}% of its target")
        return f"Reset every fund to target when any one drifts more than {' or '.join(parts)}."
    if kind == "buy_only":
        return "Never sell. Each contribution goes to the most underweight funds first."
    if kind == "hybrid":
        return f"Like buy-only, but sell a fund back to target once it passes {k:g}× its target weight."
    raise ValueError(f"unknown rule kind {kind!r}")


def rule_hint_from_name(name: str) -> str:
    """Hint for a rule's repr, e.g. 'calendar_quarterly', 'band_abs0.05_rel0.25', 'hybrid_k1.5'."""
    for kind in ["buy_only", "calendar", "band", "hybrid", "none"]:
        if name.startswith(kind):
            break
    else:
        raise ValueError(f"unknown rule name {name!r}")
    rest = name[len(kind):].lstrip("_")
    if kind == "calendar":
        return rule_hint(kind, freq=rest or "yearly")
    if kind == "hybrid":
        return rule_hint(kind, k=float(rest.removeprefix("k") or 1.5))
    if kind == "band":
        abs_band = rel_band = None
        for p in rest.split("_"):
            if p.startswith("abs"):
                abs_band = float(p[3:])
            elif p.startswith("rel"):
                rel_band = float(p[3:])
        return rule_hint(kind, abs_band=abs_band, rel_band=rel_band)
    return rule_hint(kind)
