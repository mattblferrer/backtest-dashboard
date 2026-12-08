# Backtest Dashboard

A personal Streamlit tool for comparing long-term ETF allocations, including leveraged ETFs, under a rising contribution schedule and custom rebalancing rules. It explores history; it does not forecast or give advice.

What it does that testfol.io / Portfolio Visualizer don't:

- **Buy-only rebalancing**: new money goes to the most underweight funds, nothing is ever sold.
- **Hybrid rule**: buy-only, plus a sell-down to target when a fund passes k × its target weight.
- **Rising contributions**: initial lump sum, then a monthly amount that steps up every year.
- **Rolling windows**: every monthly start date for 20- or 30-year horizons, summarized as percentiles, across many portfolios and rules at once.
- **Transparent leveraged-ETF simulation**: you control the expense ratio and borrowing cost, and the app shows how the simulation tracks the real TQQQ.

## Setup (Windows PowerShell)

Requires Python 3.12+ (developed on 3.14). Keep the virtual environment outside OneDrive so syncing doesn't fight it.

```powershell
py -m venv $HOME\.venvs\backtest-dashboard
& $HOME\.venvs\backtest-dashboard\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Run

```powershell
streamlit run app.py
```

The first launch downloads price data (Yahoo Finance, Ken French data library, FRED) into `data/cache/` and takes a little longer. After that, cached data is reused and refreshed once it is more than 24 hours old. If a download fails, the last cached copy is used.

The first page load takes a few seconds. Each tab computes only when you open it, and results are cached, so changing inputs afterwards is quick.

### The tabs

| Tab | Shows |
|---|---|
| **Single run** | One portfolio from a chosen start month: value (with contributions), daily drawdown, and weights over time for each selected rule. |
| **Rolling** | Every valid start date for 20- or 30-year windows: a percentile table, box plots of final value ÷ contributed, a median vs. 5th-percentile scatter, and an overlap warning showing how few of the windows are truly independent. |
| **Leverage drift** | Effective leverage (Σ weight × leverage) over time for each rule, how far TQQQ drifts from its target, and peak leverage across rolling windows. |
| **Data check** | Each fund's spliced history with proxy hand-over points marked, and simulated vs. actual TQQQ with the tracking difference. |

## Command-line tools

```powershell
python -m bt.data --refresh       # re-download everything and print a summary of every series
python -m bt.letf --validate      # TQQQ simulated vs. actual report (+ saves data/cache/tqqq_validation.html)
python -m bt.rolling --bench      # time all portfolios x rules x window lengths, print summary tables
pytest                            # offline tests (synthetic data, ~5 s)
pytest -m network                 # tests on real downloaded data, including a headless run of the app
```

## Changing things

**Add or edit a portfolio**: `config/portfolios.yaml`. Weights are in percent and must sum to 100. Quote the name (`"60_40":`), because YAML reads unquoted names like `60_40` as the number 6040.

**Add a fund or swap a proxy**: `config/settings.yaml`.
- `sources` defines raw series: a Yahoo fund (`type: yahoo`), a price-only index plus an assumed dividend yield (`yahoo_index`), a Ken French portfolio (`fama_french`), or a simulated leveraged fund (`letf`).
- `funds` lists each fund's `chain`, from the real fund back through its proxies, and its leverage factor. Earlier dates are filled from the next link in the chain.

**Leveraged ETF assumptions**: `letf` in `config/settings.yaml`, or live in the sidebar. The simulated daily return is

```
L × index return − expense ratio / 252 − (L − 1) × (3-month T-bill + borrow spread) / 252
```

The borrow spread is calibrated to 0.32%, which makes simulated TQQQ match the real fund's 2010–2026 CAGR (tracking difference −0.01%/yr).

**Defaults** (contributions, window lengths, rule parameters, crash dates): `defaults` and `crashes` in `config/settings.yaml`.

## Rules

| Rule | Behaviour |
|---|---|
| `none` | Contributions split by target weight; never rebalances. |
| `calendar` | Full rebalance to target every 1, 3 or 12 months, counted from the start date. |
| `band` | Full rebalance when any fund drifts beyond ± x percentage points, or ± y% of its own target. |
| `buy_only` | Each contribution tops up the most underweight fund first, then shares out once funds catch up with each other. Never sells. |
| `hybrid` | Buy-only, plus selling any fund above k × target back down to target. The proceeds join that month's contribution. |

Timing: the initial lump sum and first monthly contribution are invested at target weights on the start date. Each later month applies market returns, adds the contribution, then applies the rule. The final month-end is valuation only. That gives exactly 12 contributions per year.

## Assumptions and limitations

- **Proxies before launch.** Most funds are young, so earlier history comes from proxies:
  - VOO: SPY, then ^SP500TR (from 1988), then ^GSPC plus an assumed 3% dividend yield (before 1988).
  - QQQ / QQQM: ^NDX plus an assumed 0.7% yield (before 1999).
  - TQQQ: simulated 3x ^NDX (before 2010).
  - AVUV / AVDV / VYMI: Ken French small-value, developed ex-US small-value and developed ex-US large-value portfolios.

  These are approximations of what the funds would have done. Constant dividend yields are the crudest part.
- **Rolling windows overlap heavily.** With data back to 1985 (Nasdaq) or 1990 (developed ex-US), a 30-year window has only one independent stretch of history. The percentiles describe *when you started* within that one history, not independent outcomes. The Rolling tab shows the counts.
- **No taxes, trading costs or bid/ask spreads.** Rebalancing is free, which flatters frequent rebalancing.
- **Nominal dollars.** No inflation adjustment.
- **Monthly decisions.** Rebalancing and contributions happen at month-ends. Drawdowns are still measured on daily data.
- **Leveraged-fund tracking varies with interest rates.** The simulation runs about 1–2%/yr behind the real fund in low-rate years and ahead in high-rate years. The constant spread only zeroes the full-period average.

## Project layout

```
app.py                  Streamlit UI (wiring and layout only)
config/portfolios.yaml  named allocations
config/settings.yaml    data sources, proxy chains, LETF costs, crash dates, defaults
bt/data.py              downloads, parquet cache, proxy splicing
bt/letf.py              leveraged ETF simulation and validation
bt/engine.py            monthly portfolio engine (batched over start dates)
bt/rules.py             rebalancing rules
bt/rolling.py           rolling-window runner, percentiles, crash overlap
bt/metrics.py           CAGR, IRR, drawdown
bt/charts.py            Plotly figures and table formatting
docs/SPEC.md            original spec
docs/IMPLEMENTATION_PLAN.md   build checklist with results and decisions per phase
tests/                  pytest (offline by default; `-m network` for real data)
```

---

*Historical simulation, not a forecast or advice.*
