"""Leveraged ETF simulation and validation against the real fund.

Daily simulated return:
    r = L * r_index - expense_ratio / 252 - (L - 1) * (borrow_rate + borrow_spread) / 252

`borrow_rate` is a daily-aligned annual rate (FRED DTB3 by default), falling back
to a config constant where the series has no data.
"""
from __future__ import annotations

import argparse
import logging
from dataclasses import dataclass

import numpy as np
import pandas as pd

from bt.config import cache_dir, load_settings
from bt.data import TRADING_DAYS, load_borrow_rate, load_yahoo, price_to_returns, source_returns

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------
def align_rate(rate: pd.Series | float, index: pd.DatetimeIndex, fallback: float = 0.0) -> pd.Series:
    """Align an annual rate to `index`: forward-fill the latest known value, fallback where none exists yet."""
    if np.isscalar(rate):
        return pd.Series(float(rate), index=index)
    rate = rate.dropna()
    aligned = rate.reindex(rate.index.union(index)).ffill().reindex(index)
    return aligned.fillna(fallback)


def simulate_letf(
    index_returns: pd.Series,
    leverage: float,
    expense_ratio: float = 0.0,
    borrow_rate: pd.Series | float = 0.0,
    borrow_spread: float = 0.0,
    fallback_rate: float = 0.0,
) -> pd.Series:
    """Daily returns of a daily-rebalanced leveraged fund on `index_returns`."""
    r = index_returns.dropna().astype(float)
    b = align_rate(borrow_rate, r.index, fallback_rate)
    out = leverage * r - expense_ratio / TRADING_DAYS - (leverage - 1.0) * (b + borrow_spread) / TRADING_DAYS
    return out.rename(f"{leverage:g}x {r.name}" if r.name else None)


def simulate_fund(
    fund: str,
    settings: dict | None = None,
    refresh: bool = False,
    *,
    expense_ratio: float | None = None,
    borrow_spread: float | None = None,
    include_dividends: bool | None = None,
) -> pd.Series:
    """Simulated daily returns for a fund defined under `letf` in settings.yaml (overrides optional)."""
    settings = settings or load_settings()
    spec = settings["letf"][fund]
    rate_cfg = settings["letf"]["borrow_rate"]
    divs = spec.get("underlying_dividends", True) if include_dividends is None else include_dividends
    idx = source_returns(spec["underlying"], settings, refresh, include_dividends=divs)
    return simulate_letf(
        idx,
        leverage=spec["leverage"],
        expense_ratio=spec["expense_ratio"] if expense_ratio is None else expense_ratio,
        borrow_rate=load_borrow_rate(settings, refresh),
        borrow_spread=spec.get("borrow_spread", 0.0) if borrow_spread is None else borrow_spread,
        fallback_rate=rate_cfg["fallback"],
    ).rename(f"{fund}_SIM")


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
@dataclass
class TrackingReport:
    start: pd.Timestamp
    end: pd.Timestamp
    years: float
    sim_cagr: float
    actual_cagr: float
    tracking_difference: float  # sim CAGR - actual CAGR (annualized)
    tracking_error: float  # stdev of daily return differences * sqrt(252)
    gap_1y_min: float  # worst rolling 1-year (sim - actual) compounded return gap
    gap_1y_max: float
    sim_level: pd.Series  # growth of $1 on common dates
    actual_level: pd.Series

    def summary(self) -> str:
        return (
            f"{self.start.date()} -> {self.end.date()} ({self.years:.1f} yrs)\n"
            f"  simulated CAGR      {self.sim_cagr:8.2%}\n"
            f"  actual CAGR         {self.actual_cagr:8.2%}\n"
            f"  tracking difference {self.tracking_difference:+8.2%} / yr  (sim - actual)\n"
            f"  tracking error      {self.tracking_error:8.2%} / yr\n"
            f"  rolling 1y gap      {self.gap_1y_min:+.2%} .. {self.gap_1y_max:+.2%}"
        )


def tracking_report(sim_returns: pd.Series, actual_returns: pd.Series) -> TrackingReport:
    """Compare two daily return series over their common date range."""
    sim_lv = (1.0 + sim_returns.dropna()).cumprod()
    act_lv = (1.0 + actual_returns.dropna()).cumprod()
    start = max(sim_lv.index[0], act_lv.index[0])
    end = min(sim_lv.index[-1], act_lv.index[-1])
    common = sim_lv.index.intersection(act_lv.index)
    common = common[(common >= start) & (common <= end)]
    if len(common) < 2:
        raise ValueError("not enough overlapping dates")
    # Levels on common dates (handles a date missing from one side without mis-compounding).
    sim_lv = sim_lv.reindex(common)
    act_lv = act_lv.reindex(common)
    sim_lv, act_lv = sim_lv / sim_lv.iloc[0], act_lv / act_lv.iloc[0]

    years = (common[-1] - common[0]).days / 365.25
    sim_cagr = sim_lv.iloc[-1] ** (1 / years) - 1
    act_cagr = act_lv.iloc[-1] ** (1 / years) - 1
    diff = sim_lv.pct_change().iloc[1:] - act_lv.pct_change().iloc[1:]
    gap = (sim_lv / sim_lv.shift(TRADING_DAYS) - act_lv / act_lv.shift(TRADING_DAYS)).dropna()
    return TrackingReport(
        start=common[0],
        end=common[-1],
        years=years,
        sim_cagr=float(sim_cagr),
        actual_cagr=float(act_cagr),
        tracking_difference=float(sim_cagr - act_cagr),
        tracking_error=float(diff.std() * np.sqrt(TRADING_DAYS)),
        gap_1y_min=float(gap.min()) if len(gap) else float("nan"),
        gap_1y_max=float(gap.max()) if len(gap) else float("nan"),
        sim_level=sim_lv.rename("simulated"),
        actual_level=act_lv.rename("actual"),
    )


def actual_returns(fund: str, settings: dict | None = None, refresh: bool = False) -> pd.Series:
    settings = settings or load_settings()
    return price_to_returns(load_yahoo(settings["sources"][fund]["ticker"], refresh)).rename(fund)


def validate_fund(
    fund: str = "TQQQ",
    settings: dict | None = None,
    refresh: bool = False,
    **overrides,
) -> TrackingReport:
    """Simulated vs. actual from the real fund's first return to the latest common date."""
    settings = settings or load_settings()
    sim = simulate_fund(fund, settings, refresh, **overrides)
    act = actual_returns(fund, settings, refresh)
    return tracking_report(sim[sim.index >= act.index[0]], act)


def spread_for_zero_tracking(
    fund: str = "TQQQ",
    settings: dict | None = None,
    include_dividends: bool | None = None,
    bounds: tuple[float, float] = (-0.10, 0.10),
) -> float:
    """Borrow spread that makes simulated CAGR equal actual CAGR over the validation window."""
    settings = settings or load_settings()
    act = actual_returns(fund, settings)
    base = simulate_fund(fund, settings, include_dividends=include_dividends, borrow_spread=0.0)
    base = base[base.index >= act.index[0]]
    lev = settings["letf"][fund]["leverage"]

    def td(spread: float) -> float:
        return tracking_report(base - (lev - 1) * spread / TRADING_DAYS, act).tracking_difference

    from scipy.optimize import brentq  # lazy: scipy import costs ~2 s at app start

    return float(brentq(td, *bounds, xtol=1e-6))


def validation_figure(report: TrackingReport, title: str = "Simulated vs. actual"):
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    fig = make_subplots(
        rows=2, cols=1, shared_xaxes=True, row_heights=[0.7, 0.3], vertical_spacing=0.06,
        subplot_titles=("Growth of $1 (log scale)", "Simulated / actual"),
    )
    fig.add_trace(go.Scatter(x=report.actual_level.index, y=report.actual_level, name="Actual", line=dict(width=1.6)), 1, 1)
    fig.add_trace(go.Scatter(x=report.sim_level.index, y=report.sim_level, name="Simulated", line=dict(width=1.6, dash="dot")), 1, 1)
    fig.add_trace(go.Scatter(x=report.sim_level.index, y=report.sim_level / report.actual_level, name="Ratio", showlegend=False, line=dict(width=1.2, color="gray")), 2, 1)
    fig.add_hline(y=1.0, line=dict(color="black", width=0.6), row=2, col=1)
    fig.update_yaxes(type="log", row=1, col=1)
    fig.update_layout(
        title=f"{title}<br><sup>TD {report.tracking_difference:+.2%}/yr · TE {report.tracking_error:.2%}/yr · "
        f"sim CAGR {report.sim_cagr:.2%} vs actual {report.actual_cagr:.2%}</sup>",
        template="plotly_white", height=650, hovermode="x unified",
    )
    return fig


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _main() -> None:
    ap = argparse.ArgumentParser(description="Validate the LETF simulation against the real fund.")
    ap.add_argument("--validate", action="store_true", help="print the tracking report and save the plot")
    ap.add_argument("--fund", default="TQQQ")
    ap.add_argument("--refresh", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    if not args.validate:
        ap.print_help()
        return

    settings = load_settings()
    spec = settings["letf"][args.fund]
    print(f"{args.fund}: L={spec['leverage']}, ER={spec['expense_ratio']:.2%}, "
          f"borrow={settings['letf']['borrow_rate']['fred_series']} + spread {spec.get('borrow_spread', 0):.2%}, "
          f"underlying {spec['underlying']} with dividends={spec.get('underlying_dividends', True)}\n")

    report = validate_fund(args.fund, settings, args.refresh)
    print("Configured assumptions:\n" + report.summary())

    print("\nSensitivity (spread = 0 unless noted):")
    for divs in (True, False):
        r = validate_fund(args.fund, settings, include_dividends=divs, borrow_spread=0.0)
        z = spread_for_zero_tracking(args.fund, settings, include_dividends=divs)
        label = "index total return" if divs else "index price return"
        print(f"  {label:20s} TD {r.tracking_difference:+.2%}/yr, TE {r.tracking_error:.2%}/yr; "
              f"spread for TD=0: {z:+.2%}")

    out = cache_dir(settings) / f"{args.fund.lower()}_validation.html"
    validation_figure(report, f"{args.fund}: simulated vs. actual").write_html(out, include_plotlyjs="cdn")
    print(f"\nPlot saved to {out}")


if __name__ == "__main__":
    _main()
