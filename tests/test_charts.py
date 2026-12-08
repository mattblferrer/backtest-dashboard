"""Offline tests for chart builders and labels (figures build, colors are stable)."""
import numpy as np
import pytest

from bt import charts
from bt.engine import ContributionSchedule, daily_path, run_single
from bt.rolling import run_rolling
from bt.rules import Band, BuyOnly, Calendar, Hybrid, NoRebalance

SCHED = ContributionSchedule(1_000, 100, 10)
PORTS = {"two": {"AAA": 60, "BBB": 40}, "lev": {"AAA": 50, "BBB": 30, "DDD": 20}}
ORDER = list(PORTS)


@pytest.mark.parametrize(
    "name,label",
    [
        ("none", "None"),
        ("calendar_yearly", "Calendar (yearly)"),
        ("band_abs0.05", "Band (±5pp)"),
        ("band_abs0.05_rel0.25", "Band (±5pp, ±25% of target)"),
        ("buy_only", "Buy-only"),
        ("hybrid_k1.5", "Hybrid (k=1.5)"),
        (charts.ANY_RULE, "Any rule (single fund)"),
    ],
)
def test_rule_labels(name, label):
    assert charts.rule_label(name) == label


def test_rule_labels_match_rule_reprs():
    for rule in [NoRebalance(), Calendar("quarterly"), Band(0.05), BuyOnly(), Hybrid(1.25)]:
        assert charts.rule_kind(repr(rule)) in charts.RULE_KINDS


def test_colors_follow_entity_not_selection():
    assert charts.rule_color("hybrid_k1.5") == charts.rule_color("hybrid_k2") == charts.SERIES[4]
    assert charts.rule_color("buy_only") == charts.SERIES[3]  # not confused with "band"
    assert charts.slot_color("b", ["a", "b"]) == charts.SERIES[1]


def test_log_ticks_are_1_2_5():
    vals, text = charts.log_ticks(30_000, 1_200_000, charts._money_tick)
    assert vals == [50_000, 100_000, 200_000, 500_000, 1_000_000]
    assert text == ["$50k", "$100k", "$200k", "$500k", "$1M"]
    vals, _ = charts.log_ticks(0.05, 2000, str)  # long range -> decades only
    assert vals == [0.1, 1, 10, 100, 1000]


def test_money_format():
    assert charts.fmt_money(1_234_567) == "$1.23M"
    assert charts.fmt_money(950) == "$950"
    assert charts.fmt_money(float("nan")) == "-"


def test_all_figures_build(market):
    rules = [NoRebalance(), Calendar("yearly"), BuyOnly(), Hybrid(1.5)]
    frames, paths = {}, {}
    for r in rules:
        res = run_single(market, PORTS["lev"], "2004-01-31", 4, SCHED, r)
        frames[repr(r)], paths[repr(r)] = res.frame(), daily_path(market, res)
    results = run_rolling(market, PORTS, rules, 3, SCHED)
    figs = [
        charts.value_chart(frames, log=True),
        charts.value_chart(frames, log=False),
        charts.drawdown_chart(paths),
        charts.weights_area(frames["buy_only"], ["AAA", "BBB", "DDD"], ["AAA", "BBB", "DDD"], "buy_only"),
        charts.leverage_chart(frames, 1.4),
        charts.fund_weight_chart(frames, "DDD", 0.2),
        charts.multiple_box(results, ORDER),
        charts.median_vs_p5_scatter(results, ORDER),
        charts.peak_leverage_box(results, "lev"),
    ]
    for f in figs:
        assert f.to_dict()["data"], f.layout.title.text
    # one value line per rule + the contributions line, coloured by rule
    v = figs[0]
    assert len(v.data) == len(rules) + 1
    assert [t.line.color for t in v.data[:-1]] == [charts.rule_color(repr(r)) for r in rules]
    # scatter: one trace per rule + a symbol-legend entry per portfolio
    assert len(figs[7].data) == len(rules) + len(PORTS)


def test_spliced_chart_marks_boundaries(synthetic_prices):
    from bt.data import price_to_returns, splice

    real = synthetic_prices["AAA"]["2006-01-02":]
    s = splice("FUND", [("REAL", price_to_returns(real)), ("P1", price_to_returns(synthetic_prices["BBB"]))], real)
    fig = charts.spliced_chart(s)
    assert [t.name for t in fig.data] == ["P1 (proxy)", "REAL"]
    assert len(fig.layout.shapes) == 1 and len(fig.layout.annotations) == 1
    assert np.isclose(fig.data[1].y[-1], real.iloc[-1])
