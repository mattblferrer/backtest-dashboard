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
        "Max drawdown (monthly)", "Worst fall from a peak, using only the value on each month's contribution "
        "date (month-end by default)."
    ),
    "peak_leverage": Term(
        "Peak leverage",
        "Highest effective leverage on any monthly contribution date. Effective leverage is the sum of each "
        "fund's weight times its leverage, so a 3× fund counts three times and a −1× inverse fund counts minus once.",
    ),
    "peak_gross_leverage": Term(
        "Peak gross exposure",
        "Highest gross exposure on any monthly contribution date: each fund's weight times the size of its "
        "leverage, ignoring direction, so long and inverse funds both add to it.",
    ),
    "costs_paid": Term(
        "Costs paid",
        "Trading costs over the whole run: half the bid/ask spread plus any commission on every dollar "
        "bought or sold, including each contribution's purchases.",
    ),
    "cost_share": Term(
        "Costs ÷ final",
        "Trading costs paid over the run as a share of the final value.",
    ),
    "turnover": Term(
        "Turnover",
        "Dollars sold per year as a share of the portfolio's average value. Buying with new contributions "
        "doesn't count, and neither does selling to pay a withdrawal, so a rule that never sells to "
        "rebalance has 0% turnover.",
    ),
    "success": Term(
        "Success rate",
        "Share of start months (or of resampled paths) in which the money never ran out: every withdrawal was "
        "paid in full to the end of the plan.",
    ),
    "years_lasted": Term(
        "Years lasted",
        "Years of withdrawals paid in full before the money ran out, or the whole withdrawal period if it "
        "never did.",
    ),
    "retire_value": Term(
        "Value at first withdrawal",
        "Portfolio value on the day the withdrawals began, before the first one was taken.",
    ),
    "lowest_value": Term(
        "Lowest value",
        "Lowest value on a monthly withdrawal date from the first withdrawal on. 0 if the money ran out.",
    ),
    "total_withdrawn": Term(
        "Total withdrawn",
        "Everything the plan paid out to you over the withdrawal years.",
    ),
    "depleted_at": Term(
        "Ran out",
        "The month the money ran out: that month's withdrawal took whatever was left. A dash means it lasted.",
    ),
    "final_after_tax": Term(
        "After-tax final value",
        "What's left if you sell everything at the end and pay the tax due on the gains.",
    ),
    "multiple_after_tax": Term(
        "After-tax ÷ contributed",
        "Money multiple after taxes: the after-tax final value divided by everything you put in.",
    ),
    "irr_after_tax": Term(
        "After-tax IRR",
        "Your annual return, counting when each dollar went in, after all taxes including the one for selling "
        "everything at the end.",
    ),
    "taxes_paid": Term(
        "Taxes paid",
        "Tax paid during the run, on dividends and on gains realized by selling. The tax for selling everything "
        "at the end isn't included.",
    ),
    "final_tax": Term(
        "Tax to cash out",
        "Tax due if you sell everything at the end: on the remaining gains, plus the last year's realized gains, "
        "less any losses carried forward. Gains on shares bought in the last year pay the short-term rate.",
    ),
    "tax_drag": Term(
        "Tax drag",
        "Annual return (IRR) lost to taxes: the same run with no tax, minus the after-tax IRR. Includes the tax "
        "for selling everything at the end.",
    ),
    "reach_target": Term(
        "Reaches the target",
        "Share of resampled paths whose final value is at least your target (after tax in a taxable account).",
    ),
    "end_below": Term(
        "Ends below what you put in",
        "Share of resampled paths whose final value is less than everything you contributed (after tax in a "
        "taxable account).",
    ),
    "vs_month_end": Term(
        "vs. month-end",
        "Final value compared with the same plan contributing at each month-end instead. The run also starts "
        "and ends on a different day, so part of the gap is just the market's moves in those weeks.",
    ),
    "vs_monthly": Term(
        "vs. monthly",
        "Final value compared with the same plan putting in each month's money all at once, on the monthly check day.",
    ),
    "head_start": Term(
        "From the head start",
        "The part of the gap you'd expect just because the money goes in sooner (about half a month on average for "
        "weekly and daily), at the run's own yearly return. The rest is which days' prices it happened to buy at, "
        "and a rebalancing rule selling in a different month.",
    ),
}

TERMS: dict[str, Term] = {
    "effective_leverage": Term(
        "Effective leverage",
        "Sum of each fund's weight times its leverage. 15% in a 3× fund plus 85% unlevered is 1.30×. "
        "Inverse funds count negative, so this is net exposure and can fall below 1× or below 0×.",
    ),
    "gross_exposure": Term(
        "Gross exposure",
        "Sum of each fund's weight times the size of its leverage, ignoring direction. 80% in an "
        "S&P 500 fund plus 20% in a −1× inverse fund is 0.60× net but 1.00× gross. Same as effective "
        "leverage when no fund is inverse.",
    ),
    "inverse_fund": Term(
        "Inverse fund",
        "A fund that aims to return a negative multiple (−1× or −3×) of an index each day, so it rises when "
        "the index falls. You hold it like any other fund: it can lose at most what you put in.",
    ),
    "daily_reset": Term(
        "Daily-reset decay",
        "Leveraged and inverse funds reset their leverage every day, so over longer periods they don't "
        "return the stated multiple of the index. In choppy markets the compounding works against them: "
        "an index that goes +10% then −10% ends down 1%, while a 3× fund ends down 9%.",
    ),
    "window": Term(
        "Rolling window",
        "One run of your plan for a fixed number of years. A window starts in every month with "
        "enough data (on its contribution day), so neighbouring windows share most of their history.",
    ),
    "percentiles": Term(
        "p5 … p95",
        "Percentiles across windows (or resampled paths). p50 is the median one; p5 is the 5% mark from the bottom.",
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
        "Extra yearly cost of the fund's leverage on top of the 3-month T-bill rate, charged on |1 − L| of "
        "the fund (2× for a 3× fund, 4× for a −3× inverse fund). Calibrated per fund against its real history.",
    ),
    "borrow_fallback": Term(
        "Fallback borrow rate",
        "T-bill rate used for dates no FRED series covers (before 1934). Daily DTB3 starts in 1954; monthly "
        "TB3MS fills 1934–1953.",
    ),
    "bid_ask_spread": Term(
        "Bid/ask spread",
        "The gap between the price buyers pay (ask) and the price sellers get (bid). Trading at the ask or bid "
        "instead of the midpoint costs half the spread on every dollar traded. Shown in basis points: "
        "1 bp = 0.01%.",
    ),
    "trading_costs": Term(
        "Trading costs",
        "Half the bid/ask spread plus any commission, paid on every dollar bought or sold. Each rule picks its "
        "trades as if trading were free; the costs then come out of the sale proceeds and shrink the purchases, "
        "so they lower the portfolio's value rather than adding to what you put in.",
    ),
    "commission": Term(
        "Commission",
        "A broker fee per dollar traded, in basis points (1 bp = 0.01%). Most US brokers charge 0 for ETFs.",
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
    "withdrawals": Term(
        "Withdrawals",
        "After the contribution years, the plan pays you an amount every month, on the contribution day, "
        "instead of taking one in. Contributions stop when withdrawals begin, and each rebalancing rule decides "
        "which funds to sell.",
    ),
    "fixed_rate": Term(
        "Fixed, raised with inflation (the \"4% rule\")",
        "The first year's withdrawals are the rate times the value when withdrawals begin, paid monthly. On "
        "each anniversary the amount is raised by that year's inflation (CPI), whatever the market did.",
    ),
    "percent_of_value": Term(
        "Percent of value",
        "Each year's withdrawals are the rate times the value on that anniversary, paid in 12 equal monthly "
        "parts. Payments shrink after a bad year, so the money only runs out if the portfolio loses nearly "
        "everything within a single year.",
    ),
    "contribution_day": Term(
        "Contribution day",
        "When in each month the plan acts: the market's moves since last time, then the contribution (or "
        "withdrawal), then any rebalancing. Month-end is the month's last trading day. Day N is the first "
        "trading day on or after the Nth, so a weekend or holiday pushes it a little later (a day-28 "
        "February step can land on 1 or 2 March). Either way there are 12 a year.",
    ),
    "frequency": Term(
        "How often",
        "The monthly amount is split evenly over that month's contribution days, so every choice puts in the same "
        "total. Twice a month adds a day about half a month before the monthly one, weekly uses each week's last "
        "trading day, and daily uses every trading day. The money arrives in the days leading up to each monthly "
        "check, as if invested as you earn it. New money is only placed, never a reason to sell: rebalancing "
        "checks, withdrawals and tax bills stay monthly. Trading costs are per dollar, so more frequent "
        "contributions cost no more here; a broker with a fixed fee per order would charge more.",
    ),
    "check_day": Term(
        "Monthly check day",
        "Contributions arrive more than once a month, but rebalancing checks, withdrawals and tax bills still "
        "happen once, on this day. Month-end is the month's last trading day. Day N is the first trading day on or "
        "after the Nth.",
    ),
    "account": Term(
        "Taxable vs. tax-deferred",
        "A tax-deferred account (like a 401(k) or IRA) pays no tax on dividends or sales while the money stays "
        "in. A taxable account pays tax on dividends as they arrive and on gains each time something is sold, so "
        "rules that sell cost more there. Income tax on taking money out of a 401(k) isn't modelled.",
    ),
    "cost_basis": Term(
        "Cost basis",
        "What you paid for the shares you still hold, reinvested dividends included. Selling is taxed only on "
        "the amount above it. The average cost of all your shares of a fund is used.",
    ),
    "realized_gain": Term(
        "Realized gain",
        "Profit locked in by selling: what the sale brought in minus those shares' cost basis. Tax on a year's "
        "realized gains is paid on the next anniversary of the start date. A net loss is carried forward to "
        "cancel later gains.",
    ),
    "short_term_gain": Term(
        "Short-term gain",
        "A gain on shares held less than a year, taxed like income instead of at the lower long-term rate. The "
        "oldest shares count as sold first, so after the first year or two most sales are long-term.",
    ),
    "ordinary_income": Term(
        "Ordinary income",
        "Income taxed at your regular bracket instead of the lower dividend rate. Bond interest is all ordinary "
        "income; most dividends of US stock funds aren't.",
    ),
    "interest_history": Term(
        "Actual bond interest",
        "Bond funds paid far more in the past (7–9% a year around 1990) than now. On: each month is taxed on what "
        "the fund, or its older mutual-fund version, really paid. Off: the constant yield in the table.",
    ),
    "tax_drag": Term(
        "Tax drag",
        "The annual return (IRR) taxes cost you, compared with the same plan in an account that pays no tax.",
    ),
    "dividend_yield": Term(
        "Dividend yield",
        "Dividends a fund pays in a year as a share of its price. In a taxable account they are taxed every year "
        "even if you never sell.",
    ),
    "resampled_path": Term(
        "Resampled path",
        "One possible future, made by replaying random stretches of past months back to back. Every fund, and "
        "inflation, uses the same month at the same time, so they still move together as they did.",
    ),
    "block_length": Term(
        "Average stretch (months)",
        "How many months in a row are replayed before jumping to another random month, on average. Longer "
        "stretches keep more of how real markets crash and recover; 1 shuffles every month independently.",
    ),
    "history_from": Term(
        "Use history from",
        "Only months from this year on are replayed. Portfolios whose funds start later use what they have. A "
        "later year gives every portfolio the same months, but fewer of them.",
    ),
    "returns_mode": Term(
        "Returns",
        "**As in history** replays past months as they were, so each fund's average return is its past average. "
        "**My assumptions** moves every month up or down by a small constant so the average matches a return you set. "
        "Crashes, volatility and the way funds move together stay as they were.",
    ),
    "assumed_return": Term(
        "Assumed return",
        "A compound return a year in actual dollars, before inflation, costs and taxes. Every fund takes its "
        "group's number. Leveraged and inverse funds can't be set: they follow from the fund they track and the "
        "T-bill rate, so a 3× fund moves about three times as far.",
    ),
    "assumed_tbills": Term(
        "T-bill rate",
        "What leveraged funds pay to borrow, and inverse funds earn on their cash. It only matters if you hold one.",
    ),
    "assumed_inflation": Term(
        "Assumed inflation",
        "Used for real (start-date) dollars and to raise fixed withdrawals. It doesn't change the returns above, "
        "which are in actual dollars.",
    ),
    "fan_chart": Term(
        "Fan chart",
        "The spread of portfolio values across all resampled paths, month by month. The shaded bands hold the "
        "middle 90% and 50% of paths. No single path follows the edge of a band.",
    ),
    "target_value": Term(
        "Target",
        "An amount to aim for at the end of the plan, in the dollars chosen in Your plan (nominal or start-date).",
    ),
    "seed": Term(
        "Random seed",
        "The same seed always draws the same paths, so results only change when you change something. Try "
        "another to see how much is luck of the draw.",
    ),
    "depleted": Term(
        "Ran out",
        "A withdrawal was more than what was left, so it took everything. From then on the value is 0 and "
        "nothing more is paid.",
    ),
}

WITHDRAW_STRATEGY_LABELS = {"fixed_rate": "Fixed, raised with inflation", "percent_of_value": "Percent of value"}

ACCOUNT_LABELS = {"tax_deferred": "Tax-deferred", "taxable": "Taxable"}

DOLLAR_METRICS = {"final_value", "contributed", "costs_paid", "retire_value", "lowest_value",
                  "total_withdrawn", "taxes_paid", "final_tax", "final_after_tax"}  # amounts whose unit changes with the dollar mode
RATE_METRICS = {"irr", "twr_cagr", "irr_after_tax"}  # rates that become real rates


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
        elif key == "contributed":
            help_text = base.help + (" Read as start-date dollars: in actual dollars each contribution "
                                     "rises with inflation." if real else "")
        elif key in {"retire_value", "lowest_value", "total_withdrawn", "final_after_tax"}:
            help_text = base.help + (" In start-date dollars." if real else " In nominal dollars.")
        elif key in {"taxes_paid", "final_tax"}:
            help_text = base.help + (" In start-date dollars; gains are still taxed in actual dollars, so inflation "
                                     "counts as gain." if real else "")
        else:
            help_text = base.help + (" Each cost is counted in start-date dollars." if real else "")
        return Term(label, help_text)
    if key in RATE_METRICS and real:
        return Term(f"Real {base.label}", base.help.rstrip(".") + ", after inflation.")
    if key in {"multiple", "multiple_after_tax"} and real:
        return Term(base.label, base.help + " Both are in start-date dollars, so 1× means you only kept pace "
                                            "with inflation.")
    return base

def withdraw_phrase(strategy: str, rate: float, years: int) -> str:
    """'4% a year, raised with inflation, for 30 years' / '4% of the value each year for 30 years'."""
    if strategy == "fixed_rate":
        return f"{rate:.4g}% of the starting value a year, raised with inflation, for {years} years"
    return f"{rate:.4g}% of the value each year for {years} years"


FREQUENCY_LABELS = {"monthly": "Monthly", "semi_monthly": "Twice a month", "weekly": "Weekly", "daily": "Daily"}


def frequency_size(frequency: str, monthly: float) -> str:
    """Rough size of each contribution: 'About $23 a week' ('' for monthly)."""
    per_year, unit = {"semi_monthly": (24, "twice a month"), "weekly": (52, "a week"),
                      "daily": (252, "every trading day")}.get(frequency, (12, ""))
    each = monthly * 12 / per_year
    amount = f"${each:,.0f}" if each >= 10 else f"${each:,.2f}"
    return f"About {amount} {unit}" if unit else ""


def frequency_phrase(frequency: str, day: int | None) -> str:
    """When contributions go in, in running text: 'weekly, on each week's last trading day'."""
    return {"monthly": contribution_day_phrase(day),
            "semi_monthly": "twice a month",
            "weekly": "weekly, on each week's last trading day",
            "daily": "every trading day"}[frequency]


def frequency_hint(frequency: str, day: int | None) -> str:
    """Which days a schedule uses, for the comparison table."""
    if frequency == "monthly":
        return contribution_day_hint(day)
    if frequency == "semi_monthly":
        other = (contribution_day_label(15) if day is None else "Month-end" if day in (14, 15)
                 else contribution_day_label(day + 15 if day <= 13 else day - 15))
        return f"{contribution_day_label(day)} and {other[0].lower() + other[1:]}"
    return "Each week's last trading day" if frequency == "weekly" else "Every trading day"


def contribution_day_label(day: int | None) -> str:
    """'Month-end' / 'Day 15'."""
    return "Month-end" if day is None else f"Day {day}"


def ordinal(n: int) -> str:
    """1st, 2nd, 3rd, 11th, 22nd."""
    suffix = "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def contribution_day_phrase(day: int | None) -> str:
    """'at each month-end' / 'on the first trading day on or after the 15th of each month'."""
    if day is None:
        return "at each month-end"
    return f"on the first trading day on or after the {ordinal(day)} of each month"


def contribution_day_hint(day: int | None) -> str:
    """'The month's last trading day' / 'First trading day on or after the 15th'."""
    return "The month's last trading day" if day is None else f"First trading day on or after the {ordinal(day)}"


RULE_NAMES = {"none": "None", "calendar": "Calendar", "band": "Band", "buy_only": "Buy-only", "hybrid": "Hybrid"}

WITHDRAW_HINTS = {
    "none": "Each withdrawal is sold pro rata to what you hold, so the mix keeps drifting.",
    "calendar": "Withdrawals are sold pro rata; on each due date the whole portfolio is reset to target.",
    "band": "Withdrawals are sold pro rata; once a fund drifts out of its band, everything is reset to target.",
    "buy_only": "Never buys: each withdrawal is sold from the most overweight funds first.",
    "hybrid": "Funds above k × target are sold back to target first; the rest comes from the most overweight funds.",
}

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
