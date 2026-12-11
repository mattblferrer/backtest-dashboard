"""Plain-language help text: every term the UI labels has an explanation."""
import pytest

from bt import charts, glossary
from bt.config import load_settings
from bt.rules import Band, BuyOnly, Calendar, Hybrid, NoRebalance


def test_every_formatted_metric_has_help():
    for key in charts.FORMATTERS:
        term = glossary.METRICS[key]
        assert term.label and len(term.help) > 20, key


def test_terms_have_help():
    for key, term in glossary.TERMS.items():
        assert term.label and term.help.endswith("."), key


@pytest.mark.parametrize(
    "rule,fragment",
    [
        (NoRebalance(), "Never rebalance"),
        (Calendar("quarterly"), "every quarter"),
        (Calendar("yearly"), "anniversary"),
        (Band(0.05), "±5 points"),
        (Band(None, 0.25), "±25% of its target"),
        (Band(0.05, 0.25), "±5 points or ±25% of its target"),
        (BuyOnly(), "Never sell"),
        (Hybrid(1.25), "1.25× its target"),
    ],
)
def test_rule_hints_follow_parameters(rule, fragment):
    assert fragment in glossary.rule_hint_from_name(repr(rule))


def test_rule_names_cover_rule_kinds():
    assert list(glossary.RULE_NAMES) == charts.RULE_KINDS


def test_unknown_rule_raises():
    with pytest.raises(ValueError):
        glossary.rule_hint_from_name("momentum")


def test_every_fund_has_a_plain_label():
    for fund, spec in load_settings()["funds"].items():
        assert spec.get("label"), fund


def test_cost_terms_and_labels():
    for key in ["bid_ask_spread", "trading_costs", "commission"]:
        assert key in glossary.TERMS
    assert glossary.METRICS["turnover"].label == "Turnover"
    assert glossary.metric("costs_paid", real=True).label == "Costs paid (start-date $)"
    assert "start-date dollars" in glossary.metric("costs_paid", real=True).help
    assert "inflation" in glossary.metric("contributed", real=True).help


def test_withdrawal_terms_and_labels():
    for key in ["withdrawals", "fixed_rate", "percent_of_value", "depleted"]:
        assert key in glossary.TERMS
    for key in ["success", "years_lasted", "retire_value", "lowest_value", "total_withdrawn", "depleted_at"]:
        assert key in glossary.METRICS and key in charts.FORMATTERS
    assert glossary.metric("total_withdrawn", real=True).label == "Total withdrawn (start-date $)"
    assert "start-date dollars" in glossary.metric("lowest_value", real=True).help
    assert glossary.metric("success", real=True) == glossary.METRICS["success"]
    assert glossary.withdraw_phrase("fixed_rate", 4.0, 30) == (
        "4% of the starting value a year, raised with inflation, for 30 years")
    assert glossary.withdraw_phrase("percent_of_value", 3.5, 25) == "3.5% of the value each year for 25 years"
    assert set(glossary.WITHDRAW_HINTS) == set(glossary.RULE_NAMES)
    assert set(glossary.WITHDRAW_STRATEGY_LABELS) == {"fixed_rate", "percent_of_value"}


def test_montecarlo_terms_and_labels():
    for key in ["resampled_path", "block_length", "history_from", "fan_chart", "target_value", "seed"]:
        assert key in glossary.TERMS
    for key in ["reach_target", "end_below"]:
        assert key in glossary.METRICS and key in charts.FORMATTERS
    assert "resampled paths" in glossary.METRICS["success"].help


def test_tax_terms_and_labels():
    for key in ["account", "cost_basis", "realized_gain", "tax_drag", "dividend_yield", "short_term_gain",
                "ordinary_income", "interest_history"]:
        assert key in glossary.TERMS
    for key in ["final_after_tax", "multiple_after_tax", "irr_after_tax", "taxes_paid", "final_tax", "tax_drag"]:
        assert key in glossary.METRICS and key in charts.FORMATTERS
    assert glossary.metric("final_after_tax", real=True).label == "After-tax final value (start-date $)"
    assert "start-date dollars" in glossary.metric("final_after_tax", real=True).help
    assert "actual dollars" in glossary.metric("taxes_paid", real=True).help  # nominal gains are taxed (D28)
    assert glossary.metric("irr_after_tax", real=True).label == "Real After-tax IRR"
    assert "inflation" in glossary.metric("multiple_after_tax", real=True).help
    assert set(glossary.ACCOUNT_LABELS) == {"tax_deferred", "taxable"}
