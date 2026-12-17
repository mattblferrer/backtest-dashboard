"""Offline tests for chart builders and labels (figures build, colors are stable)."""
import numpy as np
import pandas as pd
import pytest

from bt import charts
from bt.engine import ContributionSchedule, daily_path, run_single
from bt.rolling import run_rolling
from bt.rules import Band, BuyOnly, Calendar, Hybrid, NoRebalance, make_rule, parse_rule_name

SCHED = ContributionSchedule(1_000, 100, 10)
PORTS = {"two": {"AAA": 60, "BBB": 40}, "lev": {"AAA": 50, "BBB": 30, "DDD": 20}}
ORDER = list(PORTS)


@pytest.mark.parametrize(
    "name,label",
    [
        ("none", "No rebalancing"),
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


def test_rule_names_parse_back_to_the_same_rule():
    rules = [NoRebalance(), Calendar("quarterly"), Band(0.05), Band(None, 0.25), Band(0.05, 0.25), BuyOnly(), Hybrid(1.25)]
    for rule in rules:
        kind, settings = parse_rule_name(repr(rule))
        assert kind in charts.RULE_KINDS and repr(make_rule(kind, **settings)) == repr(rule)


def test_colors_follow_entity_not_selection():
    assert charts.rule_color("hybrid_k1.5") == charts.rule_color("hybrid_k2") == charts.SERIES[4]
    assert charts.rule_color("buy_only") == charts.SERIES[3]  # not confused with "band"
    assert charts.slot_color("b", ["a", "b"]) == charts.SERIES[1]


def test_leverage_charts_do_not_zoom_in_on_rounding_noise():
    idx = pd.date_range("2000-01-31", periods=4, freq="ME")
    noise = np.array([3.0, np.nextafter(3.0, 4), np.nextafter(3.0, 2), np.nan])  # every fund is 3x
    flat = charts.leverage_chart({"none": pd.DataFrame({"effective_leverage": noise}, idx)}, 3.0)
    assert flat.layout.yaxis.range == pytest.approx((2.5, 3.5))
    box = charts.peak_leverage_box(pd.DataFrame(dict(variant="v", rule="none", peak_leverage=noise)), "v")
    assert box.layout.yaxis.range == pytest.approx((2.5, 3.5))
    moving = charts.leverage_chart({"none": pd.DataFrame({"effective_leverage": [1.3, 1.5, 2.2, 1.9]}, idx)}, 1.3)
    assert moving.layout.yaxis.range is None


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
    # one value line per rule + the contributions line, colored by rule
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


def _contrast(a: str, b: str) -> float:
    def lum(h):
        c = [int(h.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        c = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    hi, lo = sorted([lum(a), lum(b)], reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("surface", ["#F6F9F9", "#10242C"])  # chart surfaces: paper (light), blueprint (dark)
def test_palette_is_legible_on_light_and_dark_surfaces(surface):
    for color in charts.SERIES + [charts.NEUTRAL]:
        assert _contrast(color, surface) >= 3.0, (color, surface)  # WCAG non-text minimum


def test_results_table_html_escapes_and_explains():
    rows = [dict(name="<b>None</b>", hint="Never rebalance.", color=charts.SERIES[0], final_value=1_009_167.0,
                 multiple=2.82, irr=0.111, max_drawdown=-0.87)]
    html = charts.results_table_html(rows, ["final_value", "multiple", "irr", "max_drawdown"])
    assert "&lt;b&gt;None&lt;/b&gt;" in html and "<b>None" not in html
    assert "$1.01M" in html and "2.82×" in html and "11.1%" in html
    assert 'class="ep-num ep-loss">-87%' in html
    assert 'data-tip="Your annual return, counting when each dollar went in (money-weighted)."' in html
    assert html.count('tabindex="0"') == 4  # every column term is keyboard-focusable


def test_mix_bar_html_uses_fixed_fund_colors():
    order = ["VOO", "QQQ", "TQQQ"]
    html = charts.mix_bar_html({"TQQQ": 15, "VOO": 85}, order, {"VOO": "S&P 500", "TQQQ": "3× Nasdaq"})
    assert f"background:{charts.SERIES[2]}" in html  # TQQQ keeps its slot, whatever the mix order
    assert 'aria-label="TQQQ 15%, VOO 85%"' in html
    assert "flex:85.000000" in html


def test_withdrawal_figures_build(market):
    from bt.rolling import success_by_rate, value_paths

    sched = ContributionSchedule(10_000, 200, 0, withdraw_years=2, withdraw_strategy="percent_of_value",
                                 withdraw_rate=0.3)
    rules = [NoRebalance(), BuyOnly()]
    sweep = success_by_rate(market, PORTS, rules, 3, sched, [0.1, 0.3, 0.6])
    fig = charts.success_rate_chart(sweep, ORDER, plan_rate=0.3)
    assert len(fig.data) == len(PORTS) * len(rules)
    assert sum(t.showlegend for t in fig.data) == len(rules)  # one legend entry per rule
    assert [a.text for a in fig.layout.annotations] == ORDER  # one panel per portfolio, in portfolio order

    _, res = value_paths(market, PORTS["lev"], BuyOnly(), 3, sched)
    res.value[0, 20:] = 0.0  # pretend one window ran out
    res.depleted_step[0] = 20
    for log in [True, False]:
        f = charts.value_paths_chart(res.value, res.depleted, res.withdraw_start, "buy_only", log=log)
        names = [t.name for t in f.data]
        assert names[0].startswith("Lasted (") and names[1] == "Ran out (1)" and names[-1].startswith("Median")
        assert f.data[-1].line.color == charts.rule_color("buy_only")
    assert len(f.layout.shapes) == 1  # withdrawals begin after a year of contributions

    one = run_single(market, PORTS["lev"], "2004-01-31", 3, sched, BuyOnly())
    v = charts.value_chart({"buy_only": one.frame()}, log=True, withdraw_start=one.dates[one.withdraw_start])
    assert len(v.layout.shapes) == 1 and v.layout.annotations[0].text == "withdrawals begin"


def test_fan_chart():
    cols = ["p5", "p25", "p50", "p75", "p95"]
    fan = pd.DataFrame(np.outer(np.linspace(1, 3, 25), [500, 800, 1000, 1500, 4000.0]), columns=cols)
    fan["contributed"] = 1_000.0
    fan.loc[20:, "p5"] = 0.0  # the unluckiest paths ran out
    for log in [True, False]:
        f = charts.fan_chart(fan, "mix", charts.SERIES[3], log=log, withdraw_start=12)
        assert [t.name for t in f.data if t.showlegend is not False] == [
            "Middle 90% of paths", "Middle 50% of paths", "Contributed", "Median"]
        median = f.data[-1]
        assert median.line.color == charts.SERIES[3]
        order = [median.hovertemplate.index(w) for w in ("95th", "75th", "Median", "25th", "5th percentile: $%{customdata[4]")]
        assert order == sorted(order)  # highest first
        assert np.asarray(median.customdata)[-1, 4] == 0.0  # the hover keeps the real value
        assert len(f.layout.shapes) == 1 and f.layout.xaxis.range == (0, 2.0)
    f = charts.fan_chart(fan, "mix", charts.SERIES[3], log=True)
    assert min(min(t.y) for t in f.data) == 250.0  # nothing at 0 on a log axis: half the lowest value, the bottom edge
    assert 10 ** f.layout.yaxis.range[0] == pytest.approx(250, rel=0.1)
    fan.loc[10:, "p5"] = 1e-3
    f = charts.fan_chart(fan, "mix", charts.SERIES[3], log=True)
    assert min(min(t.y) for t in f.data) == 10.0  # never below 1% of the first contribution
    fan.loc[10:, "p5"] = 0.0
    assert min(min(t.y) for t in charts.fan_chart(fan, "mix", charts.SERIES[3], log=False).data) == 0.0


def test_chances_never_round_to_certainty():
    assert [charts.fmt_chance(x) for x in (0.0, 0.001, 0.426, 0.999, 1.0, float("nan"))] == [
        "0%", "<1%", "43%", ">99%", "100%", "-"]


def test_outcome_charts_can_show_after_tax_multiples():
    df = pd.DataFrame({"variant": ["a", "a"], "rule": ["none", "buy_only"], "multiple": [2.0, 3.0],
                       "multiple_after_tax": [1.8, 2.5]})
    box = charts.multiple_box(df, ["a"], metric_key="multiple_after_tax")
    assert [float(t.y.iloc[0] if hasattr(t.y, "iloc") else t.y[0]) for t in box.data] == [1.8, 2.5]
    assert "After-tax final value" in box.layout.title.text
    sc = charts.median_vs_p5_scatter(df, ["a"], "multiple_after_tax")
    assert "after-tax final value ÷ contributed" in sc.layout.xaxis.title.text
    assert "final value ÷ contributed" in charts.median_vs_p5_scatter(df, ["a"]).layout.xaxis.title.text


def test_phone_layout_keeps_the_legend_off_the_title():
    rows = [{"variant": v, "rule": r, "multiple": m} for v in "ab" for r, m in (("none", 2.0), ("buy_only", 3.0))]
    df = pd.DataFrame(rows)
    fig = charts.for_phone(charts.median_vs_p5_scatter(df, ["a", "b"]))
    assert "<br>" in fig.layout.title.text and fig.layout.title.yanchor == "top"
    assert (fig.layout.legend.y, fig.layout.legend.yanchor) == (0, "bottom")
    assert not [t for t in fig.data if t.legend == "legend2" and t.showlegend is not False]
    assert fig.layout.height > charts.median_vs_p5_scatter(df, ["a", "b"]).layout.height
