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
    "final_value": Term("Final value", "Portfolio value at the end of the run, in nominal dollars (not adjusted "
                        "for inflation)."),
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
    "nominal": Term(
        "Nominal dollars",
        "Dollars as they were at the time, not adjusted for inflation. $100 in 1990 and $100 today count the same.",
    ),
    "real": Term(
        "Real (inflation-adjusted)",
        "Every return has inflation taken out, so results show purchasing power. Your contributions are read "
        "as start-date dollars: in actual dollars they rise with prices.",
    ),
    "cpi": Term(
        "CPI",
        "Consumer Price Index (CPI-U, not seasonally adjusted, from FRED): the US government's measure of "
        "the prices households pay. Its monthly change is the inflation rate used here.",
    ),
    "start_date_dollars": Term(
        "Start-date dollars",
        "Dollars with the buying power they had in the run's start month. $1M in start-date dollars buys "
        "what $1M bought then.",
    ),
}

DOLLAR_METRICS = {"final_value", "contributed"}  # amounts whose unit changes with the dollar mode
RATE_METRICS = {"irr", "twr_cagr"}  # rates that become real rates


def dollars(real: bool) -> str:
    """Short unit for axis titles and captions."""
    return "start-date $" if real else "nominal $"


def dollars_phrase(real: bool) -> str:
    """Unit in running text."""
    return "start-date dollars (inflation-adjusted)" if real else "nominal dollars (not adjusted for inflation)"


def metric(key: str, real: bool = False) -> Term:
    """A metric's label and help, saying which kind of dollars (or real/nominal rate) it shows."""
    base = METRICS[key]
    if key in DOLLAR_METRICS:
        label = f"{base.label} ({dollars(real)})"
        if key == "final_value":
            help_text = ("Portfolio value at the end of the run, " + (
                "in start-date dollars: what it would buy at the start month's prices." if real
                else "in nominal dollars (not adjusted for inflation)."))
        else:
            help_text = base.help + (" Read as start-date dollars: in actual dollars each contribution "
                                     "rises with inflation." if real else "")
        return Term(label, help_text)
    if key in RATE_METRICS and real:
        return Term(f"Real {base.label}", base.help.rstrip(".") + ", after inflation.")
    if key == "multiple" and real:
        return Term(base.label, base.help + " Both are in start-date dollars, so 1× means you only kept pace "
                                            "with inflation.")
    return base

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
