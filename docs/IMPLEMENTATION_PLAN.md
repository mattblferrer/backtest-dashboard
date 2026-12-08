# Implementation Plan: Backtest Dashboard

A checklist to build what `docs/SPEC.md` describes. Work top to bottom. Each phase ends with a **gate**: run the tests, review the summary, and only then continue.

Legend: `[ ]` to do · `[x]` done · **Gate** = stop and review

---

## Decisions (confirm or change before Phase 2)

The spec leaves these open. The plan uses the recommended default unless you change it here.

| # | Question | Recommended default |
|---|----------|---------------------|
| D1 | When do contributions arrive? | The initial lump sum and the first monthly contribution are invested together on the start date. After that, one contribution arrives at each month-end, after that month's returns. The final month-end is valuation only, so there are exactly 12 contributions per year. *(Confirmed in Phase 2.)* |
| D2 | How does `buy_only` "fill gaps in order"? | Water-filling: raise the fund with the lowest `weight / target` ratio up to the next-lowest, then both together, and so on until the cash runs out. Any cash left after every fund reaches target is split by target weight. |
| D3 | When does `hybrid` check for `k × target`? | On weights after market moves and before the contribution. Excess is sold down to exactly target, and the proceeds join the contribution in the `buy_only` water-fill. |
| D4 | What does `band` rebalance to? | A full rebalance to target, triggered when any fund breaches an absolute band (±pp) or a relative band (±% of target). Both are configurable; absolute 5pp is the default. |
| D5 | What is max drawdown measured on? | The time-weighted unit index (NAV per unit), so contributions don't hide losses. Value-based drawdown is also shown in the single-run tab. |
| D6 | How is the contribution step counted? | Monthly amount in year *y* (0-indexed) = `monthly + y × step`. Steps happen on each anniversary of the start date. |
| D7 | Which windows count for a variant? | Only start dates where all of its funds (spliced) have data for the full window. Each variant has its own window count, and the UI shows it. |
| D8 | Are dollars nominal or real? | Nominal. CPI adjustment is a possible later add-on, not in scope. |
| D9 | How is the S&P 500 total return built before SPY? | Chain VOO → SPY → `^SP500TR` (from 1988) → `^GSPC` + config dividend yield. This is a small extension of the spec. Set `use_sp500tr: false` to follow the spec literally. |
| D10 | What proxy does VYMI use? | Ken French Developed ex-US **big-value** (`BIG HiBM`). Swappable in config. |
| D11 | When does `calendar` rebalance? | On start-date anniversaries (every 1, 3 or 12 steps), not on calendar quarter or year ends, so every rolling start date is treated the same. *(Added in Phase 2.)* |

---

## Phase 0: Project setup

- [x] Create `.gitignore` (`.venv/`, `__pycache__/`, `data/cache/`, `.pytest_cache/`, `*.parquet`, `.streamlit/secrets.toml`)
- [x] Create `requirements.txt` with versions pinned after the first install:
  `pandas>=2.2, numpy, scipy, pyarrow, pyyaml, yfinance, pandas-datareader, setuptools, streamlit, plotly, pytest`. Optional: `numba`, `okama`
- [x] Create the venv (outside OneDrive sync, or excluded from it) and install the packages
- [x] Smoke-test the imports, especially `import pandas_datareader` on Python 3.12 (the distutils issue). If it fails, note it and plan to download the CSVs directly in Phase 1.
- [x] Create the folders: `bt/` (with `__init__.py`), `config/`, `data/cache/` (with `.gitkeep`), `tests/`
- [x] Add `pytest.ini` or a `pyproject.toml` `[tool.pytest.ini_options]` section that registers the `network` marker and skips it by default (`addopts = -m "not network"`)
- [x] Write `config/portfolios.yaml` with the six portfolios from the spec (weights in percent)
- [x] Write `config/settings.yaml` with these sections:
  - `tickers`: real funds and index tickers
  - `proxies`: a chain per fund (for example `QQQM: [QQQ, ^NDX]`) with a per-link `dividend_yield` for price-only indexes
  - `fama_french`: dataset name and column for each FF proxy
  - `letf`: `TQQQ: {leverage: 3, expense_ratio: 0.0084, underlying: ^NDX, borrow_spread: 0.0}`, `borrow_rate_series: DTB3`, `borrow_rate_fallback: 0.03`
  - `cache`: `max_age_hours: 24`
  - `crashes`: named date ranges for 2000–02, 2008–09, 2020 and 2022
  - `defaults`: initial 1000, monthly 100, step 10, window years [20, 30], hybrid k 1.5, band settings
- [x] Add `tests/conftest.py` with synthetic fixtures: a deterministic daily price frame for 3 or 4 fake assets (geometric random walk with a fixed seed) and a constant-return asset
- [x] Initial commit (only if you want one)

---

**Phase 0 notes (2026-12-08):**
- Python 3.14.7 is the only interpreter installed; it satisfies "3.12+". Venv: `~/.venvs/backtest-dashboard` (outside OneDrive).
- Installed: pandas 3.1.2, numpy 2.5.5, pandas-datareader 0.11.1 (imports fine on 3.14, so no CSV fallback is needed), numba 0.68.1. Versions are pinned in `requirements.txt`.
- Ken French names confirmed: `6_Portfolios_2x3_daily` (from 1926-07) and `Developed_ex_US_6_Portfolios_ME_BE-ME_daily` (from 1990-07). Columns: `SMALL HiBM`, `BIG HiBM`.
- Pytest config is in `pyproject.toml`. `tests/test_config.py` validates both YAML files (6 tests passing).

## Phase 1: Data layer, LETF simulation, TQQQ validation

### 1a. Downloads and cache (`bt/data.py`)
- [x] `load_yahoo(tickers) -> DataFrame`: daily adjusted close (`auto_adjust=True`), one column per ticker, flattened MultiIndex
- [x] `load_fama_french(dataset, column) -> Series`: daily returns. FF returns are in **percent**, so divide by 100. Check dataset and column names with `get_available_datasets()`.
  - US small value: `6_Portfolios_2x3_daily` → `SMALL HiBM`
  - Dev ex-US small value: `Developed_ex_US_6_Portfolios_ME_BE-ME_daily` → `SMALL HiBM`
  - Dev ex-US big value (VYMI proxy): same dataset → `BIG HiBM`
- [x] `load_fred(series_id) -> Series`: DTB3 in annualized percent. Forward-fill gaps, then convert to a decimal.
- [x] Parquet cache: one file per source series in `data/cache/`. Refresh when the file is older than `max_age_hours` or `--refresh` is passed. Write to a temp file, then rename (avoids OneDrive locks).
- [x] If a download fails but a cache file exists, use the cache and log a warning
- [x] CLI: `python -m bt.data --refresh` downloads everything and prints each series' first date, last date and row count

### 1b. Splicing (`bt/data.py`)
- [x] Convert every price series to daily returns, and convert price-only indexes to total return by adding `dividend_yield / 252` on each trading day
- [x] `splice(chain) -> SplicedSeries`: walk the chain from the real fund backward. For each date before a link's first valid date, use the next proxy's return. Rebuild a price index scaled so it equals the real fund's first actual price on its launch date.
- [x] `SplicedSeries` holds `returns`, `price`, and `boundaries: list[(date, from_source, to_source)]`
- [x] Align calendars: FF and Yahoo trading days differ slightly. Use the union of dates and treat a missing date as a 0% return for that series. Never forward-fill returns.
- [x] `build_universe() -> dict[str, SplicedSeries]` covering VOO, QQQ, QQQM, TQQQ, AVUV, AVDV and VYMI
- [x] Tests (offline, synthetic):
  - [x] Splice continuity: the spliced price equals the real price on and after launch
  - [x] Returns before the boundary equal the proxy's returns
  - [x] Boundaries are recorded in the right order
  - [x] Converting percent to decimal and adding the dividend yield are both correct

### 1c. LETF simulation (`bt/letf.py`)
- [x] `simulate_letf(index_returns, L, expense_ratio, borrow_rate_annual, borrow_spread) -> Series`, implementing
  `r = L·r_idx − ER/252 − (L−1)·(borrow + spread)/252`
- [x] Borrow rate: DTB3 aligned to index dates (forward-filled). Use the config constant where DTB3 is missing.
- [x] TQQQ chain: actual TQQQ from launch (~Feb 2010), simulated 3x ^NDX total return before that (^NDX starts ~Oct 1985)
- [x] Tests:
  - [x] L = 1 with zero costs reproduces the index exactly
  - [x] Zero index return gives a return equal to the cost drag only
  - [x] Known two-day example checked by hand (volatility decay)

### 1d. Validation
- [x] `validate_tqqq()`: over the window from TQQQ's launch to today, compute
  - simulated CAGR, actual CAGR, **annualized tracking difference** (sim − actual)
  - annualized tracking error (standard deviation of daily return differences × √252)
  - the worst rolling 1-year gap
- [x] Plotly figure: sim vs. actual on a log scale, plus the cumulative ratio sim/actual
- [x] CLI: `python -m bt.letf --validate` prints the report and saves `data/cache/tqqq_validation.html`
- [x] If |tracking difference| > ~1%/yr, try adjusting `borrow_spread` and record the chosen value and the reason in `settings.yaml` (not needed: TD = +0.87%/yr; spread left at 0 pending review)
- [x] Mark the network test `test_tqqq_tracking_within_tolerance` with `@pytest.mark.network`

**Phase 1 notes (2026-12-08):**
- Added `bt/config.py` (YAML loaders and the cache dir) and an `underlying_dividends` flag under `letf.TQQQ` in settings.
- TQQQ validation from 2010-02-12 to 2026-12-07 (16.8 yrs), ER 0.84%, DTB3 + 0 spread, ^NDX + 0.7% yield:
  simulated CAGR 38.92% vs. actual 38.04% → **TD +0.87%/yr**, TE 3.55%/yr, rolling 1y gap −3.8% .. +13.7%.
- A borrow spread of +0.32% gives TD = 0 over the full period. A constant spread can't remove the swing between rate regimes:
  2010–15 −1.7%, 2016–19 −0.6%, 2020–21 +1.1%, 2022–26 +1.4% (with the +0.32% spread).
- Using the price-only index instead of the total-return index is equivalent to a constant offset (TD −2.01%/yr, zeroed by a −0.73% spread), so `underlying_dividends` and `borrow_spread` are effectively one knob.
- The largest daily gaps are on extreme days (March 2020, May 2010) and reverse within days, which fits closing-price/NAV timing rather than bad data.
- Tests: 28 offline and 3 network, all passing.
- **Decision (Gate 1): `borrow_spread` set to 0.0032.** Re-validated: TD −0.01%/yr.

**Gate 1 (hard stop):** run `pytest`, then report the tracking-difference result (number, plot, and any spread tuning). Wait for go-ahead.

---

## Phase 2: Engine with `none` and `calendar`

### 2a. Monthly inputs
- [x] `to_monthly(spliced) -> (monthly_returns, daily_returns_by_month)`: month-end total returns using `resample("ME")`. Keep the daily returns so intra-month drawdowns can be computed later.
- [x] `ContributionSchedule(initial, monthly, step)` with `amounts(n_months) -> array` (per D6) and `total(n_months)` in closed form:
  `initial + 12·(Y·m + s·Y(Y−1)/2)` for whole years (handle partial final years)

### 2b. Engine (`bt/engine.py`)
- [x] Design the engine around a **batch axis** from the start: state arrays are `(n_runs, n_assets)` so Phase 4 can run every start date in one pass
- [x] `simulate(returns[n_runs, n_months, n_assets], targets[n_assets], schedule, rule) -> RunResult`
- [x] Monthly loop (per D1): grow holdings by the month's returns → add the contribution → `rule.apply(holdings, targets, cash)` → apply trades → assert invariants (debug mode)
- [x] Track the unit index (time-weighted return): units are issued at the current NAV when a contribution arrives
- [x] `RunResult` fields: `value[n_runs, n_months+1]`, `weights[n_runs, n_months+1, n_assets]`, `contributed[...]`, `unit_nav[...]`, `effective_leverage[...]`, `trades` (optional, single-run only)
- [x] Daily path for a single run: holdings fixed within the month × daily price relatives give the daily value used for intra-month drawdown

### 2c. Rules (`bt/rules.py`)
- [x] `Rule` base class: `apply(holdings, targets, cash) -> trades`, all arrays batched. Trades sum to `cash` per run.
- [x] `NoRebalance`: `trades = cash × targets`
- [x] `Calendar(freq: monthly|quarterly|yearly)`: on rebalance months, `trades = (total + cash) × targets − holdings`. Otherwise it behaves like `NoRebalance`. The rule needs the month index, so pass a `step` context object.

### 2d. Metrics (`bt/metrics.py`)
- [x] `cagr(unit_nav)`, `max_drawdown(series)` (on the unit index, per D5), `irr(cashflows)` (vectorized Newton on the monthly rate, bracketed fallback with `scipy.optimize.brentq`, annualized), `final_multiple = value / contributed`, `peak_effective_leverage`

### 2e. Tests
- [x] Weights sum to 1 after every step (randomized inputs, both rules)
- [x] Total contributed equals the closed-form schedule sum
- [x] One asset, no contributions: final value equals initial × the asset's total return
- [x] `none` never sells
- [x] `calendar` monthly gives exactly the target weights after each rebalance
- [x] IRR: a constant 1%/month asset with contributions gives IRR = 1.01¹² − 1
- [x] Max drawdown on a known synthetic path

**Phase 2 notes (2026-12-08):**
- `bt/engine.py`: `ContributionSchedule`, `MarketData` / `prepare_market` / `load_market` (monthly returns from month-end levels; an incomplete final month and partial first months are dropped; daily table on the union calendar), batched `simulate`, `run_single`, and `daily_path` (daily value/NAV with holdings fixed within each month).
- `bt/rules.py`: `Rule` base, `StepContext`, `NoRebalance`, `Calendar`, `make_rule`. `apply` takes an extra `ctx` argument (the step number) that calendar rules need.
- `bt/metrics.py`: `cagr`, `max_drawdown`, `irr` (vectorized Newton with a brentq fallback), `summarize`.
- Bug fixed: unquoted digit-underscore names (like `60_40`) in YAML parsed as integers. Portfolio names are now quoted, with a test.
- Smoke run on real data, 1996-12 start, 20 yrs: S&P 500 daily max drawdown −55.2% and Nasdaq −83.0%, both matching history. A batch of 197 start dates × 240 months runs in about 11 ms.
- Rolling metrics use **monthly** NAV drawdown, which understates daily drawdown by about 2–5pp. Single runs show the daily figure. Phase 4 should decide whether rolling needs daily drawdowns too.
- Tests: 88 offline and 5 network, all passing.

**Gate 2:** run `pytest`, summarize, wait for go-ahead.

---

## Phase 3: `band`, `buy_only`, `hybrid`

- [x] `Band(abs_band=None, rel_band=None)`: trigger if any `|w − t| > abs_band` or `|w − t|/t > rel_band`, then rebalance fully (D4). Otherwise route the contribution as `NoRebalance` does.
- [x] `BuyOnly`: water-filling (D2), vectorized over the batch:
  - [x] Compute each fund's dollar gap to target on `total + cash`
  - [x] Sort by `w/t` ratio and find the fill level that exhausts the cash (cumulative-sum trick, no Python loop over funds per run)
  - [x] Split any leftover cash by target weight
- [x] `Hybrid(k=1.5)`: sell `max(0, holdings − target × total)` for funds with `w > k·t` (D3), add the proceeds to cash, then run `BuyOnly` on the rest
- [x] Rule factory: `make_rule(name, **params)` used by the UI and the rolling runner
- [x] Tests:
  - [x] `buy_only` never produces a negative trade (randomized, many seeds)
  - [x] `buy_only` with enough cash to reach target lands exactly on target
  - [x] `buy_only` with limited cash funds the most underweight fund first
  - [x] `hybrid` sells only funds above `k × target`, and with `k = ∞` it equals `buy_only`
  - [x] `band` with a band of 0 equals monthly `calendar`, and with a huge band it equals `none`
  - [x] Weights sum to 1 for every rule
  - [x] Unlevered sanity check: yearly-rebalanced 60/40 VOO/QQQ through the engine matches a separate pandas-only calculation within 1e-6 (optional: compare with okama within a looser tolerance, network-marked)

**Phase 3 notes (2026-12-08):**
- `bt/rules.py`: `Band`, `BuyOnly` (via a vectorized `water_fill` with no Python loop over runs), `Hybrid`, and `make_rule` for all five rule names.
- The 60/40 cross-check uses a deliberately naive dict-and-loop implementation (`tests/test_rules.py::reference_yearly_rebalanced`). It matches on synthetic data and on real VOO/QQQ data (1999-03 + 25 yrs) to 1e-6. okama was not used (optional, not installed).
- Finding: contributions are small next to a grown portfolio, so `buy_only` can't hold TQQQ back and behaves almost like `none` on leverage. `hybrid` caps TQQQ at k × target as intended.
- 15 variant × rule batches (all valid 20-yr starts) run in about 2.5 s, including building the windows.
- Tests: 269 offline and 6 network, all passing.

**Gate 3:** run `pytest`, summarize, wait for go-ahead.

---

## Phase 4: Rolling windows (`bt/rolling.py`)

- [x] `valid_start_dates(variant, window_years)`: month-ends where every fund in the variant has spliced data for the full window (D7)
- [x] Build a `(n_starts, n_months, n_assets)` returns tensor with stride tricks (`numpy.lib.stride_tricks.sliding_window_view`) instead of copying per start
- [x] `run_rolling(variants, rules, window_years, schedule) -> DataFrame` with one row per (variant, rule, start_date) and columns for final value, final/contributed, IRR, max drawdown and peak effective leverage
- [x] `percentile_table(df, q=[5, 25, 50, 75, 95])`: rows are variant × rule, columns are metric × percentile
- [x] `crash_overlap(start_dates, window_years, crashes)`: number of windows, plus how many windows contain each crash period
- [x] Timing harness: `python -m bt.rolling --bench` covering about 600 starts × 6 variants × 5 rules. **Target: under 30 s.** Print the time spent in each stage.
- [x] Tests:
  - [x] Rolling results for one start date match a single `simulate()` call
  - [x] Window count matches the expected number of valid month-ends
  - [x] Percentiles are monotonic (p5 ≤ p25 ≤ … ≤ p95)
  - [x] Crash-overlap counts are correct on a synthetic calendar

> Reality check: because data history varies, Nasdaq-based variants get roughly 254 20-year windows and roughly 134 30-year windows (^NDX begins in 1985). Variants that use the Developed ex-US FF proxy (from 1990) get even fewer. These windows overlap heavily, so the UI has to make that clear.

**Phase 4 notes (2026-12-08):**
- `bt/rolling.py`: `window_tensor` (strided windows), `run_rolling`, `percentile_table`, `crash_overlap` (windows, date range, roughly independent windows, windows touching each crash), `default_rules`, and the `--bench` CLI.
- **Drawdown in rolling runs is now exact and daily.** Within a month the holdings are fixed, so the daily NAV is the start-of-month holdings times each fund's within-month growth. `max_drawdown` is the daily figure and `max_drawdown_monthly` is kept alongside. A test checks it against `daily_path` for single runs.
- Benchmark, 6 variants × 5 default rules: 20-yr windows 10,230 runs in 3.6 s, 30-yr windows 6,630 runs in 3.9 s. **About 7.5 s total, so numba isn't needed.**
- Window counts and overlap:

  | variant | 20-yr windows | ~independent | 30-yr windows | ~independent |
  |---|---|---|---|---|
  | 100_voo | 947 (from 1928) | 4 | 827 | 3 |
  | 100_qqq / 100_tqqq | 254 (from 1985) | 2 | 134 | 1 |
  | with AVDV or VYMI | 197 (from 1990) | 1 | 77 | 1 |

  For those portfolios with 30-yr windows, all 77 windows include the dot-com crash, the GFC and COVID. The UI must make this obvious.
- Single-fund variants give identical results for every rule, as expected. The UI can collapse them.
- Tests: 280 offline and 7 network (including the 30 s budget test), all passing.

**Gate 4:** run `pytest` and the benchmark, summarize, wait for go-ahead.

---

## Phase 5: Streamlit UI (`app.py`)

- [x] Data loading wrapped in `@st.cache_data` (keyed on settings plus the cache file modification time), with LETF parameters as cache keys so changes recompute
- [x] **Sidebar**
  - [x] Portfolio multi-select (from the YAML)
  - [x] Rule multi-select, plus parameters: calendar frequency, band abs/rel, hybrid k
  - [x] Contribution schedule: initial, monthly, yearly step
  - [x] Single-run start date and horizon in years, plus the rolling window length (20/30)
  - [x] LETF assumptions: expense ratio, borrow spread, borrow-rate fallback
- [x] **Tab 1: Single run**
  - [x] Value chart with a log-scale toggle and a total-contributed line
  - [x] Drawdown chart (unit index, from the daily path)
  - [x] Weights-over-time stacked area chart for the selected portfolio and rule
  - [x] Summary metrics row: final value, contributed, multiple, IRR, max DD
- [x] **Tab 2: Rolling**
  - [x] Percentile table with variants as rows
  - [x] Box or fan chart of final value / contributed
  - [x] Scatter: median outcome (x) vs. 5th-percentile outcome (y), one point per variant × rule
  - [x] Overlap warning: window count per variant and the number of windows containing each crash
- [x] **Tab 3: Leverage drift**
  - [x] Effective leverage over time, one line per rule, for a chosen portfolio and start date
  - [x] Distribution of peak effective leverage across rolling windows, per rule
  - [x] TQQQ weight over time vs. its target, which shows how far `buy_only` drifts
- [x] **Tab 4: Data check**
  - [x] Each spliced series with vertical lines and labels at its proxy boundaries
  - [x] TQQQ sim vs. actual chart and the tracking-difference numbers from Phase 1
- [x] Footer: "Historical simulation, not a forecast or advice."
- [x] Manual check: `streamlit run app.py` loads with no errors, each tab renders with the default selections, and changing an input triggers a recompute

**Phase 5 notes (2026-12-08):**
- `app.py` holds only wiring and layout. The figure builders are in `bt/charts.py`, which has no Streamlit imports and is unit-tested.
- Caching: `get_market` (cache_resource) is keyed on the LETF assumptions plus the cache files' latest modification time. Rolling and single-run results (cache_data) are keyed on every input. Changing the LETF settings in the sidebar rebuilds the simulated TQQQ history and recalibrates everything downstream.
- Chart rules (from the dataviz guidance): every rule, portfolio and fund keeps a fixed palette color whatever is selected. 2px lines, no charts with two y-axes, log axes labelled 1-2-5, colors that work in light and dark themes. The scatter adds symbols and text labels as a second cue, and its symbols get their own legend.
- Single-fund portfolios show once in the Rolling tab, as "Any rule (single fund)", because every rule gives the same result.
- Extras beyond the spec: an Allocations table in the sidebar, a CSV download of all rolling windows, and the window/crash overlap table.
- Checked visually in Chrome (dark theme), all four tabs. Fixed: glaring gridlines, cluttered log ticks, unreadable scatter labels, raw metric names in table headers.
- Cold start is about 15 s in the browser (imports, then the rolling run, because Streamlit runs every tab's code on each load). Changing inputs afterwards is fast thanks to caching. Phase 6 could compute the Rolling tab only when it's opened.
- Palette validator not run: Node.js isn't installed. The palette is the skill's documented reference palette, already validated.
- Tests: 293 offline and 8 network, all passing. The network suite includes a headless `AppTest` run of `app.py` with input changes and an invalid start date.

**Gate 5:** run `pytest`, take screenshots or do a walkthrough, summarize, wait for go-ahead.

---

## Phase 6: Performance pass and README

- [x] Profile the rolling run (`cProfile` / `line_profiler`) and fix the top hot spots
- [x] If it still takes over 30 s, use `numba.njit` for the inner monthly loop and the `buy_only` water-fill (not needed: about 3.7 s, so numba is now commented out in requirements)
- [x] Cache rolling results in `st.cache_data`, keyed on all inputs
- [x] Remove debug-mode invariant checks from hot paths, or put them behind a flag
- [x] README: what the tool is, setup in PowerShell, run instructions, how to add a portfolio or swap a proxy, the list of assumptions and limitations (proxies, constant dividend yields, no taxes or costs, nominal dollars, overlapping windows)
- [x] Final: full `pytest`, `pytest -m network`, benchmark time, and `streamlit run app.py` all succeed

**Phase 6 notes (2026-12-08):**
- Profiled the rolling run with cProfile and fixed the hot spots:
  - **IRR:** Newton is now seeded with each run's time-weighted rate, and `exp(-t·log1p(r))` replaces `pow`. 0.88 s → 0.25 s.
  - **Single-fund portfolios:** simulated once and the result copied to every rule (they're identical). 30 → 22 batches.
  - **Daily drawdown:** vectorized across months in small chunks that stay in CPU cache. A benchmark showed 40k-element chunks are about 3× faster than 4M. 1.4 s → 0.65 s.
  - **Result:** 20-yr windows 3.6 s → 2.0 s, 30-yr 3.9 s → 1.7 s (6 variants × 5 rules, 16,860 runs).
- App cold start: headless 11.5 s → 3.9 s.
  - **Lazy tabs:** `st.tabs(key=..., on_change="rerun")` plus `tab.open`, so only the visible tab computes. The Rolling tab costs about 3.7 s on first open, then it's cached.
  - **Lazy scipy:** scipy is now imported only inside the rare `brentq` fallbacks, which saves about 1.9 s of import time.
- The rolling path already runs `simulate(check=False)`. Single runs keep the invariant checks, which are cheap.
- `README.md`: purpose, PowerShell setup, running the app, tab guide, CLI tools, how to change portfolios, proxies and LETF assumptions, rule definitions, assumptions and limitations, and project layout.
- Final checks: `pytest` 296 passed, `pytest -m network` 8 passed (including the headless app run that visits all four tabs), `python -m bt.rolling --bench` about 3.7 s total, and `streamlit run app.py` healthy with HTTP 200.

**Gate 6:** final summary.

---

## Phase 7: UI redesign ("Engineering paper")

Chosen with the user from three HTML mockups: pages by question, a portfolio builder, technical terms kept as labels with plain-language hover help, auto-written takeaways, and the "Engineering paper" look.

- [x] **Navigation:** `st.navigation` with one page per question (Portfolios · What if I'd started in…? · How do all start dates compare? · Leverage creep · Data and assumptions). The sidebar keeps only "Your plan"; each page has its own controls.
- [x] **Portfolio builder** (`ui/page_portfolios.py`): one portfolio at a time with fund descriptions, weights, mix bar, effective leverage and a 100% check (with rescale); New, Duplicate, Rename, Delete; Save to `config/portfolios.yaml` (validated, atomic) or Discard.
- [x] **Explanations:** `bt/glossary.py` (metric, term and rule help, shown on hover/focus and as `help=` on inputs), one-line hints for every selected rule, fund `label`s in `settings.yaml`.
- [x] **Takeaways:** `bt/narrative.py` writes one paragraph per page from the computed numbers.
- [x] **Theme:** `.streamlit/config.toml` (light "paper" and dark "blueprint", Barlow / Barlow Semi Condensed), `ui/style.css` (condensed tabular numerals, dotted-underline terms, graph-paper chart backgrounds), and a new `SERIES` palette with ≥3:1 contrast on both surfaces.
- [x] Tests: glossary, narrative, portfolio helpers, HTML builders, palette contrast, an offline headless test of the builder, and the network `AppTest` rewritten for pages.

**Phase 7 decisions (defaults chosen where the brief was silent):**
- Builder edits apply to every page immediately (session copy) and reach the file only on **Save**. Portfolios that don't add up to 100% are left out of the results pages, with a warning naming them.
- Rule settings (calendar frequency, bands, hybrid k) sit in a "Rule settings" popover next to the rule pills and are shared by every page; the start month, horizon and window length are shared too.
- The LETF cost inputs moved from the sidebar to the Data and assumptions page (they still apply everywhere).
- The results table drops the Contributed column (it's identical for every rule); the amount is in the caption and the takeaway. A single-fund portfolio shows one "Any rule (single fund)" row.
- The app opens on "What if I'd started in…?" with the first portfolio selected; the builder also opens on it.
- Portfolio display names and notes were not added (not chosen); names stay as in the YAML.
- `config/portfolios.yaml` ships only example portfolios (`100_voo`, `100_qqq`, `100_tqqq`), and the contribution defaults are generic (1000 / 100 / +10). Build your own mixes on the Portfolios page.
- Dark mode is a blueprint variant of the same theme (not in the mockup). Selected pills use body-colored text because the dark primary is too dim as text.

**Phase 7 notes (2026-12-08):**
- Checked in the browser at 1440 px in light and dark mode: What if…, Portfolios and start-dates pages, hover help on table headers.
- Tests: `pytest` 336 passed (was 296), `pytest -m network` 8 passed, including the headless app run across all pages.
- Bug fixed: IRR came back NaN for near-total losses (`100_tqqq` starting 1988-90 lost ~99.97% in 2000-02). The bracketed fallback overflowed at -99%/month; it now brackets from -50%/month first. Regression test added.

**Gate 7:** run `pytest` and `pytest -m network`, walk through the pages, summarize, wait for go-ahead.

---

## Reference: data availability (approximate, check against the downloaded data)

| Fund | Real data from | Proxy chain | Proxy history from |
|------|---------------|-------------|--------------------|
| VOO | ~Sep 2010 | SPY (~Jan 1993) → ^SP500TR (1988) → ^GSPC + yield | 1927+ |
| QQQ | ~Mar 1999 | ^NDX + yield | ~Oct 1985 |
| QQQM | ~Oct 2020 | QQQ → ^NDX + yield | ~Oct 1985 |
| TQQQ | ~Feb 2010 | 3x simulated ^NDX TR | ~Oct 1985 |
| AVUV | ~Sep 2019 | FF US small value | 1926 |
| AVDV | ~Sep 2019 | FF Dev ex-US small value | ~Jul 1990 |
| VYMI | ~Feb 2016 | FF Dev ex-US big value | ~Jul 1990 |
| Borrow rate | n/a | FRED DTB3, then the config constant | 1954 |

## Out of scope (for now)

Taxes, transaction costs, bid/ask spreads, inflation adjustment, withdrawals, intra-month contribution timing, and forecasting or Monte Carlo.
