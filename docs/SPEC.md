# Backtest Dashboard: Build Spec

A personal tool for comparing long-term ETF allocations, including leveraged ETFs, under realistic contribution schedules and custom rebalancing rules. It is for exploring ideas, not for giving advice.

## Why build this instead of using testfol.io / Portfolio Visualizer

Existing tools cover the basics. This one adds:
1. **Buy-only rebalancing**: new contributions go to the most underweight funds and nothing is ever sold.
2. **Hybrid rule**: buy-only, plus a sell-down only when a fund exceeds a multiple of its target (e.g. TQQQ > 1.5x target weight).
3. **Rising contribution schedule**: initial lump sum, then a monthly contribution that rises by a fixed step each year.
4. **Rolling-window distributions across many variants at once**, shown as percentiles, not one start-to-end run.
5. **Transparent leveraged-ETF simulation** with fee and borrowing-cost assumptions I control.

## Stack

- Python 3.12+, pandas, numpy
- Streamlit for the UI, Plotly for charts
- yfinance for prices (adjusted close, dividends reinvested)
- pandas-datareader (Ken French data library) for factor proxies
- pytest for tests
- Optional: okama as an independent cross-check of the unlevered results

Must run on Windows (PowerShell) with `streamlit run app.py`.

## Project layout

```
backtest-dashboard/
  app.py                 # Streamlit UI
  config/portfolios.yaml # named allocations
  bt/
    data.py              # download, cache, splice proxies
    letf.py              # leveraged ETF simulation
    engine.py            # portfolio simulation (contributions + rebalancing)
    rules.py             # rebalancing rules
    rolling.py           # rolling-window runner + percentile stats
    metrics.py           # CAGR, IRR/money-weighted return, max drawdown, etc.
  data/cache/            # parquet cache, gitignored
  tests/
```

## Data layer (`bt/data.py`, `bt/letf.py`)

- Download daily adjusted close for: VOO, QQQ, QQQM, TQQQ, AVUV, AVDV, VYMI, plus index proxies ^GSPC and ^NDX. Cache to parquet and refresh only when stale.
- **Splicing:** for any date before a fund launched, use a proxy series scaled to meet the real fund's first price. Proxies:
  - VOO → SPY → ^GSPC total return (add an assumed dividend yield if only price return is available; make this a config value)
  - QQQM → QQQ → ^NDX
  - TQQQ → simulated 3x ^NDX (see below)
  - AVUV → US small-cap value (Fama-French), AVDV → developed ex-US small value (Fama-French), VYMI → international value or EAFE proxy. Each proxy is a config entry, so I can swap it.
- Every spliced series records where the proxy ends and the real fund begins, and the UI shows that boundary.
- **LETF simulation:** daily return = L × index daily return − (expense ratio / 252) − (L − 1) × (borrow rate / 252). Use a short-term rate series for the borrow rate (e.g. 3-month T-bill from FRED), with a config fallback constant.
- **Validation:** from TQQQ's launch (Feb 2010) to today, compare simulated vs. actual TQQQ. Report the annualized tracking difference and plot both. If the gap exceeds about 1%/yr, tune the borrow spread in config.

## Engine (`bt/engine.py`, `bt/rules.py`)

- Monthly time step for contributions and rebalancing checks. Daily data is used only to build the monthly total-return series and intra-month drawdowns.
- Inputs: target weights, start date, horizon in years, initial lump sum, monthly contribution, yearly step increase, rebalancing rule.
- Rebalancing rules (each a small class with one method `apply(holdings, targets, cash) -> trades`):
  - `none`: contributions split by target weight, never rebalance
  - `calendar`: monthly / quarterly / yearly full rebalance
  - `band`: rebalance when any fund drifts beyond an absolute or relative band
  - `buy_only`: route each contribution to the most underweight funds, filling gaps in order; never sell
  - `hybrid`: `buy_only` plus a sell-down to target for any fund above `k × target` (default k = 1.5)
- Output per run: monthly portfolio value, per-fund weights over time, total contributed, effective leverage over time (sum of weight × leverage factor).

## Inflation: nominal or real dollars (`bt/data.py`, `bt/engine.py`)

- Inflation comes from FRED `CPIAUCNS` (CPI-U, not seasonally adjusted, monthly from 1913), cached like the other downloads. FRED labels each month by its first day; that value is used for the month's month-end label. Months CPI hasn't been published for yet are filled at a config fallback rate (2.5%/yr) and listed in the UI.
- A **Nominal / Real** switch applies to every page. Nominal is the default and is unchanged.
- **Real mode** deflates every monthly fund return by that month's CPI change *before* the engine runs: `(1 + r) / (1 + π) − 1`. Daily returns (used for drawdowns) are deflated by spreading each month's inflation evenly across its trading days, so they compound to the deflated monthly return. The engine and rules don't change.
- In real mode the contribution amounts are read as constant purchasing power at the start date (in nominal terms they rise with inflation), and every result is in **start-date dollars**.
- Leveraged-fund simulation uses nominal borrow rates; deflation happens after the fund returns are built.
- Charts, tables and takeaways say which kind of dollars they show. In real mode the takeaway quotes the cumulative inflation over the run (or the range across rolling windows).
- The Data page shows yearly CPI inflation and lists any fallback-filled months.

## Rolling windows (`bt/rolling.py`)

- For window lengths of 20 and 30 years (configurable), run every monthly start date where full data exists.
- For each variant × rule, report the 5th, 25th, 50th, 75th and 95th percentiles of: final value, final value / total contributed, money-weighted return (IRR), max drawdown, and peak effective leverage.
- Flag the overlap problem in the UI: show how many windows there are and how many of them include each major crash (2000–02, 2008–09, 2020, 2022).
- Must be fast enough for interactive use: about 600 start dates × 6 variants × 5 rules in under ~30s. Vectorize or use numba if needed.

## Portfolios to preload (`config/portfolios.yaml`)

- `100_voo`: VOO 100
- `100_qqq`: QQQ 100
- `100_tqqq`: TQQQ 100

Contribution defaults are placeholders: initial = 1000, monthly = 100, yearly step = 10. I'll set the real values in the UI.

## UI (`app.py`)

- Sidebar: pick portfolios (multi-select), rule(s), band/k parameters, contribution schedule, nominal or real dollars, window length, LETF assumptions.
- Tabs:
  1. **Single run**: value chart (log scale toggle), contributions line, drawdown chart, weights-over-time stacked area.
  2. **Rolling**: percentile table (variants as rows), box or fan chart of final value / contributed, and a scatter of median outcome vs. 5th-percentile outcome.
  3. **Leverage drift**: effective leverage over time per rule, highlighting how buy-only lets TQQQ grow.
  4. **Data check**: spliced series with proxy boundaries, simulated vs. actual TQQQ, and yearly CPI inflation.
- A small footer: "Historical simulation, not a forecast or advice."

## Tests (`tests/`)

- Weights always sum to 1 (within tolerance) after every step.
- `buy_only` never produces a sell trade.
- `hybrid` sells only when a fund exceeds k × target.
- Total contributed equals the closed-form sum of the schedule.
- With one asset and no contributions, final value equals the asset's total return.
- The LETF formula with L = 1 and zero costs reproduces the index.
- Unlevered 60/40-style sanity check: yearly-rebalanced VOO/QQQ results match an independent calculation (or okama) within a small tolerance.

## Build order

1. Data layer + cache + LETF simulation + TQQQ validation plot. **Stop and show me the tracking-difference result.**
2. Engine with `none` and `calendar` rules + tests.
3. `band`, `buy_only`, `hybrid` rules + tests.
4. Rolling-window runner + percentile stats.
5. Streamlit UI, tabs 1–4.
6. Performance pass and README with run instructions.

After each phase: run the tests, summarize what changed, and wait for my go-ahead.
