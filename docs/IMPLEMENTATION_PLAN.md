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
| D8 | Are dollars nominal or real? | Nominal by default. A real (CPI-adjusted) mode is added in Phase 8; see D12–D14. |
| D9 | How is the S&P 500 total return built before SPY? | Chain VOO → SPY → `^SP500TR` (from 1988) → `^GSPC` + config dividend yield. This is a small extension of the spec. Set `use_sp500tr: false` to follow the spec literally. |
| D10 | What proxy does VYMI use? | Ken French Developed ex-US **big-value** (`BIG HiBM`). Swappable in config. |
| D11 | When does `calendar` rebalance? | On start-date anniversaries (every 1, 3 or 12 steps), not on calendar quarter or year ends, so every rolling start date is treated the same. *(Added in Phase 2.)* |

### Decisions for Phases 8–14 (confirm or change before each phase starts)

| # | Question | Recommended default |
|---|----------|---------------------|
| D12 | Which inflation series? | FRED `CPIAUCNS` (CPI-U, not seasonally adjusted, monthly from 1913). FRED labels each month by its first day; the value for month M is used for M's month-end label. Trailing months not yet published are filled at `inflation.fallback` (2.5%/yr) and flagged in the UI. *(Added in Phase 8: a month missing inside the series, such as October 2025, which BLS never published because of the government shutdown, gets a geometrically interpolated CPI level instead, so the known change across the gap is kept. The gap month and the month after are flagged as interpolated.)* |
| D13 | What does "real" mean? | Real mode deflates every monthly return by that month's CPI change *before* the engine runs, so the engine and rules don't change. The plan's amounts are then read as constant purchasing power at the start date: in nominal terms, contributions and the yearly step rise with inflation. Results are in **start-date dollars**. Nominal mode is unchanged and stays the default. |
| D14 | How is inflation applied within a month (for daily drawdowns)? | Each month's inflation is spread evenly (geometrically) across that month's trading days. |
| D15 | Which funds are added? | Unlevered: VTI, VT, VXUS, VEA, VWO, BND, TLT. Leveraged long: SSO (2× S&P 500), UPRO (3× S&P 500), QLD (2× Nasdaq-100), TMF (3× long Treasury). Inverse: SH (−1× S&P 500), SPXU (−3× S&P 500), PSQ (−1× Nasdaq-100), SQQQ (−3× Nasdaq-100). Adding another fund later should only need a `settings.yaml` entry. |
| D16 | What are the proxies for the new unlevered funds? | Prefer the same index's older Vanguard mutual fund from Yahoo (adjusted close includes distributions), then Ken French: VTI → VTSMX → FF US market (`Mkt-RF + RF`, 1926). VXUS → VGTSX → FF Developed ex-US market (1990). VEA → VDMIX/VTMGX → FF Developed ex-US market. VWO → VEIEX (1994; no daily FF emerging-markets data, so its history starts there). BND → VBMFX (1986). TLT → VUSTX (1986). VT → a daily-rebalanced blend of the VTI and VXUS chains at fixed weights from config (60/40), before VT's own data. All of these are config entries and swappable. |
| D17 | How are leveraged and inverse funds simulated before launch? | One generalized formula for any L (negative = inverse): `r = L·r_idx − ER/252 + (1 − L)·borrow/252 − |1 − L|·spread/252`. For L = 3 this equals the current TQQQ formula. The underlying is the total-return index (an inverse fund pays the dividends on its short). Each fund gets its own `borrow_spread`, calibrated against its real history like TQQQ in Phase 1. A day's simulated return is floored at −100% (the fund is wiped out and stays at 0). The S&P funds use the VOO chain as the underlying (back to 1928); TMF uses the TLT chain. Before DTB3 (1954) the borrow rate comes from FRED `TB3MS` (monthly, from 1934), then the config fallback. |
| D18 | What does "effective leverage" mean with inverse funds? | It stays the net figure Σ weightᵢ × leverageᵢ, which can now drop below 1 or below 0. The leverage page also shows gross exposure, Σ weightᵢ × \|leverageᵢ\|. Holdings still can't go negative: an inverse fund is held long. |
| D19 | What is the trading-cost model? | A proportional cost per dollar traded, on buys and sells: `c_i = commission_bps + half_spread_bps_i`. Constant over time and also applied in proxy periods. Starting values in `settings.yaml`: commission 0, half-spread 0.5 bp for the large, liquid funds (VOO, VTI, QQQ, etc.) and 3 bp for the smaller ones (AVUV, AVDV, VYMI, the leveraged and inverse funds). Check these against current quotes and record the date checked. |
| D20 | How are costs paid? | The rule computes trades ignoring costs. The engine then scales the buys down so that buys plus costs equal the contribution plus net sale proceeds. Rules keep their sign guarantees (`buy_only` still never sells). Costs lower holdings and NAV; they are not an investor cash flow. |
| D21 | How is a withdrawal phase laid out? | A plan has accumulation years, then withdrawal years (either may be 0). Contributions stop when withdrawals begin. The rolling window length is the sum of both. Withdrawals are taken monthly at the step, in place of the contribution. |
| D22 | How big are withdrawals? | Two strategies. `fixed_rate` (default 4%): x% of the value when withdrawals start, then that dollar amount raised by CPI on each anniversary (the "4% rule"; needs Phase 8 CPI in both modes). `percent_of_value`: x%/yr of the value at the last anniversary, paid in 12 parts. |
| D23 | How does each rule sell for a withdrawal? | `none`: pro-rata to current holdings. `calendar` / `band`: full rebalance to target on the reduced total when due or breached, otherwise pro-rata. `buy_only` becomes sell-only: a reverse water-fill that sells the most overweight fund first and never buys. `hybrid`: its `k × target` sells first, then the reverse water-fill. With costs, sales are grossed up so the net equals the withdrawal. |
| D24 | What happens when a portfolio runs out? | The withdrawal takes whatever is left, the run is marked depleted, and its depletion month is recorded. Value stays 0, NAV is frozen, and weights are NaN after depletion. The weights-sum-to-1 invariant applies to live runs only. |
| D25 | When in the month do contributions happen? | `month_end` (current behaviour, default) or day N (1–28): the step is the first trading day on or after day N. The whole step moves (returns → contribution → rule), so there are still 12 steps a year and calendar anniversaries still count steps. Semi-monthly or bi-weekly schedules are not included. |
| D26 | Which account types? | `tax_deferred` (default: no tax, identical to the current results) or `taxable`. |
| D27 | How are taxable accounts taxed? | Dividends: a monthly drag of `dividend_yield_i × dividend_rate / 12`, using a per-fund `dividend_yield` from config (default rate 15%). Realized gains: average-cost basis per fund, one `capital_gains_rate` (default 15%), net losses carried forward. Tax is paid on each anniversary by selling (the D23 withdrawal path); the gain realized by that sale is taxed the following year. The final value is shown both before and after a full-liquidation tax. *(Phase 13: the tax is paid out of the anniversary step's cash, so a contribution covers it first and only a shortfall is sold. Reinvested dividends add to the basis after tax, so they aren't taxed twice. Trading costs count in the basis and the proceeds. Gains realized after the last bill are settled with the liquidation tax.)* |
| D28 | Is tax on real or nominal gains? | Nominal, as in law. In real mode the cost basis is deflated each month, so inflation raises taxable gains. |
| D29 | How does Monte Carlo generate futures? | A stationary block bootstrap (mean block 12 months) of whole historical months, sampled jointly across funds and CPI, so cross-fund correlation and the inflation link are kept. The sample pool is the months where every fund in the portfolio has data. Sampling whole months reuses their daily paths, so drawdowns stay daily. |
| D30 | How many paths, and how is the page labelled? | 2,000 paths by default, with a fixed seed from config for repeatable results. Same metrics and percentiles as the rolling page, plus a fan chart. Labelled "Resampled history, not a forecast." |
| D31 | Short-term gains and bond interest? *(Phase 13d)* | One ordinary income rate (default 22%) for short-term gains and for the `ordinary_share` of each fund's payouts (100% for bond, leveraged and inverse funds). Holding periods are FIFO, 12 monthly steps counts as long-term, and the basis stays average cost. BND and TLT use their actual payout history (12 × the median of the last 12 payments); every other fund keeps a constant yield. |

### Decisions for Phases 15–16 (proposed; confirm or change before each phase starts)

| # | Question | Recommended default |
|---|----------|---------------------|
| D32 | Which contribution schedules? | `monthly` (default, bit-identical), `semi_monthly` (two a month), `weekly` (the last trading day of each week) and `daily` (every trading day). |
| D33 | How big is each contribution? | The plan keeps its **monthly** amount, split evenly over that month's contribution days ($100 a month is about $23 a week). Every schedule has put in the same total by each monthly step, so a comparison shows timing and nothing else. |
| D34 | Which days does a month's money arrive on? | The days **leading up to** that month's step, as if invested as it is earned. The start date is unchanged (lump sum plus the first month's amount), and nothing is added after the last contribution step. So more frequent means earlier: daily money arrives about half a month sooner on average. Spreading it over the days *after* the step would make it later and flip the sign of the result. Semi-monthly = the step plus the 15th for a month-end step; a day-N step pairs with day N + 15 (N ≤ 13), day N − 15 (N ≥ 16), or month-end (N = 14, 15). |
| D35 | Do rules run on every contribution? | Between monthly steps a rule only **places** the money: `none` / `calendar` / `band` split it by target, `buy_only` / `hybrid` water-fill it. Checks that sell (calendar dates, bands, `k × target`) stay monthly, so a comparison isn't mixed up with checking more often. |
| D36 | What stays monthly? | Withdrawals, tax bills, the yearly raise, Monte Carlo sampling, and every result reported by month. |
| D37 | How does IRR see contributions inside a month? | Each month's money counts as one cash flow on its average day. The error should be far below 0.001%/yr; a test checks it against the exact daily cash flows. |
| D38 | Which kind of forecast comes into scope? | One kind: resampled history **shifted to a return assumption** the user sets or accepts. Volatility, crashes and the links between funds still come from history. The amended scope is in 16a. |
| D39 | What is an assumption? | A compound yearly return in actual dollars for each group (stocks, bonds, long Treasuries), plus T-bills and inflation. Every fund takes its group's number, so QQQ gets the same as VOO: its 14.9%/yr since 1985 isn't assumed to repeat. Any fund can be overridden. |
| D40 | What are the starting numbers? | Bonds, long Treasuries, T-bills: today's yields from FRED (`GS10` 4.97%, `GS20` 5.37%, `TB3MS` 4.12% in Nov 2026). Inflation: the 10-year breakeven (`T10YIE`, 2.1%). Stocks: the S&P chain's real return since 1928 (5.9%) plus that inflation, about 8.1%. The valuation-based alternative (1 / CAPE = 2.6% real, about 4.8%) is offered as a preset, not the default: see the evidence in Phase 16. |
| D41 | What about leveraged and inverse funds? | They follow from the numbers above and can't be set on their own: yearly log return changes by `L × (the underlying's change) + (1 − L) × (change in the T-bill rate)`. |
| D42 | Where do forecasts show? | Only on "What might happen?", behind a switch: **As in history** (default, unchanged) or **My assumptions**. Every other page stays purely historical. |

### Decisions for Phase 17 (confirmed 2026-12-16)

| # | Question | Decision |
|---|----------|----------|
| D43 | Where is the public site hosted? | Streamlit Community Cloud, from `main` of this repo. Free; sleeps after 12 hours without visitors. |
| D44 | Where does the public site's data come from? | A private GitHub repo. A scheduled job there refreshes every series and publishes one `snapshot.zip`; the site only reads that file and never contacts Yahoo, FRED or Ken French. Local use keeps downloading as before. |
| D45 | How do visitors keep their portfolios? | Edits last for the visit; they can download them as a YAML file and upload it later. Nothing a visitor does writes to the server's config. |
| D46 | What turns public mode on? | The environment variable `BT_PUBLIC=1` (a Streamlit secret on the host). Unset means exactly today's behavior. |
| D47 | What limits protect the shared server? | `public` in `settings.yaml`: 2,000 Monte Carlo paths, 6 portfolios, 3 cached markets, and heavy runs take turns. |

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

## Phases 8–14: overview

Order and reasons:

1. **Phase 8, inflation** comes first (as requested). Withdrawals (CPI-indexed amounts), taxes (nominal basis in real mode) and Monte Carlo (CPI sampled with returns) all build on it.
2. **Phase 9, more funds** is mostly data work, but inverse funds bring negative leverage. That should be in place before costs, taxes and Monte Carlo are built on the fund list.
3. **Phase 10, trading costs and bid/ask spreads** share one engine hook (the trade step).
4. **Phase 11, withdrawals** adds the selling path that taxes reuse.
5. **Phase 12, contribution timing within the month** changes how steps are dated. It's independent, so it can move.
6. **Phase 13, taxes** needs costs, withdrawals and inflation.
7. **Phase 14, Monte Carlo** comes last so it picks up every feature above through the shared engine.

Every phase starts by updating `docs/SPEC.md` for its feature and ends by updating the README's assumptions list and any `AGENTS.md` convention it changes. Each new feature has an "off" setting that reproduces the previous results exactly, and that equivalence is tested. All new assumptions go in `config/settings.yaml`.

---

## Phase 8: Inflation adjustment (real dollars)

### 8a. Data (`bt/data.py`)
- [x] `settings.yaml`: `inflation: {fred_series: CPIAUCNS, fallback: 0.025}` (D12)
- [x] `load_cpi()`: cached like DTB3. Map FRED's month-start labels to month-end labels with `month_end_label`.
- [x] `monthly_inflation(cpi, index)`: monthly CPI change on the engine's month-end index. Fill unpublished trailing months at the fallback rate and return which months were filled.
- [x] `python -m bt.data --refresh` also downloads and reports CPI

### 8b. Real returns (`bt/engine.py`, `bt/rolling.py`)
- [x] `MarketData` gains an `inflation` series and a `real()` method that returns a deflated copy: monthly `(1 + r) / (1 + π) − 1`, and daily returns deflated by `(1 + π_m)^(1/n_days)` (D13, D14)
- [x] The LETF simulation keeps using nominal borrow rates: deflation happens after the fund returns are built
- [x] Valid start dates don't change (CPI starts in 1913, before every fund)
- [x] The rolling runner and `run_single` accept `real: bool` and pass it through. The engine and rules don't change.

### 8c. UI
- [x] "Your plan" sidebar: a Nominal / Real (start-date dollars) toggle, added to `ui.state.PERSISTED` and to every cache key
- [x] Axis titles, table captions and metric labels say which kind of dollars they show
- [x] `bt/glossary.py`: "Real (inflation-adjusted)", "CPI", "Start-date dollars"
- [x] `bt/narrative.py`: in real mode, the takeaway says so and quotes the window's cumulative inflation
- [x] Data and assumptions page: CPI chart with yearly inflation, plus a note listing any fallback-filled months

### 8d. Tests
- [x] Zero inflation: real results equal nominal results exactly (single run and rolling)
- [x] An asset whose return equals inflation every month has a flat real NAV
- [x] Constant series: real IRR = (1 + nominal IRR) / (1 + π) − 1
- [x] FRED month-start labels map to the right month-end labels
- [x] Unpublished trailing months are filled at the fallback rate and flagged
- [x] Deflated daily returns compound to the deflated monthly return
- [x] Network: `CPIAUCNS` downloads and starts in 1913-01

**Gate 8:** run `pytest` and `pytest -m network`, report real vs. nominal median outcomes for the example portfolios, wait for go-ahead.

- [x] Gate 8 run (2026-12-10): 357 offline + 10 network tests pass. Real vs. nominal medians reported in the phase summary.

---

## Phase 9: More funds (unlevered, leveraged and inverse)

### 9a. Data and proxies (`config/settings.yaml`, `bt/data.py`)
- [x] Add the D15 funds with labels, leverage factors and a `category` (US stocks, international stocks, bonds, leveraged, inverse). *(The international category is named "International and global stocks" so VT fits it.)*
- [x] Add the D16 proxy chains. Check each mutual fund ticker on Yahoo and each FF dataset and column name with `get_available_datasets()`, and record the real first dates. *(Checked 2026-12-10. VDMIX is no longer on Yahoo, so VEA uses VTMGX (from 1999-08). FF market: `F-F_Research_Data_Factors_daily` and `Developed_ex_US_3_Factors_Daily`, columns `Mkt-RF` + `RF`.)*
- [x] FF market proxies: build the market return as `Mkt-RF + RF` (both in percent, so divide by 100)
- [x] VT before launch: a new `blend` source type that combines other chains' daily returns at fixed config weights (daily rebalanced). It records a boundary like any other link.
- [x] Borrow rate before 1954: splice FRED `TB3MS` (monthly, forward-filled to daily) under DTB3, then the fallback (D17)

### 9b. Generalized LETF simulation (`bt/letf.py`)
- [x] Generalize `simulate_letf` to any L with the D17 formula. TQQQ's history must not change (regression test).
- [x] Floor daily returns at −100%. Once a simulated fund hits 0 it stays at 0.
- [x] `letf` config: one entry per leveraged or inverse fund (underlying chain, leverage, expense ratio, `borrow_spread`)
- [x] Generalize `validate_tqqq` to `validate_letf(fund)` and the CLI to `python -m bt.letf --validate [FUND|all]`
- [x] Calibrate each fund's `borrow_spread` to zero its tracking difference since launch. Record each value, the date and the reason in `settings.yaml`.

### 9c. Engine and UI
- [x] Effective leverage can now be negative. Add gross exposure (D18) to `RunResult` and to the rolling results.
- [x] Check every rule with a negative-leverage fund in the mix. Holdings stay non-negative, since inverse funds are held long.
- [x] Portfolio builder: fund picker grouped by category, with each fund's label, leverage and first real date
- [x] Leverage page: gross exposure next to net, and a note when a portfolio has inverse funds
- [x] Data and assumptions page: tracking table and charts for every simulated fund, not just TQQQ
- [x] Add a color for every new fund to the `SERIES` palette. Keep the ≥3:1 contrast test passing on both surfaces.
- [x] Glossary: "Inverse fund", "Gross exposure", and a short note on daily-reset decay
- [x] Add the new funds to the data availability table at the end of this plan, with the dates actually observed

### 9d. Tests
- [x] L = −1 with zero costs gives exactly the negative of the index return
- [x] The generalized formula equals the old one for L = 3
- [x] The −100% floor holds, and a wiped-out fund stays at 0
- [x] The blend source equals the weighted sum of its parts each day
- [x] The TB3MS splice fills only dates before DTB3 begins
- [x] Net and gross effective leverage are correct on a portfolio with an inverse fund
- [x] Rule property tests rerun with negative leverage factors in the mix
- [x] Network: each new fund's chain downloads and splices, and each simulated fund tracks its real fund within ~1%/yr after calibration

**Gate 9:** run `pytest` and `pytest -m network`, report each simulated fund's tracking difference and the chosen spreads (a hard stop like Gate 1), wait for go-ahead.

- [x] Gate 9 run (2026-12-10): 418 offline + 21 network tests pass. Spreads and tracking differences reported in the phase summary and recorded in `settings.yaml`.

---

## Phase 10: Trading costs and bid/ask spreads

### 10a. Model (`config/settings.yaml`, `bt/engine.py`)
- [x] `costs: {commission_bps: 0, half_spread_bps: {VOO: 0.5, ...}}` with the D19 starting values and the date they were checked *(Tried 2026-12-10, but the market was closed and Yahoo's after-hours bid/ask was unusable (e.g. TQQQ 39 bp), so `checked: null` and the UI says the spreads are unverified estimates. A `default` entry covers funds added later.)*
- [x] After `rule.apply`, the engine applies costs (D20): proceeds from sales are reduced by `c_i`, and buys are scaled so that buys × (1 + c_i) = contribution + net proceeds. Keep this batched, with no per-run loops.
- [x] Track costs paid per step in `RunResult` (`costs[n_runs, n+1]`) and cumulative costs *(Also `sold[n_runs, n+1]`, for turnover = dollars sold per year ÷ average value. Costs are also charged on the t=0 purchase.)*
- [x] Rolling results add total costs and costs as a share of final value
- [x] With all costs at 0, results equal the current engine's exactly

### 10b. UI
- [x] Data and assumptions page: a commission input and an editable half-spread table per fund (both in every cache key)
- [x] Results tables: a "Costs paid" column. The takeaway notes which rule traded the most.
- [x] Glossary: "Bid/ask spread", "Trading costs", "Turnover"

### 10c. Tests
- [x] Zero costs reproduce the current results exactly (single run and rolling)
- [x] `none` with spread c invests exactly cash / (1 + c)
- [x] Hand-checked example: the cost equals Σ cᵢ × |tradeᵢ|
- [x] `buy_only` still never sells, and `hybrid` still sells only funds above `k × target`, with costs on
- [x] Weights still sum to 1, and holdings are never negative
- [x] Monthly `calendar` pays more in costs than `buy_only` on a volatile synthetic path
- [x] The rolling run still matches single runs with costs on, and the benchmark stays within budget

**Gate 10:** run `pytest` and the benchmark, report how much costs change the rule ranking, wait for go-ahead.

- [x] Gate 10 run (2026-12-10): 505 offline + 21 network tests pass. Benchmark 2.6 s with costs vs. 2.3 s without. At the D19 rates no rule's median-multiple rank changes in four multi-fund mixes (20-yr windows); at 10× those rates only UPRO/TMF's band and monthly-calendar rules swap 4th and 5th. Details in the phase summary.

---

## Phase 11: Withdrawals

### 11a. Schedule and engine
- [x] Extend `ContributionSchedule` (or add a `Plan`) with `accumulate_years`, `withdraw_years`, `withdraw_strategy` and `withdraw_rate` (D21, D22) *(`ContributionSchedule` gains `withdraw_years`, `withdraw_strategy` and `withdraw_rate`. The accumulation years are the run length minus the withdrawal years, so they can't disagree with `years` / `window_years`; the UI passes A + W. Withdrawal steps are n − 12W … n − 1, and with A = 0 the first withdrawal is netted out of the lump sum on the start date.)*
- [x] `fixed_rate`: the amount is set from the value at the first withdrawal step, then raised by CPI each anniversary (from Phase 8, in both modes) *(Amounts are actual dollars in both strategies; real mode restates them in start-date dollars, so with A = 0 a real run is the nominal run divided by the CPI path. `fixed_rate` without CPI is refused.)*
- [x] The engine passes negative cash to the rule during withdrawal steps. Units are redeemed at NAV. The investor cash flows used for IRR become positive.
- [x] Depletion (D24): take whatever is left, mark the run depleted, record the month, freeze NAV, and set weights to NaN afterwards *(A withdrawal that would leave less than $1e-6 + 1e-12 × value counts as running out, so float dust never leaves an empty live run. With costs, "what's left" is the net liquidation value.)*
- [x] With costs on, gross up sales so the net equals the withdrawal (D23) *(One factor per run on the rule's sales; if that would sell more of a fund than is held, the run sells pro rata instead. `RunResult.sold` now means rebalancing sales: while withdrawing, the sales beyond the withdrawal. So turnover doesn't count selling to pay withdrawals.)*

### 11b. Rules (`bt/rules.py`)
- [x] Each rule handles negative cash as in D23. Add `reverse_water_fill` (sell the most overweight fund first, never buy), vectorized like `water_fill`. *(Zero-target funds count as the most overweight and are sold first. The contribution path is untouched and bit-identical.)*
- [x] Update the `CLAUDE.md` invariants: `buy_only` never sells while contributing and never buys while withdrawing, and weights sum to 1 for live runs only

### 11c. Rolling, metrics, UI
- [x] New metrics: success rate (share of windows not depleted), years lasted, terminal value, lowest value, total withdrawn *(`success`, `years_lasted`, `lowest_value`, `total_withdrawn`, plus `retire_value` (value at the first withdrawal) and `depleted_at`. The terminal value is the existing `final_value`.)*
- [x] Rolling percentile tables include the new metrics when the plan has a withdrawal phase *(`success` is a 0/1 per window, so its column is the share of windows, not percentiles.)*
- [x] "Your plan" sidebar: a "Then withdraw" section (years, strategy, rate) *(Also the contribution years A, since D21 puts both in the plan. When it's on, the horizon slider and the window-length picker are replaced by the plan's A + W.)*
- [x] A new page, "Will it last?": success rate by withdrawal rate across start dates, and value paths with depleted runs highlighted *(Plus a success table per portfolio and rule. The rate sweep (`defaults.withdraw.sweep_rates`) stacks every (window, rate) pair into one batched simulation: `bt.rolling.success_by_rate`.)*
- [x] Glossary and narrative entries for withdrawals, success rate and depletion

### 11d. Tests
- [x] Zero withdrawal years reproduce the current results exactly *(Also checked against a snapshot taken before the change: every rule with and without costs, and rolling runs on real data in both dollar modes, are bit-identical.)*
- [x] Rules with negative cash: trades sum to the withdrawal, holdings stay non-negative, and sell-only never buys (randomized, many seeds)
- [x] `percent_of_value` never depletes *(On falling, volatile random markets. It can run out only on a near-total loss within one year, which is tested too.)*
- [x] Depletion: the right month is recorded, value stays 0, and the IRR cash flows are correct
- [x] `fixed_rate` amounts rise exactly with CPI
- [x] Total withdrawn equals the sum of the schedule for runs that never deplete

**Gate 11:** run `pytest`, report 4% rule success rates for the example portfolios over 30-year windows, wait for go-ahead.

- [x] Gate 11 run (2026-12-11): 760 offline + 23 network tests pass. 4% rule from a lump sum, 30-year windows (nominal and real give the same rates): 100_voo 88.9% of 827 windows, 100_qqq 100% of 134, 100_tqqq 20.1% of 134 (`python -m bt.rolling --withdraw`). Details in the phase summary.

---

## Phase 12: Contribution timing within the month

- [x] `settings.yaml` and "Your plan": `contribution_day: month_end | 1–28` (D25) *(`defaults.contribution_day`, plus `defaults.compare_days: [month_end, 1, 15]` for the What if comparison. Sidebar: a "Contribution day" selector, persisted and in every simulation cache key.)*
- [x] `prepare_market(..., step_day=N)`: step dates are the first trading day on or after day N of each month. Step returns are the compounded daily returns between consecutive step dates. Steps are labelled by their actual date. *(Built by `MarketData.for_day(N)` from the month-end market's daily data, which now keeps the unfinished last month (`_daily_all`), and memoized per day; `prepare_market(..., step_day=N)` is the same thing. A span's return counts only if the fund had data by the previous step, as a month-end return needs the previous month-end's price. Months whose step can't be known (day N before the data starts, or not reached yet) are left out, and days after the last step are dropped. `step_month` maps each step to its month: a day-27/28 February step can land on 1–3 March and still counts as February's. `step_label` / `span_labels` replace `month_end_label` wherever a step is meant. The month-end path is untouched.)*
- [x] Generalize `intramonth_growth` / `intramonth_max_drawdown` and `daily_path` from calendar months to the spans between steps *(Both use `market.span_labels`. `RunResult.step_day` lets `daily_path` pick the right market whichever one it's given. `crash_overlap` takes window ends from the step index instead of adding `MonthEnd(n)`.)*
- [x] Inflation (Phase 8) is applied per step span, pro-rata by trading days *(Each calendar month's CPI change is spread evenly (geometrically) over its trading days (`daily_inflation`); a span's inflation is the product over its days, so real step returns and real daily returns stay consistent, and fixed-rate withdrawals rise with span inflation. For the data's unfinished last month the daily rate assumes at least as many trading days as weekdays.)*
- [x] What if… page: a small comparison of the same plan with month-end, day 1 and day 15 contributions *(An expander, "Does the contribution day matter?": one rule (picker when several are selected), a row per day plus the plan's own day, with final value, change vs. month-end, IRR and max drawdown (years lasted and total withdrawn with withdrawals), and a takeaway from `narrative.contribution_days`. The start month is the same, so each run starts on that month's step.)*
- [x] Tests: *(`tests/test_timing.py`, 66 tests, plus a network AppTest scenario)*
  - [x] `month_end` reproduces the current results exactly *(Golden values computed with the Phase 11 engine (commit 5ad4897) on the synthetic data: rolling with costs, withdrawals, real and nominal, single runs and daily drawdowns. Also checked against a snapshot of real-data results taken before the change: 55 frames, all bit-identical.)*
  - [x] Step dates are trading days on or after day N, with 12 per year *(Plus: February spilling into March, months that can't be known, a long market closure, the unfinished span dropped.)*
  - [x] Step returns equal the product of the daily returns in each span *(And the ratio of price levels at the two steps; a fund's first span; a wiped-out fund stays at 0.)*
  - [x] Rolling drawdowns still match `daily_path` for single runs *(Day 1, 15 and 28, nominal and real, every rule; the daily path also lands on the engine's NAV on every step date. Withdrawals, rate sweep, value paths and crash overlap on a contribution day too.)*
  - [x] Benchmark within budget *(`python -m bt.rolling --bench`: 1.5 s at month-end, 0.8 s with `--day 15` (separate processes; the scipy import lands in whichever runs first). Building a day's market takes 0.03 s.)*

**Gate 12:** run `pytest` and the benchmark, report how much the contribution day changes outcomes, wait for go-ahead.

- [x] Gate 12 run (2026-12-11): 826 offline + 24 network tests pass. Over 20- and 30-year windows the contribution day moves the median final value of single funds and unlevered mixes by less than 1% (100% VOO: −0.4% to +0.1% for day 1, 15 and 28). Single windows move more (100% VOO: 5th–95th percentile ±6–7% for day 1, ±2% for day 28) because the start and end dates move too. Threshold rules on 3× mixes are sensitive: 55/45 UPRO/TMF with the band rule ends a median 11–26% higher on day 1 or 28 than at month-end, nearly all from 2008–09. The 4% rule (30-year, 100% VOO) lasts in 88.3–88.9% of windows on every day. Rule rankings by median multiple only swap close neighbours. Details in the phase summary.

---

## Phase 13: Taxes

### 13a. Model (`bt/engine.py`, new `bt/tax.py`)
- [x] `settings.yaml`: `tax: {account: tax_deferred, dividend_rate: 0.15, capital_gains_rate: 0.15}` and a `dividend_yield` for every fund (D26, D27) *(A `tax.dividend_yield` table with a `default`, like the half-spreads. Yields are each fund's average distributions since launch, from Yahoo, 2026-12-11.)*
- [x] Track an average-cost basis per fund, batched `(n_runs, n_assets)`. Buys add to the basis, and sells remove the average cost and realize a gain or loss.
- [x] Dividend drag in taxable accounts: monthly `yield × dividend_rate / 12`, applied to the returns before the engine *(Multiplicative, so a wiped-out fund stays at 0 and real mode commutes with it. Daily paths and rolling drawdowns spread it over each step's days: `dividend_decay`.)*
- [x] Each year's realized gains, net of the loss carryforward, are taxed on the anniversary and paid by selling through the D23 path. The gain from that sale is taxed the next year. *(Netted against that step's contribution or added to its withdrawal; one `rule.apply` per step. Capped at 99% of the portfolio, the rest stays owed.)*
- [x] Real mode: deflate the basis each month (D28) *(Also the realized gains, losses carried forward and unpaid tax. Real mode therefore passes CPI to the engine whenever there is a tax plan: `step_inflation`.)*
- [x] Final liquidation: report value before and after tax on the remaining unrealized gains
- [x] Withdrawals (Phase 11) realize gains in taxable accounts too

### 13b. UI
- [x] "Your plan": account type. Data and assumptions page: tax rates and per-fund dividend yields.
- [x] Results: after-tax final value, taxes paid, and tax drag (%/yr). *(Tax drag = the same run's IRR with no tax minus the after-tax IRR, so each taxable run is simulated twice.)* The takeaway compares how much tax each rule triggers (selling rules vs. `buy_only`).
- [x] Glossary: "Cost basis", "Realized gain", "Tax drag", "Taxable vs. tax-deferred"

### 13c. Tests
- [x] `tax_deferred` reproduces the current results exactly *(Also checked against a snapshot of real-data results taken before the change: 170 frames, all bit-identical. A taxable account at 0% rates is bit-identical too.)*
- [x] `none` and `buy_only` (no sells while accumulating) pay only dividend tax
- [x] Hand-checked average-cost example: basis and realized gain after a buy-buy-sell sequence *(Plus an independent share-by-share simulation in plain Python that matches the engine.)*
- [x] A loss is carried forward and offsets the next year's gain
- [x] The liquidation tax equals the rate × max(0, unrealized gain − carryforward)
- [x] Real mode: zero real gain still pays tax on the nominal gain
- [x] Benchmark within budget

**Gate 13:** run `pytest` and the benchmark, report after-tax rule rankings in a taxable account, wait for go-ahead.

- [x] Gate 13 run (2026-12-11): 984 offline + 25 network tests pass. Five multi-fund mixes, 20-year windows, default rates (15%/15%), $1,000 plus $100 a month: the best rule by median multiple is the same before and after tax in every mix, and only neighbours swap. UPRO/TMF 55/45: hybrid 5.35× → 4.45×, yearly calendar 4.70× → 3.97×, buy-only 3.78× → 3.33×. Median tax drag is 0.87–1.66%/yr; sellers pay more (UPRO/TMF monthly calendar 1.66%, buy-only 1.12%). With a lump sum and no contributions, not selling moves up: in VTI/VXUS/AVUV/BND `none` / `buy_only` go from 3rd to tied 1st. The 4% rule on 100% VOO lasts in 83.4% of windows (88.9% without tax).

### 13d. Short-term gains and bond interest (added after the gate, at the user's request; D31)
- [x] Short-term gains: shares sold oldest first, short-term when held less than 12 steps, taxed at the ordinary rate. Short- and long-term gains and losses are netted against each other and carried forward separately. *(Average cost still sets the basis. Under FIFO the young shares left are always min(shares held, shares bought in the last 12 steps), so no lots need tracking.)*
- [x] Ordinary-income share per fund (bond, leveraged and inverse funds 100%) at `ordinary_rate` (22%)
- [x] Bond funds' actual payouts from Yahoo, through the proxy mutual funds (BND ← VBMFX from 1987, TLT ← VUSTX from 1986), on `MarketData.interest`; `FundTaxes.drag` becomes one value per run, month and fund
- [x] Data page: ordinary rate, ordinary-income share column, switch for actual bond interest
- [x] Tests: an independent lot-by-lot simulation, netting cases, holding-period edge, month alignment of the yields, rolling vs. single vs. rate sweep. With the new settings off, taxable results match the Phase 13 commit.
- [x] Also fixed an IRR bug that predates taxes: when Newton's method overflowed it counted as converged, so a few windows showed an IRR of −100% (e.g. $16,046 on $24,000). They now go to the root search.
- [x] Results, same mixes and 20-year windows: median tax drag rises by up to 0.06%/yr from short-term rates, 0.13%/yr from ordinary rates on payouts and 0.04%/yr from actual bond interest. 1,024 offline + 26 network tests pass. 100% BND: tax drag 0.64% → 0.93%/yr with contributions, 0.67% → 1.09%/yr for a lump sum. With contributions the best rule is unchanged in every mix. With a lump sum in VOO/BND 60/40, `none` / `buy_only` move from tied 4th to tied 1st of 6 with `hybrid` (the top five medians are within 1%). The 4% rule success rate on VOO stays 83.4%.

---

## Phase 14: Monte Carlo (resampled history)

### 14a. Sampler (new `bt/montecarlo.py`)
- [x] `bootstrap_months(pool, n_paths, n_months, mean_block=12, seed)`: stationary block bootstrap of month indices (D29). Vectorized: draw block starts and lengths for all paths at once. *(Each month starts a new block with probability 1/12, which is the same as drawing geometric lengths. Block starts are scaled uniforms rather than random integers, so one more month of data barely changes the paths.)*
- [x] Gather monthly returns, intra-month daily growth and CPI from the sampled indices, so the engine and drawdown code run unchanged *(`gather`. `intramonth_max_drawdown` now also takes a month index per run and step, and the simulate-and-measure step of `run_rolling` became `run_batch`, shared by both runners. `run_rolling` stayed bit-identical on real data: 16 settings, 135,000 rows. Bond funds' actual payouts are sampled too.)*
- [x] Sample pool: months where all of the portfolio's funds have data, with an optional "use history from" year *(Portfolios can end up with different pools: 100% VOO from 1928, 100% QQQ from 1985. The page points this out and names the year that gives them all the same months. With the same pool they run on the same paths.)*
- [x] Contribution timing (Phase 12), costs, withdrawals and taxes all work, because the sampler only replaces the returns tensor

### 14b. Runner, metrics, UI
- [x] `run_montecarlo(variants, rules, years, plan, n_paths, seed) -> DataFrame` in the same shape as `run_rolling`, so `percentile_table` is reused *(`path` in place of `start` / `end`. The sampling arguments are one hashable `Sampling`.)*
- [x] Fan chart: value percentiles (5/25/50/75/95) by month, plus the contributed line
- [x] Probability of reaching a target value, and the success rate when the plan withdraws *(Target = the value at the end of the plan, after tax in a taxable account, in the dollars chosen in Your plan. Without withdrawals, also the share of paths that end below what was put in.)*
- [x] A new page, "What might happen?", with the D30 label, the sampling assumptions (block length, pool dates) in plain words, and a reminder that it can only replay the past in a new order *(The run length is the shared horizon, or the plan's years with withdrawals. Paths, block length and seed are editable under Sampling settings. The metric picker and percentile table are now `ui.state.percentile_section`, shared with the start-dates page.)*
- [x] `settings.yaml`: `montecarlo: {n_paths: 2000, mean_block_months: 12, seed: 12345}` *(Plus `target_value: 100000`, the page's starting target.)*
- [x] Results cached on every input, including the seed

### 14c. Tests
*(`tests/test_montecarlo.py`, 50 tests, plus chart, narrative and glossary tests and two network tests)*
- [x] The same seed gives identical results, and a different seed gives different ones
- [x] Each sampled block is a run of consecutive historical months, wrapping at the end of the pool
- [x] A block length of 1 gives independent months: the lag-1 autocorrelation of sampled returns is ≈ 0 on a synthetic trending series
- [x] Joint sampling keeps the cross-fund correlation (synthetic, with a tolerance)
- [x] The average sampled return ≈ the pool average (statistical tolerance)
- [x] Percentiles are monotonic, and drawdowns match `daily_path` for a sampled path *(A sampled path is laid out as a calendar of its own and run through the ordinary single-run engine. Also: feeding the sampler the rolling windows' own months reproduces `run_rolling` exactly, with costs, taxes, withdrawals, real dollars and a contribution day.)*
- [x] Timing: 2,000 paths × 30 years × 5 rules in under ~10 s *(2.7 s for a 4-fund mix, 9.6 s in a taxable account. It first took 16 s and 44 s: the IRR solver iterated every row until the slowest one converged. It now iterates only unfinished rows, with identical results, which also cut the rolling benchmark.)*

**Gate 14:** run `pytest`, `pytest -m network` and the benchmark, compare Monte Carlo percentiles with rolling-window percentiles, wait for go-ahead.

- [x] Gate 14 run (2026-12-11): 1,080 offline + 28 network tests pass. 30 years, $1,000 plus $100 a month, 2,000 paths, 12-month blocks. IRR p5 / p50 / p95:
  - 100% VOO: 2.0 / 9.8 / 15.7% resampled, 7.5 / 10.6 / 13.9% across rolling windows.
  - 100% QQQ: 5.4 / 15.6 / 24.4%, against 12.0 / 13.3 / 15.0%.
  - UPRO/TMF 55/45, hybrid: 4.4 / 15.8 / 26.3%, against 13.5 / 16.8 / 18.7%.
  - 100% TQQQ: −13 / 21 / 50%, against 11 / 18 / 25%.

  The resampled range is much wider because rolling windows overlap so heavily: 134 QQQ windows hold about one independent 30-year stretch. The middle moves too. Every month counts equally here, while the first and last years of history (booms, for the Nasdaq) are in few rolling windows, so QQQ's resampled median is higher. The best rule by median is the same for UPRO/TMF (hybrid); in VOO/AVUV/TLT/TQQQ 40/15/15/30 yearly calendar (18.8×) edges hybrid (18.1×), the reverse of rolling (17.1×, 21.0×). The 4% rule on 100% VOO lasts in 83% of paths (82–84% across seeds), against 89% of windows.

  Block length matters moderately: 100% VOO's p5–p95 IRR range is 13.4 points with independent months, 13.6 with 12-month blocks, 12.0 with 60 and 11.2 with 120. Longer blocks keep more of each crash's recovery.

---

## Phase 15: Semi-monthly, weekly and daily contributions

**Approach.** The engine keeps its 12 steps a year, and contributions also arrive on days inside each month. The alternative, a daily engine, was rejected: 12 steps a year is built into the rules, tax years, withdrawals and Monte Carlo, and it would run rules 21 times as often, which changes results for a different reason.

**What to expect** (prototype, 2026-12-11: $1,000 plus $100 a month with a $10 yearly raise, 20-year windows, no costs). Monthly run through the new loop matches the engine to 14 digits. Change in final value against month-end, median and 5th–95th percentile:

| | Semi-monthly | Weekly | Daily |
|---|---|---|---|
| 100% VOO | +0.1% (−0.2 to +0.2) | +0.2% (−0.3 to +0.5) | +0.3% (−0.2 to +0.5) |
| UPRO/TMF 55/45, yearly calendar | +0.4% (+0.3 to +0.6) | +0.8% (+0.6 to +1.0) | +0.8% (+0.6 to +1.0) |
| UPRO/TMF 55/45, hybrid | +0.7% (−3 to +12) | +1.3% (−4 to +76) | +1.3% (−5 to +76) |

So the schedule hardly matters, and most of what's there is the half month's head start (D34). The exception is threshold rules on leveraged funds, where a small nudge moves a sale by a month. The page should say both.

### 15a. Contribution days (`bt/engine.py`, `config/settings.yaml`)
- [x] Update `docs/SPEC.md` first; remove "Semi-monthly or bi-weekly schedules are out of scope"
- [x] `ContributionSchedule.frequency` (default `monthly`) and `defaults.contribution_frequency`. It travels in the schedule, so every cache key picks it up.
- [x] `deposit_table(market, frequency)`: for each month of market data, the share of the month's amount arriving on each trading day (rows sum to 1), and how early it arrives on average. Memoized on the market; works with any contribution day. *(In a new module, `bt/deposits.py`, with the day loop; `ContributionSchedule` and `run_deposits` stay in `bt/engine.py`. A span with no contribution day gets its money on the step.)*

### 15b. Engine (`bt/engine.py`, `bt/rules.py`, `bt/tax.py`, `bt/metrics.py`)
- [x] `simulate(..., deposits=)` takes that table, the within-month growth table `intramonth_growth` already builds, and which market months each run goes through (`pos`, as in `intramonth_max_drawdown`). Rolling windows and Monte Carlo then work the same way. `monthly` passes nothing and takes today's code path. *(`Deposits` = the table, the daily growth and each run's market months. `DayLoop` walks the days.)*
- [x] `Rule.place(holdings, targets, cash)`: D35's placement, which never sells *(Runs are the last axis, (k, n_runs), unlike `apply`: 2 times faster or more.)*
- [x] Units are bought at that day's NAV. Holdings now change inside a month, so the engine tracks the daily drawdown itself, and `daily_path` uses the engine's daily values.
- [x] Trading costs on every contribution. They are per dollar, so frequency adds none; say so, since a fixed fee per order would.
- [x] Taxes: money added mid-month earns and is taxed on part of that month's dividend, and its basis is deflated for part of the month in real mode. Shares count as bought at the step that ends their month, so none turns long-term early. *(By trading days held. A tax bill is set against the money arriving on the step itself, so off monthly it leads to sales more often.)*
- [x] IRR dates each month's flow by the table's average day (D37): `irr` takes flow times per run
- [x] Pass it through `run_single`, `run_batch`, `success_by_rate`, `value_paths` and `montecarlo_paths`

### 15c. Speed
Monte Carlo, 2,000 paths × 30 years, 4 funds, one rule, daily contributions: the simple loop took 4 s for target-split rules and 19–23 s for `buy_only` / `hybrid`, far over budget.
- [x] Target-split rules a month at a time instead of a day at a time (prototype: 0.8 s) *(Not needed: one day loop for every rule, with the runs last, is fast enough, so there is one code path instead of two.)*
- [x] A water-fill without sorting for contributions inside a month (prototype: 3× faster, same answer to 1e-11). Monthly steps keep the current one, to stay bit-identical.
- [x] Budget: rolling benchmark under ~5 s on any schedule; Monte Carlo with 5 rules under ~15 s (tax-deferred), ~30 s (taxable). If it misses, weekly and daily start at 1,000 paths. *(Met, so paths stay at 2,000. Rolling benchmark 2.1 s at most. Monte Carlo, 4 funds, 30 years, 5 rules: daily 6.8 s tax-deferred and 18.4 s taxable; weekly 7.5 s and 17.2 s.)*

### 15d. UI
- [x] "Your plan": a **How often** selector (Monthly, Twice a month, Weekly, Daily) under the monthly contribution, persisted, with a caption giving the rough size of each contribution. Off monthly, "Contribution day" becomes "Monthly check day", because rules and withdrawals still run then.
- [x] What if… page: "Does the contribution day matter?" gains the four schedules, with a takeaway that separates the head start from the schedule *(A second table in the same expander. The "From the head start" column values the earlier arrival at the run's own IRR (`bt.metrics.head_start`).)*
- [x] Glossary and narrative; README and CLAUDE.md at the end

### 15e. Tests
- [x] `monthly` is bit-identical (the golden values in `tests/test_timing.py`, plus a real-data snapshot) *(48 real-data frames: rolling, Monte Carlo and single runs; month-end and day 15; nominal and real; both accounts; with and without withdrawals.)*
- [x] The table: shares sum to 1; the right number of days per schedule; holidays, short weeks, pre-1952 Saturdays; never outside its month's span
- [x] Total contributed by each step is the same on every schedule
- [x] An independent day-by-day simulation in plain Python matches, for every rule, with costs, taxes, real dollars, a contribution day and withdrawals
- [x] Constant daily return: the final value matches the closed form
- [x] `place` never sells and places all the cash; weights still sum to 1
- [x] Rolling matches single runs, and the engine's drawdown matches `daily_path`
- [x] Monte Carlo fed the rolling windows' own months still reproduces `run_rolling`
- [x] IRR against the exact daily cash flows; speed within budget; network AppTest scenario

**Gate 15:** run `pytest`, `pytest -m network` and both benchmarks, report how much each schedule changes outcomes by rule, wait for go-ahead.

- [x] Gate 15 run (2026-12-16): 1,230 offline + 29 network tests pass; `monthly` is bit-identical. Median change in final value against monthly, 20-year windows ($1,000 + $100 a month, no raise, no costs): 100% VOO +0.1% / +0.2% / +0.2% (twice a month / weekly / daily), 60/40 VOO/BND +0.1–0.2% / +0.3–0.4% / +0.3%, UPRO/TMF 55/45 +0.3% / +0.7–1.1% / +0.6–0.9%. Trading costs don't change the picture. The 5th–95th percentile range stays within about ±3% except for hybrid on UPRO/TMF (daily: −29% to +10%), where a sale moves to another month. That tail is luck, not an effect: it is −5% to +76% with a $10 yearly raise (what the prototype table above used), and swings as much for k between 1.3 and 1.6. The independent simulation matches the engine to the cent on both extreme windows.

---

## Phase 16: Forecasts from return assumptions

### The amendment
Today's scope rules out "Forecasting of any kind beyond resampling the past" and "Parametric Monte Carlo and user-set expected returns". Replace both with:

> **In scope:** forecasts that run the plan through resampled history shifted to a stated return assumption. The assumption is always shown, always the user's to change, and labelled as an assumption.
>
> **Out of scope:** predicting where the market goes next (price, macro or machine-learning models, market timing); changing weights, contributions or rules because of a forecast; parametric return models (normal or fat-tailed); and presenting any forecast as the default or as advice.

Parametric models stay out because shifted history already keeps the fat tails, the links between funds and the daily paths leveraged funds need.

**Why it's worth doing.** History's average is itself a forecast, and a generous one for some funds. At D40's numbers the arithmetic takes 100% TQQQ from 14.8% to about −6% a year: the Nasdaq's 14.9% becomes 8.1%, three times over, and borrowing costs about 1 point more than its 1985–2026 average.

**What past data says** (prototype, 2026-12-11; each forecast uses only data from before its start month, except that bond yields are simply read off on the day):
- *Bonds:* the starting yield has been a very good guide to the next 10 years. Typical miss 0.6 points a year for BND and 2.2 for TLT, against 3.1 and 3.9 for the average so far. Hence D40.
- *Stocks:* valuation is a mixed guide. Over 20 years, 1 / CAPE missed by 2.3 points a year against 3.7 for the average so far (starts since 1926), but by 2.2 against 1.7 for starts since 1985. Hence a preset, not the default.
- *The range:* for 100% VOO starts from 1948 on, the real return landed inside the resampled 5th–95th percentile range 99% of the time over 10 years and 97% over 20, instead of 90%, and a little above the middle. So the range needs no extra widening. But that is only about three separate 20-year periods, all from one successful country.

### 16a. Scope and wording
- [x] Update `docs/SPEC.md` first, then apply the amendment to "Out of scope" below
- [x] Reword what would no longer be true: the footer (`app.py`, README, SPEC, network test) becomes "Simulation based on historical data, not advice."; README's opening line. "Resampled history, not a forecast." stays for **As in history**.

### 16b. Assumptions (`config/settings.yaml`, `bt/data.py`, new `bt/forecast.py`)
- [x] `forecast` section: groups, each fund's group, each leveraged or inverse fund's underlying fund, the starting numbers with the date checked, and the CAPE preset
- [x] Yields and breakeven from FRED through the existing cache, with `settings.yaml` as the fallback. CAPE is typed in with its date, not downloaded: Yale's file stops in September 2023, and the current one is an Excel file at an address that changes.
- [x] `Assumptions`: frozen and hashable, so it can be a cache key

### 16c. Applying them (`bt/forecast.py`, `bt/montecarlo.py`)
- [x] For each fund, the constant monthly growth factor that moves its compound return **over that portfolio's pool** to the assumption. Leveraged and inverse funds use D41 (checked: the rule predicts a 3× fund's change to four decimals). Inflation is shifted the same way. *(on real data, rebuilding UPRO, SH and TMF from shifted days agrees with the rule to about 0.003 points of log return a year, and SQQQ to 0.11)*
- [x] Apply it where the dividend-tax drag is already applied: monthly returns in `gather`, spread over days in `intramonth_growth`. Costs, taxes, withdrawals, real dollars and Phase 15 then need no changes. *(one gap: the actual bond payouts used for dividend tax stay as they were in history)*
- [x] `run_montecarlo(..., assume=None)`; `None` is bit-identical *(48 real-data result tables unchanged)*

### 16d. UI ("What might happen?")
- [x] A **Returns** switch (D42). With **My assumptions**: the inputs, a preset picker (starting numbers, valuation-based, history's own), and a table of each held fund's yearly return in history next to what is assumed *(three fill-in buttons instead of a picker)*
- [x] The banner becomes "A forecast built on the returns you assumed"; the chances table adds an **As in history** column beside the assumed one
- [x] "What if I'm wrong?": the chances with stocks 2 points lower and 2 points higher, for the chosen portfolio and rule
- [x] Glossary and narrative; README and CLAUDE.md at the end

### 16e. Track record
- [x] `python -m bt.forecast --check`: the tests above in code (forecast from every past start using only earlier data; how often reality landed inside the range), so the claims can be rerun *(stocks use Shiller's own returns since 1871, downloaded for this check only)*
- [x] A short "How good would this have been?" expander with the result and the few-independent-periods caveat *(behind a toggle, since it takes a few seconds)*

### 16f. Tests
- [x] No assumptions is bit-identical; assuming history's own returns changes nothing (to rounding)
- [x] The pool's compound return equals the assumption for every unlevered fund; sampled paths' average log growth matches within sampling error
- [x] Volatility and correlations are unchanged by the shift
- [x] D41 against rebuilding a 3× and a −1× fund from shifted daily returns and a shifted T-bill rate
- [x] Drawdowns still match a path run through the single-run engine; real mode uses the assumed inflation
- [x] Offline: no FRED means the `settings.yaml` numbers, with a note
- [x] The track-record check never uses data from after the start date

**Gate 16 (hard stop):** run `pytest`, `pytest -m network` and the benchmark; report the track record, and the example portfolios' chances under history and under assumptions, wait for go-ahead.

**Gate 16 result** (2026-12-16):
- *Track record* (typical miss, points a year): BND's starting yield 0.5 against 3.2 for the average so far, TLT's 2.3 against 4.2 (10 years). Stocks' 1 / CAPE 2.3 against 3.7 since 1926, but 2.2 against 1.7 since 1985 (20 years). The 5th–95th percentile range held 98% of 10-year and 99% of 20-year outcomes (the prototype said 99% and 97%), from only about 8 and 4 separate periods.
- *Chance of reaching $100,000 in 20 years* (default plan), as in history → assumed (stocks 8.1%): 100_voo 66% → 59%, 100_qqq 88% → 59%, 100_tqqq 77% → 40%.
- *Chance of ending below what was put in*: 3% → 5%, 1% → 9%, 13% → 41%.

---

## Phase 17: Public site on Streamlit Community Cloud

Goal: anyone can use the dashboard at `<name>.streamlit.app`, with data that refreshes itself, while the local app behaves exactly as before.

### 17a. Data snapshot (new `bt/snapshot.py`)
- [x] `bt/config.py`: `public_mode()`, a switchable cache folder, and a "no downloads" switch that `bt.data.cached` respects
- [x] Build: refresh each raw series once, keep the previous copy of any that fail or come back shorter, check the market builds from the files alone, write `snapshot.zip` with a manifest
- [x] Install: download the newest snapshot from the private repo's release, check it, switch to it in one step; keep the current one if that fails
- [x] `deploy/refresh-data.yml`: the scheduled job (weekly, on Sundays) to copy into the private repo
- [x] Tests: round trip, failed series, shorter series, corrupt download, no downloads while a snapshot is in use
- [x] Create the private repo, seed it, run the job once on GitHub's servers

**Gate 17a (hard stop):** report which series downloaded from GitHub's servers. If Yahoo blocks them, the same build runs on the dev machine through Task Scheduler instead.

### 17b. Public mode
- [x] Portfolios page: download / upload a YAML file instead of Save; `bt.portfolios.save` refuses to run in public mode
- [x] Limits (D47): paths, portfolios, cached markets; heavy cached functions share one lock
- [x] `app.py` installs the snapshot before any page runs, with a plain message when there is none
- [x] Uploads limited to 1 MB in `.streamlit/config.toml`

### 17c. Words for newcomers
- [x] Short introduction on the opening page; sidebar footer with the data's date and a source link; About menu, data credits and a privacy note
- [x] No mention of local files (`settings.yaml`, `portfolios.yaml`) in public mode
- [x] Every page checked at phone width *(on phones, charts put their title on lines of its own and the legend below: `S.plot`, `charts.for_phone`)*

### 17d. Tests and checks
- [x] Public mode: nothing written, uploads validated, limits enforced, sessions separate, local mode unchanged
- [x] Network suite: every page in public mode from a snapshot with downloads blocked
- [x] `.github/workflows/tests.yml`: offline tests on Linux for every push

**Gate 17b-d:** run every test, then a local run in public mode to try; wait for go-ahead.

**Load check** (2026-12-16, dev machine): five visitors with different plans each ran 3 portfolios x 5 rules x 2,000 paths x 30 years with daily contributions at the same moment. All finished, one after another, at about 30 s each; memory peaked at 490 MB, and the server kept answering (about 40 ms) throughout.

### 17e. Deploy
- [x] Read-only token for the private repo; create the app on share.streamlit.io with its three secrets; make it public and searchable
- [x] README (link, deployment, token renewal, rollback), `CLAUDE.md`, `docs/SPEC.md`
- [x] Check the live site: every page, light and dark, phone width, two visitors at once *(2026-12-17: no errors; new Monte Carlo runs take about 1-3 s)*
- [ ] After the first Sunday refresh (2026-12-20), check the data moved forward by itself

## Phase 18: Review before the first release (1.0.0)

A review of the whole codebase. Every result of the engine, rolling windows, withdrawals, taxes, Monte Carlo and return assumptions that was compared before and after is bit-identical (221 results).

### Bugs fixed
- [x] A fund whose newer prices couldn't be downloaded was treated as flat (0% a month) to the end of the data. Its history now ends with the last step its prices reach, and the pages that use it name it (`MarketData.stopped`, `S.check_plan`)
- [x] A page's own choices (portfolio, pills, log scale, metrics…) were lost on visiting another page (`S.remember`)
- [x] Portfolios with less history than one window disappeared without a word; they are now named, with the month their history starts
- [x] Takeaways and notes: "19–19 independent stretches", "321.0 (50%)", one portfolio called both best and weakest, prices that "rose between −26%…", and "None kept it at or below"
- [x] Leverage charts zoomed in on rounding noise when every fund has the same leverage (found with the new UPRO/TMF example)

### Usability
- [x] Two mixed examples, `60_40` (first) and `upro_tmf_55_45`
- [x] Windows of 10, 15, 20, 25 and 30 years (`defaults.window_choices`); still 20 at first
- [x] The `none` rule is shown as "No rebalancing"; its name in code, files and CSV downloads is unchanged

### Under the hood
- [x] A failed download isn't tried again for `cache.retry_minutes` (opening the app offline tried 127 downloads for 46 series, now 46)
- [x] A market keeps the 6 contribution days used last (all 28 in both dollar modes: 315 MB before, 72 MB now)
- [x] "Every window's path" caches only what its chart draws (about a tenth), and CSV files are built when Download is clicked
- [x] Unused code removed, repeated code shared, US spelling throughout the app
- [x] Version 1.0.0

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
| VTI | Jun 2001 | VTSMX (Apr 1992) → FF US market (Mkt-RF + RF) | Jul 1926 |
| VT | Jun 2008 | 60% VTI chain + 40% VXUS chain, daily rebalanced | Jul 1990 |
| VXUS | Jan 2011 | VGTSX (Apr 1996) → FF Dev ex-US market | Jul 1990 |
| VEA | Jul 2007 | VTMGX (Aug 1999) → FF Dev ex-US market | Jul 1990 |
| VWO | Mar 2005 | VEIEX | May 1994 |
| BND | Apr 2007 | VBMFX | Dec 1986 |
| TLT | Jul 2002 | VUSTX | May 1986 |
| SSO / UPRO | Jun 2006 / Jun 2009 | 2x / 3x simulated VOO chain | Jan 1928 |
| SH / SPXU | Jun 2006 / Jun 2009 | −1x / −3x simulated VOO chain | Jan 1928 |
| QLD | Jun 2006 | 2x simulated ^NDX TR | Oct 1985 |
| PSQ / SQQQ | Jun 2006 / Feb 2010 | −1x / −3x simulated ^NDX TR | Oct 1985 |
| TMF | Apr 2009 | 3x simulated TLT chain | May 1986 |
| Borrow rate | n/a | FRED DTB3 (1954), FRED TB3MS monthly (1934), then the config constant | 1934 |
| Inflation (CPI-U) | n/a | FRED CPIAUCNS, then the config fallback rate (Phase 8) | 1913 |

## Out of scope (for now)

Inflation, trading costs, bid/ask spreads, withdrawals, contribution timing, taxes, Monte Carlo, more frequent contributions and forecasts from stated return assumptions were added in Phases 8–16. Still out of scope:

- Choosing tax lots (HIFO, specific shares), state taxes, tax-loss harvesting, wash sales, and spreading money across several accounts
- Spreads that change over time (for example wider in older proxy periods or during crashes), market impact, and fund closures
- Bi-weekly contributions
- Parametric return models (normal or fat-tailed)
- Predicting where the market goes next (price, macro or machine-learning models, market timing)
- Changing weights, contributions or rules because of a forecast
- Presenting any forecast as the default or as advice
