# CLAUDE.md

Personal Streamlit dashboard for backtesting long-term ETF allocations (including leveraged ETFs) under rising contribution schedules and custom rebalancing rules. It is an exploration tool, not advice.

- Source of truth for requirements: `docs/SPEC.md`
- Step-by-step build checklist: `docs/IMPLEMENTATION_PLAN.md`. Tick items off as they are completed.

## Working agreement (phase gates)

The project is built in 6 phases (see the plan). **After each phase: run the full test suite, summarize what changed, then stop and wait for the user's go-ahead.** Do not start the next phase unprompted.

- Phase 1 has an extra hard stop: report the simulated vs. actual TQQQ annualized tracking difference before doing anything else.
- If a spec detail is ambiguous, use the default recorded under "Decisions" in the plan and say so in the phase summary. Don't silently invent behavior.
- Don't commit unless asked.
- No Claude/AI attribution in commits or PRs: no `Co-Authored-By: Claude`, no `Claude-Session:` trailers, no "Generated with Claude Code" lines.

## Stack

Python 3.12+ (dev machine runs 3.14), pandas 3.x, numpy 2.x, Streamlit, Plotly, yfinance, pandas-datareader (Ken French + FRED), pyarrow (parquet), PyYAML, scipy, pytest. Optional (not installed by default): numba, okama.

## Commands (Windows PowerShell)

```powershell
# venv lives OUTSIDE OneDrive: ~\.venvs\backtest-dashboard
py -3.14 -m venv $HOME\.venvs\backtest-dashboard
& $HOME\.venvs\backtest-dashboard\Scripts\Activate.ps1
pip install -r requirements.txt

streamlit run app.py              # run the app (tabs compute lazily; results cached)
python -m bt.rolling --bench      # rolling-window timing + summary tables
pytest                            # offline unit tests (default)
pytest -m network                 # tests that download real data
python -m bt.data --refresh       # force-refresh the price cache
python -m bt.letf --validate      # TQQQ sim vs. actual report
```

## Layout

```
app.py                  Streamlit UI only; no finance logic here
bt/charts.py            Plotly figure builders + table formatters (no Streamlit imports)
config/portfolios.yaml  named allocations (weights in percent, must sum to 100)
config/settings.yaml    tickers, proxy chains, dividend-yield fallbacks, LETF costs, crash windows, defaults
bt/data.py              download, parquet cache, proxy splicing (+ splice boundaries)
bt/letf.py              leveraged ETF simulation + validation
bt/engine.py            monthly portfolio simulation (batched over start dates)
bt/rules.py             rebalancing rules: none, calendar, band, buy_only, hybrid
bt/rolling.py           rolling-window runner + percentile stats + crash-overlap counts
bt/metrics.py           CAGR, IRR, max drawdown, effective leverage, etc.
data/cache/             parquet cache (gitignored)
tests/                  pytest; offline by default, synthetic fixtures
```

## Core conventions and invariants

- **Returns, not prices, are the internal currency.** Splicing works on daily total-return series: proxy returns before the real fund's first date, real returns after. Every spliced series carries its boundary dates so the UI can draw them.
- **Monthly engine, daily data.** Contributions and rebalancing happen on month-end steps. Daily data is used to build monthly returns and intra-month drawdowns (units held are fixed within a month).
- **Order of operations each month:** apply the month's market returns → add the contribution → rule computes trades → execute trades. At t=0 the initial lump sum plus the first monthly contribution are invested at target weights. The final month-end is valuation only (no contribution, no trades), so there are exactly 12 contributions per year. Calendar rules count from the start date (anniversaries).
- **Rules** are small classes with `apply(holdings, targets, cash, ctx) -> trades` (`ctx` = `StepContext`, the step number). Arrays have a leading batch axis `(n_runs, n_assets)` so the rolling runner can simulate all start dates at once. No per-start-date Python loops in hot paths.
- `buy_only` must never emit a negative trade. `hybrid` may sell only funds whose weight exceeds `k × target`.
- Weights sum to 1 (within `1e-9`) after every step. Holdings never go negative. No cash drag: all cash is invested each step.
- **Drawdown is measured on the time-weighted unit index**, not raw portfolio value, so contributions don't mask losses. Value is still reported separately.
- Effective leverage = Σ weightᵢ × leverageᵢ (TQQQ = 3, others = 1, from config).
- No transaction costs or taxes (out of scope unless added to the spec).
- All assumptions (proxies, yields, expense ratios, borrow spread, crash dates) live in `config/settings.yaml`, never hard-coded.
- Use pandas month-end alias `"ME"` (not the deprecated `"M"`). Month labels are calendar month-ends (`bt.engine.month_end_label`).
- Quote portfolio names in YAML (`"60_40"`), because unquoted digit-underscore keys parse as integers.

## Performance notes

- Rolling: all 6 portfolios × 5 rules × 20- and 30-yr windows take about 3.7 s (`python -m bt.rolling --bench`). Keep new code batched over runs; avoid per-start-date Python loops.
- `intramonth_max_drawdown` chunk size is tuned for CPU cache (40k elements). Bigger is slower.
- Don't import scipy at module level (about 2 s at app start); import it inside the rare fallbacks that need it.
- App tabs are lazy (`tab.open`): put expensive work inside `if tab_x.open:` blocks.

## Testing

- Unit tests must run offline using synthetic price fixtures. Anything that hits yfinance / Ken French / FRED is marked `@pytest.mark.network`.
- Every rule gets property-style tests (weights sum to 1, sign constraints on trades) over randomized inputs.
- The network suite runs `app.py` headless via `streamlit.testing.v1.AppTest`; run it after UI changes.
- Charts: each rule, portfolio and fund keeps a fixed color (`bt/charts.py`), with no explicit light/dark colors (Streamlit's theme supplies the surface and text), log axes labelled 1-2-5, and no dual y-axes.

## Windows / environment gotchas

- The repo lives under OneDrive, so the venv is at `~/.venvs/backtest-dashboard` (outside sync). From Bash, call `~/.venvs/backtest-dashboard/Scripts/python.exe` directly. Expect occasional file locks on `data/cache/*.parquet`; write cache files via temp file + rename.
- pandas 3.x: copy-on-write is always on (no chained assignment) and the default string dtype is `str`. Use `.loc` and don't rely on in-place mutation of views.
- `pandas-datareader` 0.11 works on 3.14 (the old distutils issue is gone). Ken French dataset names are case-sensitive: use `Developed_ex_US_6_Portfolios_ME_BE-ME_daily`. FF data lags ~1–2 months behind today, so FF proxies end before Yahoo data does; that's fine because the real funds take over long before.
- yfinance: pass `auto_adjust=True` explicitly and handle MultiIndex columns; downloads can be rate-limited, so always go through the cache.
