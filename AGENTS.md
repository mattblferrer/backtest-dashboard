# AGENTS.md

Personal Streamlit dashboard for backtesting long-term ETF allocations (including leveraged and inverse ETFs) under rising contribution schedules and custom rebalancing rules. It is an exploration tool, not advice.

- Source of truth for requirements: `docs/SPEC.md`
- Step-by-step build checklist: `docs/IMPLEMENTATION_PLAN.md`. Tick items off as they are completed.

## Working agreement (phase gates)

The project is built in 6 phases (see the plan). **After each phase: run the full test suite, summarize what changed, then stop and wait for the user's go-ahead.** Do not start the next phase unprompted.

- Phase 1 has an extra hard stop: report the simulated vs. actual TQQQ annualized tracking difference before doing anything else.
- If a spec detail is ambiguous, use the default recorded under "Decisions" in the plan and say so in the phase summary. Don't silently invent behavior.
- Don't commit unless asked.
- No AI attribution in commits or PRs, whichever agent you are: no `Co-Authored-By` lines for an AI, no session trailers (such as `Claude-Session:`), no "Generated with ..." lines.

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
python -m bt.rolling --withdraw   # success rates of the default withdrawal plan (--rate, --strategy, --real; both take --day N, --frequency F, --taxable)
python -m bt.montecarlo           # Monte Carlo timing + percentiles next to rolling windows (--years, --paths, --block, --seed, --from-year, --real, --taxable, --withdraw, --day, --frequency)
python -m bt.forecast             # today's starting numbers and history -> assumed per fund (--check: track record, ~4 s)
pytest                            # offline unit tests (default)
pytest -m network                 # tests that download real data
python -m bt.data --refresh       # force-refresh the price cache
python -m bt.letf --validate      # every simulated fund vs. its real fund (or --validate SQQQ)
```

## Layout

```
app.py                  Streamlit entry: CSS, init_state, sidebar "Your plan", st.navigation
ui/state.py             shared session state, cached computation, cross-page widgets
ui/page_*.py            one file per page (Portfolios, What if…, start dates, Will it last?, What might happen?, Leverage creep, Data)
ui/style.css            "Engineering paper" CSS; .streamlit/config.toml holds the theme
bt/charts.py            Plotly figure builders + table/HTML formatters (no Streamlit imports)
bt/glossary.py          plain-language help for metrics, terms, rules (no Streamlit)
bt/narrative.py         auto-written takeaways (no Streamlit)
bt/portfolios.py        portfolio validation, effective leverage, YAML save (no Streamlit)
config/portfolios.yaml  named allocations (weights in percent, must sum to 100)
config/settings.yaml    tickers, proxy chains, fund categories, dividend-yield fallbacks, LETF costs, trading costs, taxes, Monte Carlo, crash windows, defaults
bt/data.py              download, parquet cache, proxy splicing (+ splice boundaries), blends, T-bill splice, CPI / monthly inflation
bt/letf.py              leveraged / inverse ETF simulation (any L) + validation of every simulated fund
bt/engine.py            monthly portfolio simulation (batched over start dates), withdrawal phase
bt/deposits.py          contributions inside the month: which days, and the engine's day loop
bt/rules.py             rebalancing rules: none, calendar, band, buy_only, hybrid; a rule's name <-> its settings
bt/rolling.py           rolling-window runner + percentile stats + crash-overlap counts + withdrawal-rate sweep
bt/montecarlo.py        Monte Carlo: block bootstrap of past months, runner, fan percentiles, chances
bt/forecast.py          return assumptions: Assumptions, monthly shift, starting numbers (FRED), track record
bt/tax.py               taxable accounts: TaxPlan (config/UI), TaxState (cost basis, gains tax bills)
bt/metrics.py           CAGR, IRR, max drawdown, effective leverage, etc.
bt/snapshot.py          public site's data file: build/check/pack (weekly job), download/install (site)
ui/public.py            public site only: introduction, sidebar footer, credits, privacy note
deploy/refresh-data.yml weekly data job; must stay identical to .github/workflows/refresh-data.yml in the private backtest-data repo
data/cache/             parquet cache (gitignored)
tests/                  pytest; offline by default, synthetic fixtures
```

## Core conventions and invariants

- **Returns, not prices, are the internal currency.** Splicing works on daily total-return series: proxy returns before the real fund's first date, real returns after. Every spliced series carries its boundary dates so the UI can draw them.
- **Prices that stop are missing, not flat.** A fund's missing days are 0% only between its first and last price. When newer prices couldn't be downloaded, its returns are NaN after the last step they reach, so valid starts and Monte Carlo pools end there too. `MarketData.stopped()` names such funds and `S.check_plan(funds)` shows them.
- **Monthly engine, daily data.** Contributions and rebalancing happen once a month on a step: the month-end by default. Daily data is used to build monthly returns and intra-month drawdowns (units held are fixed between steps).
- **Order of operations each month:** apply the month's market returns → add the contribution (or take the withdrawal) → rule computes trades → engine applies trading costs → execute trades. At t=0 the initial lump sum plus the first monthly contribution are invested at target weights. The final step is valuation only (no contribution, no trades), so there are exactly 12 contributions per year. Calendar rules count from the start date (anniversaries).
- **Contribution day is a property of the market, not the engine** (Phase 12). `MarketData.for_day(N)` (memoized on the month-end market, which keeps the `MAX_DAY_MARKETS` used last; `"month_end"`/None returns the month-end market) puts each month's step on the first trading day on or after day N, labelled by that date. Its `monthly` returns compound the daily returns after one step up to and including the next, and count only if the fund had data by the previous step. `step_month` maps each step to its calendar month (a day-27/28 February step can land in early March). Use `market.step_label(dates)` (a step date stays itself, any other date means its month's step) and `market.span_labels(days)` (each day's step) instead of `month_end_label` wherever a step is meant. Span inflation compounds each calendar month's CPI spread evenly over its trading days (`daily_inflation`). `RunResult.step_day` tells `daily_path` which market to use. Month-end must stay bit-identical (golden values in `tests/test_timing.py`).
- **Withdrawals** (Phase 11): `ContributionSchedule(withdraw_years=W, withdraw_strategy, withdraw_rate)`; the last 12W steps before the final month-end withdraw instead of contributing (rule gets negative cash), so callers pass run length = accumulation + W years. With no accumulation years, the first withdrawal is netted out of the lump sum at t=0. Amounts are actual dollars; real mode restates them via `withdrawal_factors` (needs CPI for `fixed_rate` and for real mode). With costs, `apply_costs(..., holdings)` grosses up sales so the net is the withdrawal. A run that can't pay a withdrawal takes what's left and is depleted (`RunResult.depleted_step`): value 0, NAV frozen, units 0, weights NaN. `RunResult.withdrawn` feeds IRR cash flows (`schedule.cashflows(final, n, withdrawn)`). `W = 0` must stay bit-identical (tested). `RunResult.sold` = rebalancing sales only (sales beyond a withdrawal or tax bill), so turnover ignores those sales.
- **Rules** are small classes with `apply(holdings, targets, cash, ctx) -> trades` (`ctx` = `StepContext`, the step number). Arrays have a leading batch axis `(n_runs, n_assets)` so the rolling runner can simulate all start dates at once. No per-start-date Python loops in hot paths.
- `buy_only` never sells while contributing and never buys while withdrawing (`reverse_water_fill`). While contributing, `hybrid` may sell only funds whose weight exceeds `k × target`. (A capital gains tax bill bigger than the month's contribution makes the cash negative, so that step sells as for a withdrawal.)
- Weights sum to 1 (within `1e-9`) after every step for live runs (not after a run has run out). Holdings never go negative. No cash drag: all cash is invested each step, and a withdrawal is raised exactly.
- **Drawdown is measured on the time-weighted unit index**, not raw portfolio value, so contributions don't mask losses. Value is still reported separately.
- Effective leverage = Σ weightᵢ × leverageᵢ (from config: TQQQ = 3, SH = −1, unlevered = 1). It is *net* and can be < 1 or < 0. Gross exposure = Σ weightᵢ × |leverageᵢ| (`RunResult.gross_leverage`, `peak_gross_leverage`); show it only when a portfolio holds an inverse fund (otherwise it equals net). Inverse funds are held long: holdings never go negative.
- LETF formula for any L: `L·r − ER/252 + (1 − L)·T-bill/252 − |1 − L|·spread/252`, floored at −100% (a wiped-out fund stays at 0). Each simulated fund has its own `letf` entry (`underlying` = a source, or `underlying_fund` = a fund chain) and a calibrated `borrow_spread`. T-bill = DTB3, with monthly TB3MS before 1954.
- Adding a fund = `settings.yaml` entries only (`sources`, `funds` with `category`/`label`/`leverage`, plus `letf` if simulated, and a `forecast` group or underlying). `SERIES` has one color per configured fund; extend it (keeping the contrast test) if funds outgrow it.
- **Real (inflation-adjusted) mode deflates the inputs, not the engine.** `MarketData.real()` returns a memoized copy (`nominal()` goes back; a real copy must not link to a contribution-day market directly, or dropped ones stay in memory) with monthly returns `(r − π)/(1 + π)` and daily returns deflated by `(1 + π)^(1/n_days)`; `run_single` / `run_rolling` take `real=`, and `RunResult.real` tells `daily_path` which daily returns to use. Rules never see inflation; the engine sees it only to size withdrawals (`withdrawal_factors`). Nominal is the default and must stay bit-identical (tested with zero inflation). Real results are in start-date dollars. UI labels come from `glossary.metric(key, real)` / `glossary.dollars(real)`, and every cached computation takes `real` in its key.
- **Trading costs** (Phase 10): a cost per dollar traded per fund, `(commission_bps + half_spread_bps) / 1e4` (`costs` in settings, `bt.engine.cost_rates`). Rules stay cost-unaware; `bt.engine.apply_costs` runs after `rule.apply`: sales pay `c_i`, buys are scaled by one factor per run so buys × (1 + c) = cash + net proceeds. Costs also apply to the t=0 purchase. They lower holdings/NAV, never contributions. `costs=None` or all-zero skips the step, so results are bit-identical (tested). `RunResult.costs` / `sold` feed `costs_paid`, `cost_share`, `turnover`.
- **Taxes** (Phase 13, `bt/tax.py`): `tax=` takes a `TaxPlan` in `run_single` / `run_rolling` / `success_by_rate` / `value_paths` and a `FundTaxes` (`plan.for_funds(funds)`) in `simulate`; `None` (a tax-deferred account, the default) skips everything and must stay bit-identical. Dividend tax is a multiplicative drag on returns inside `simulate` (`RunResult.dividend_drag` tells `daily_path` / `intramonth_growth` to spread it over each span's days); the after-tax dividend adds to the basis. `FundTaxes.drag` is `(k,)`, or `(n_runs, n_months, k)` when a held bond fund uses its actual payouts (`MarketData.interest` / `yield_table`, from `bt.data.load_interest`; settings `tax.interest_history`); build it with `bt.engine.fund_taxes`. Payouts pay `dividend_rate`, or `ordinary_rate` on the fund's `ordinary_share`. Realized gains (average cost, net of trading costs; FIFO holding periods, under 12 steps is short-term and pays `ordinary_rate`) are billed on anniversaries and come out of that step's cash before `rule.apply`. Like costs, taxes lower holdings and NAV, never contributions or IRR cash flows. The final step is valuation only: `final_tax` is the bill for cashing out, and `final_value` / `multiple` / `irr` are before it (`final_after_tax`, `multiple_after_tax`, `irr_after_tax` are after). Tax is on nominal gains, so a real-mode run needs `inflation` (`step_inflation`) to deflate the basis. `tax_drag` needs an untaxed twin run passed to `summarize(res, sched, untaxed)`.
- **Monte Carlo** (Phase 14, `bt/montecarlo.py`): `bootstrap_months` draws an `(n_paths, n_months)` matrix of positions in `market.monthly` (stationary block bootstrap, fixed seed), and `gather` indexes returns, inflation and bond yields with it, so every fund shares the sampled month. The engine only sees a returns tensor: anything new that depends on the date must be gathered by the same months matrix. `Sampling` (hashable) holds paths, block length, seed and start year. `run_rolling` and `run_montecarlo` share `bt.rolling.run_batch`; `intramonth_max_drawdown`'s `pos` is start positions (rolling) or a months matrix (Monte Carlo). Results have `path` instead of `start`/`end`. Pools differ between portfolios, so don't compare them without saying so.
- **Contribution schedules** (Phase 15, `bt/deposits.py`): `ContributionSchedule.frequency` (`monthly` | `semi_monthly` | `weekly` | `daily`) splits each month's amount over days leading up to its step. The engine keeps 12 steps a year; `monthly` uses none of this and must stay bit-identical. When `schedule.spreads(n)`, `simulate` needs `deposits=run_deposits(market, funds, schedule, n, pos)` (`pos` = start positions or a months matrix, as in `intramonth_max_drawdown`), and `DayLoop` walks each month's days. Inside a month rules only `place` money (never sell); its arrays are `(k, n_runs)`, runs last, for speed. `RunResult.holdings` are then not fixed between steps: use `daily_drawdown` (not `intramonth_max_drawdown`) and `daily_path` (needs `keep_daily`, which `run_single` sets). Growth passed to `run_deposits` must be free of dividend tax; the engine applies the drag. `flow_times` dates each month's money for IRR. Tax bills are set against the step's own share of the money.
- **Return assumptions** (Phase 16, `bt/forecast.py`): `assume=` takes an `Assumptions` in `run_montecarlo` / `montecarlo_paths` only; `None` (as in history, the default) must stay bit-identical. `monthly_shift(market, funds, pool, assume)` gives one constant log shift per fund, so the compound return over that portfolio's pool equals the assumption; it is applied to monthly returns, inflation and the daily growth tables (spread over each month's days), so the engine, costs and taxes don't know about it. Leveraged and inverse funds can't be set: their shift is `L × underlying's + (1 − L) × T-bill rate change` (needs `MarketData.tbill`). Assumptions are in actual dollars; a real market subtracts the inflation shift. Every configured fund needs an entry in `forecast.fund_group` (unleveraged) or `forecast.underlying` (tested). Anything in the track record may use only data up to the start date.
- **Public mode** (Phase 17, `BT_PUBLIC=1`, `bt.config.public_mode()`): the Streamlit Community Cloud site runs `main`, so **every push goes live**. Unset, the local app must behave exactly as before. In public mode nothing is written to `config/` (`bt.portfolios.save` raises), uploads go through `bt.portfolios.parse_yaml`, and data comes only from the published snapshot (`S.use_snapshot()` on every script run; `bt.data.cached` reads or raises, never fetches). Limits are under `public` in settings (`S.LIMITS`). `@S.heavy`, placed under the cache decorator, makes heavy computations share one lock: never put it on something a heavy function reaches through a cache (such as `get_market`), or it can deadlock. Pages draw charts with `S.plot(...)`, not `st.plotly_chart` (phone layout), and public copy must not mention local files. Never commit the data token.
- All assumptions (proxies, yields, expense ratios, borrow spread, crash dates) live in `config/settings.yaml`, never hard-coded.
- Use pandas month-end alias `"ME"` (not the deprecated `"M"`). Month-end market labels are calendar month-ends (`bt.engine.month_end_label`); contribution-day markets label steps by their actual trading date.
- Quote portfolio names in YAML (`"60_40"`), because unquoted digit-underscore keys parse as integers.

## Performance notes

- Rolling: the 5 example portfolios × 5 rules × 20- and 30-yr windows take about 1.5–3 s (`python -m bt.rolling --bench`, `--day 15` for a contribution day); about 1–2 s of that is the lazy scipy import for `100_tqqq`'s IRR fallback. Building a contribution-day market takes ~0.03 s. Keep new code batched over runs; avoid per-start-date Python loops.
- Monte Carlo: 2,000 paths × 30 years × 5 rules of a 4-fund mix take about 3 s, or 10 s in a taxable account (budget: ~10 s). `metrics.irr` iterates only the rows that haven't converged; keep it that way, because a few rows take 100 iterations.
- Daily contributions: the same Monte Carlo run takes about 7 s, or 18 s in a taxable account (budget: 15 / 30 s); the rolling benchmark about 2 s. `DayLoop` runs ~22 iterations per month, so keep every operation in it a whole-array one.
- `intramonth_max_drawdown` chunk size is tuned for CPU cache (40k elements). Bigger is slower.
- `success_by_rate` (the "Will it last?" rate sweep) stacks every (window, rate) pair as runs of one simulation, chunked at ~6M floats of returns: 4 portfolios × 5 rules × 13 rates over 30-yr windows take about 2.6 s. Don't loop simulations over rates.
- Don't import scipy at module level (about 2 s at app start); import it inside the rare fallbacks that need it.
- The app is multipage (`st.navigation`): only the open page runs. Inputs shared across pages are listed in `ui.state.PERSISTED` and re-assigned every run so page switches don't reset them; widgets for them pass `key=` only (no `value=`). Per-fund LETF costs live under `letf_er::<FUND>` / `letf_spread::<FUND>`; `letf_key()` bundles them into every cache key. Trading costs live under `costs_on`, `cost_commission` and `cost_spread::<FUND>` (bp); `cost_key(funds)` adds the held funds' rates to every simulation cache key. Taxes live under `account`, `tax_dividend`, `tax_gains`, `tax_ordinary`, `div_yield::<FUND>`, `ord_share::<FUND>` (all %) and the `tax_interest_history` switch; `tax_key(funds)` (`()` when tax-deferred) is likewise in every simulation cache key. The withdrawal phase lives under `withdraw_on`, `plan_accumulate`, `plan_withdraw_years`, `withdraw_strategy`, `withdraw_rate` (%); `schedule()` carries it into every cache key, and when it's on `horizon_picker` (also used by `start_horizon`) / `window_picker` return `plan_years()` instead of their own inputs. Pages call `check_plan()` before simulating. Monte Carlo's inputs live under `mc_target`, `mc_from_year` (`FIRST_YEAR` = all history), `mc_paths`, `mc_block`, `mc_seed`; `sampling_key()` is in its cache keys. Return assumptions live under `returns_mode` (`"history"` | `"assumed"`), `fc_<number>`, `fc_own`, `fc_rate::<FUND>` (all %) and `fc_source` (empty until `fill_assumptions` first ran); `assume_key()` (`()` when as in history) is in the Monte Carlo cache keys only. How often contributions arrive lives under `frequency` and travels in `schedule()`, so every cache key has it (`schedule(frequency)` / `single_runs(frequency=)` override it for the What if comparison). The contribution day lives under `contribution_day` (`"month_end"` or 1–28); `contribution_day()` passes it as the `day` argument of every cached simulation, which runs on `get_market(...).for_day(day)`. `start_horizon` returns a month-end; `single_runs` maps it to that month's step (`day="plan"` by default, or any day for the What if comparison).
- Inputs that only one page has are kept across page visits by `S.remember(key, default)` or, for a choice among options, `S.remember_choice(key, options)` (`S.choose`, `S.log_toggle`, `S.pick_portfolios` and `S.pick_run` use them). Such a widget gets the returned key and no `value=` / `default=` of its own.
- Cached results should hold only what pages use: `get_value_paths` returns three arrays, not the `RunResult`. Build files for `st.download_button` in a lambda (`S.download_results`).
- A failed download is not retried for `cache.retry_minutes` unless `refresh=True` (`bt.data._failed`); one load reads some series ten times.
- The Portfolios page must work offline without market data: fund start dates come from `bt.data.cached_first_date` (reads the cache, never downloads).
- `ui/style.css` is read once at import: restart `streamlit run` after editing it.

## Testing

- Unit tests must run offline using synthetic price fixtures. Anything that hits yfinance / Ken French / FRED is marked `@pytest.mark.network`.
- Every rule gets property-style tests (weights sum to 1, sign constraints on trades) over randomized inputs.
- The network suite runs `app.py` headless via `streamlit.testing.v1.AppTest` (every page, cross-page state); run it after UI changes. `tests/test_ui.py` tests the Portfolios page offline through a small harness script and redirects saves to a temp file.
- `.github/workflows/tests.yml` runs the offline tests on Linux (3.12 and 3.14) on every push. Compare floats with a tolerance that allows for a month of compounding (about 1e-14), since results differ in the last digits between systems. `tests/test_snapshot.py` and `tests/test_public.py` fake GitHub.
- UI copy: technical terms stay as labels; their explanations come from `bt/glossary.py` and show on hover. Takeaways come from `bt/narrative.py`, built only from computed numbers.
- Charts: each rule, portfolio and fund keeps a fixed color (`bt/charts.py`), with no explicit light/dark colors (Streamlit's theme supplies the surface and text; plot backgrounds are transparent so the graph-paper CSS shows), log axes labelled 1-2-5, and no dual y-axes. Every `SERIES` color must keep ≥3:1 contrast on both #F6F9F9 and #10242C (tested). Custom HTML/CSS derives colors from `currentColor`, because Streamlit exposes no theme CSS variables.

## Windows / environment gotchas

- The repo lives under OneDrive, so the venv is at `~/.venvs/backtest-dashboard` (outside sync). From Bash, call `~/.venvs/backtest-dashboard/Scripts/python.exe` directly. Expect occasional file locks on `data/cache/*.parquet`; write cache files via temp file + rename.
- pandas 3.x: copy-on-write is always on (no chained assignment) and the default string dtype is `str`. Use `.loc` and don't rely on in-place mutation of views.
- `pandas-datareader` 0.11 works on 3.14 (the old distutils issue is gone). Ken French dataset names are case-sensitive: use `Developed_ex_US_6_Portfolios_ME_BE-ME_daily`. FF data lags ~1–2 months behind today, so FF proxies end before Yahoo data does; that's fine because the real funds take over long before.
- yfinance: pass `auto_adjust=True` explicitly and handle MultiIndex columns; downloads can be rate-limited, so always go through the cache.
