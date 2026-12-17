# Backtest Dashboard: Build Spec

A personal tool for comparing long-term ETF allocations, including leveraged and inverse ETFs, under realistic contribution schedules and custom rebalancing rules. It is for exploring ideas, not for giving advice.

## Why build this instead of using testfol.io / Portfolio Visualizer

Existing tools cover the basics. This one adds:
1. **Buy-only rebalancing**: new contributions go to the most underweight funds and nothing is ever sold.
2. **Hybrid rule**: buy-only, plus a sell-down only when a fund exceeds a multiple of its target (e.g. TQQQ > 1.5x target weight).
3. **Rising contribution schedule**: initial lump sum, then a monthly contribution that rises by a fixed step each year.
4. **Rolling-window distributions across many variants at once**, shown as percentiles, not one start-to-end run.
5. **Transparent leveraged- and inverse-ETF simulation** with fee and borrowing-cost assumptions I control.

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
    letf.py              # leveraged and inverse ETF simulation
    engine.py            # portfolio simulation (contributions + rebalancing)
    rules.py             # rebalancing rules
    rolling.py           # rolling-window runner + percentile stats
    metrics.py           # CAGR, IRR/money-weighted return, max drawdown, etc.
    tax.py               # taxable accounts: dividend drag, cost basis, gains tax
    montecarlo.py        # Monte Carlo: resampled history (block bootstrap)
  data/cache/            # parquet cache, gitignored
  tests/
```

## Data layer (`bt/data.py`, `bt/letf.py`)

- Download daily adjusted close for: VOO, QQQ, QQQM, TQQQ, AVUV, AVDV, VYMI, plus index proxies ^GSPC and ^NDX. Cache to parquet and refresh only when stale. If a fund's newer prices can't be downloaded, its history ends with its last complete month (never filled in as flat), and the app says so.
- **Splicing:** for any date before a fund launched, use a proxy series scaled to meet the real fund's first price. Proxies:
  - VOO → SPY → ^GSPC total return (add an assumed dividend yield if only price return is available; make this a config value)
  - QQQM → QQQ → ^NDX
  - TQQQ → simulated 3x ^NDX (see below)
  - AVUV → US small-cap value (Fama-French), AVDV → developed ex-US small value (Fama-French), VYMI → international value or EAFE proxy. Each proxy is a config entry, so I can swap it.
- Every spliced series records where the proxy ends and the real fund begins, and the UI shows that boundary.
- **LETF simulation:** daily return = L × index daily return − (expense ratio / 252) − (L − 1) × (borrow rate / 252). Use a short-term rate series for the borrow rate (e.g. 3-month T-bill from FRED), with a config fallback constant. (Generalized to any L, including inverse funds, in "More funds" below.)
- **Validation:** from TQQQ's launch (Feb 2010) to today, compare simulated vs. actual TQQQ. Report the annualized tracking difference and plot both. If the gap exceeds about 1%/yr, tune the borrow spread in config.

## Engine (`bt/engine.py`, `bt/rules.py`)

- Monthly time step for contributions and rebalancing checks: month-end by default, or a chosen day of the month (see "Contribution timing" below). Daily data is used only to build the monthly total-return series and intra-month drawdowns.
- Inputs: target weights, start date, horizon in years, initial lump sum, monthly contribution, yearly step increase, rebalancing rule.
- Rebalancing rules (each a small class with one method `apply(holdings, targets, cash) -> trades`):
  - `none`: contributions split by target weight, never rebalance
  - `calendar`: monthly / quarterly / yearly full rebalance
  - `band`: rebalance when any fund drifts beyond an absolute or relative band
  - `buy_only`: route each contribution to the most underweight funds, filling gaps in order; never sell
  - `hybrid`: `buy_only` plus a sell-down to target for any fund above `k × target` (default k = 1.5)
- Output per run: monthly portfolio value, per-fund weights over time, total contributed, effective leverage over time (sum of weight × leverage factor), and gross exposure (sum of weight × |leverage factor|).

## More funds: unlevered, leveraged and inverse (`config/settings.yaml`, `bt/data.py`, `bt/letf.py`)

- **Funds added**, each with a `label`, leverage factor and `category` (US stocks; international and global stocks; bonds; leveraged; inverse):
  - Unlevered: VTI, VT, VXUS, VEA, VWO, BND, TLT.
  - Leveraged: SSO (2× S&P 500), UPRO (3× S&P 500), QLD (2× Nasdaq-100), TMF (3× long Treasuries).
  - Inverse: SH (−1× S&P 500), SPXU (−3× S&P 500), PSQ (−1× Nasdaq-100), SQQQ (−3× Nasdaq-100).
  - Adding another fund needs only `settings.yaml` entries.
- **Proxies for the unlevered funds** prefer the same index's older Vanguard mutual fund on Yahoo, then Ken French: VTI → VTSMX → FF US market; VXUS → VGTSX → FF developed ex-US market; VEA → VTMGX → FF developed ex-US market; VWO → VEIEX (history starts 1994); BND → VBMFX; TLT → VUSTX. The FF market return is `Mkt-RF + RF`.
- **VT before launch** is a `blend` source: the VTI and VXUS chains mixed 60/40 (config) and rebalanced daily. Like every link, it records its boundary.
- **Leveraged and inverse simulation**, one formula for any L (negative = inverse): `r = L·r_idx − ER/252 + (1 − L)·T-bill/252 − |1 − L|·spread/252`. For L = 3 this equals the original formula. A leveraged fund pays the T-bill rate on what it borrows; an inverse fund earns it on its collateral. The underlying is a total-return index or a fund's spliced chain (S&P funds use the VOO chain back to 1928; TMF uses the TLT chain). A day's return is floored at −100%, and a wiped-out fund stays at 0.
- **T-bill rate**: FRED daily `DTB3` (from 1954), with monthly `TB3MS` (from 1934) for earlier dates, then the config fallback.
- **Validation for every simulated fund**: `python -m bt.letf --validate [FUND|all]` reports each simulated fund vs. the real one since launch. Each fund's `borrow_spread` is calibrated to zero its tracking difference and recorded, with the date, in `settings.yaml`.
- **Net vs. gross exposure**: effective leverage stays the net Σ weight × leverage, which can fall below 1 or below 0. Gross exposure, Σ weight × |leverage|, is reported alongside (single runs and rolling windows, as peak gross exposure). Holdings still can't go negative: an inverse fund is held long.
- **UI**: the fund picker is grouped by category and shows each fund's leverage and the year its real data starts. The leverage page shows gross next to net exposure, with a note, when a portfolio holds an inverse fund. The Data page shows a tracking table and charts for every simulated fund, with per-fund cost inputs.

## Trading costs and bid/ask spreads (`config/settings.yaml`, `bt/engine.py`)

- **Model**: a proportional cost per dollar traded, on buys and sells: `c_i = commission_bps + half_spread_bps_i` (in basis points). Constant over time, and also charged in proxy periods and on the start date's purchase.
- **Starting values** (`costs` in `settings.yaml`): commission 0; half-spread 0.5 bp for the large, liquid funds (VOO, QQQ, QQQM, VTI, VT, VXUS, VEA, VWO, BND, TLT) and 3 bp for the smaller ones (AVUV, AVDV, VYMI) and every leveraged and inverse fund. A `default` entry covers funds added later. The date the spreads were last checked against live quotes is recorded as `checked`.
- **Execution**: the rule computes its trades as if trading were free. The engine then pays the costs: sale proceeds shrink by `c_i`, and the buys are scaled down by one factor so that buys × (1 + c_i) = contribution + net sale proceeds. Rules keep their sign guarantees (`buy_only` never sells; `hybrid` sells only above `k × target`). Costs lower holdings and NAV; they are not an investor cash flow, so contributions and IRR cash flows don't change.
- **Outputs**: costs paid at each step (`RunResult.costs`), total costs, costs as a share of final value, and turnover (dollars sold per year ÷ average value) for single runs and every rolling window.
- **Off switch**: with costs off (or all zero) the cost step is skipped and results equal the free-trading engine exactly.
- **UI**: the Data page has an on/off toggle, a commission input and an editable half-spread table per fund; all are part of every cache key. Results tables add a "Costs paid" column, and the takeaways say which rule traded the most.

## Withdrawals (`bt/engine.py`, `bt/rules.py`, `bt/rolling.py`)

- **Plan**: contribute for A years, then withdraw for W years (either may be 0; W = 0 is the original behavior, bit-identical). Contributions stop when withdrawals begin, and a single run or rolling window is A + W years long. A withdrawal is taken at each month-end step in place of the contribution, so there are 12 a year; the final month-end stays valuation only. With A = 0 the first withdrawal comes straight out of the lump sum on the start date.
- **Amounts** (rate x a year):
  - `fixed_rate` (default 4%, the "4% rule"): x of the value when withdrawals start, paid monthly, and raised by CPI on each anniversary whatever the market did.
  - `percent_of_value`: x of the value at the last anniversary, paid in 12 equal monthly parts. It runs out only if the portfolio loses nearly everything within a year (e.g. a 3x fund in 2000-01).
  - Both are actual-dollar amounts. In real mode they are restated in start-date dollars, so with A = 0 a real run is exactly the nominal run divided by the CPI path (same depletion month). Both modes need CPI for `fixed_rate`.
- **Selling** (rules get negative cash; rules stay cost-unaware): `none` sells pro rata to current holdings; `calendar` / `band` rebalance to target on the reduced total when due or breached, and otherwise sell pro rata; `buy_only` becomes sell-only (a reverse water-fill that trims the most overweight fund first and never buys); `hybrid` makes its k x target sales first, then reverse water-fills the rest. Units are redeemed at NAV.
- **Costs**: sales are grossed up by one factor so the net is exactly the withdrawal. If that would sell more of a fund than is held (a rule selling nearly all of a fund), the run sells pro rata instead. Turnover counts only rebalancing (sales beyond what a withdrawal needs).
- **Running out**: if a withdrawal is more than what's left (after the costs of selling everything), it takes whatever is left; the run is marked depleted and its month recorded. Value stays 0, NAV is frozen and weights are NaN afterwards. Weights sum to 1 for live runs only.
- **Outputs**: per-step withdrawals; IRR cash flows count withdrawals as positive. Summaries and every rolling window add success (never ran out), years lasted, value at the first withdrawal, lowest value from then on, total withdrawn, and the month it ran out. The final value is the terminal value.
- **UI**: "Your plan" has a **Then withdraw** section (contribution years, withdrawal years, strategy, rate). When it's on, every page runs A + W years and the horizon and window pickers show that length. A **Will it last?** page shows success rates per portfolio and rule, success rate by withdrawal rate across every start month (a sweep of rates from config), and every window's value path with the ones that ran out highlighted.

## Taxes (`bt/tax.py`, `bt/engine.py`)

- **Account**: `tax_deferred` (the default: no tax, bit-identical to the results without taxes) or `taxable`.
- **Dividends and interest** are taxed as a monthly drag on returns: growth × (1 − yield × rate / 12). Each fund has a share of its payouts taxed as ordinary income (`tax.ordinary_share`: 100% for bond, leveraged and inverse funds, 0% for stock funds) at `ordinary_rate` (default 22%); the rest pays `dividend_rate` (default 15%). Yields are constant per fund (`tax.dividend_yield`), except that the bond funds in `tax.interest_history` use what they and their proxy mutual funds actually paid: 12 × the median of the last 12 payments, which ignores one-off capital-gain distributions. What's left is reinvested and adds to the fund's cost basis, so it isn't taxed again as a gain.
- **Realized gains**: average-cost basis per fund. Buys add what they cost and sales realize net proceeds minus their share of the basis (trading costs count in both). The oldest shares are sold first (FIFO): shares held less than 12 monthly steps give short-term gains, taxed at `ordinary_rate`, and the rest long-term gains, taxed at `capital_gains_rate` (default 15%). On each anniversary of the start date the year's gains are taxed, after subtracting losses carried forward and letting a net loss of one kind cancel gains of the other. Remaining short- and long-term losses are carried forward separately.
- **Paying the bill**: it comes out of that step's cash, so the rule sees the contribution minus the tax (or minus the withdrawal and the tax) and sells, as for a withdrawal, when that is negative. Gains realized by those sales are taxed the following year. A bill never takes more than 99% of the portfolio; the rest stays owed. When a withdrawal and a bill are more than what's left, the tax is paid first. Like trading costs, taxes lower holdings and NAV and aren't an investor cash flow.
- **Cashing out**: the final step stays valuation only. Results show the final value before and after the tax due if everything is sold there: the same netting and rates applied to the unrealized gains (short-term for shares bought in the last year) plus the gains realized since the last bill.
- **Real mode**: tax is on nominal gains. The basis, realized gains and losses carried forward are deflated every month, so a real run of a lump-sum plan is exactly the nominal run divided by the CPI path.
- **Outputs**: taxes paid along the way (dividends, gains), tax to cash out, after-tax final value, multiple and IRR, and tax drag (the IRR of the same run without tax minus the after-tax IRR).
- **UI**: an Account switch in "Your plan" applies to every page and every cache key. The Data page has the three rates, an editable yield and ordinary-income share per fund, and a switch for the bond funds' actual interest. In a taxable account the results tables add after-tax columns, the start-dates page compares outcomes after tax, and the takeaways say which rules triggered the most tax.
- Out of scope: state taxes (and their exemption for Treasury interest), choosing which tax lots to sell, loss harvesting, wash sales, the $3,000 of losses deductible against income, the history of actual stock-fund yields, and income tax on withdrawals from a tax-deferred account.

## Contribution timing within the month (`bt/engine.py`, `bt/rolling.py`)

- **Contribution day**: `month_end` (the default, unchanged and bit-identical) or day N, 1–28. With day N, each month's step is the first trading day on or after the Nth, so a weekend or holiday pushes it later. In February a day-27 or day-28 step can land on 1–3 March; it still counts as February's step.
- **The whole step moves**: market returns, then the contribution or withdrawal, then the rule's trades, all on the step date. There are still 12 steps a year and one per calendar month. Calendar rules, the yearly raise and withdrawal anniversaries still count steps, and a run of Y years has 12Y steps.
- **Step returns** compound the daily returns between consecutive step dates: after one step's close, up to and including the next step's close. Steps are labelled by their actual date. A fund's return for a span counts only if the fund had data by the previous step. The trading calendar is the union of every fund's dates. A month whose step can't be known yet is left out: its day N comes before the data starts, or the data ends before the step. Days after the last step (an unfinished span) are dropped, as the unfinished last month is now.
- **Start dates**: runs and rolling windows start on a step date. Picking a start month means that month's step.
- **Drawdowns**: daily paths and the rolling runner's daily drawdowns hold units fixed within each span between steps, so they still match.
- **Inflation**: each calendar month's CPI change is spread evenly (geometrically) across its trading days, as in real mode's daily returns. A span's inflation compounds those daily rates, so a span across two months gets each month's inflation pro rata by trading days. Real mode and the CPI raise of fixed-rate withdrawals use the span inflation. For the data's unfinished last month, the daily rate assumes at least as many trading days as weekdays.
- **UI**: "Your plan" has a Contribution day selector (Month-end, Day 1 … Day 28) that applies to every page and every cache key. The What if… page compares the same plan with month-end, day-1 and day-15 contributions, plus the plan's own day if it is different.
- Bi-weekly schedules are out of scope; twice a month, weekly and daily are covered next.

## Contribution schedules (`bt/deposits.py`, `bt/engine.py`)

- **How often**: `monthly` (the default, unchanged and bit-identical), `semi_monthly`, `weekly` or `daily`. The plan keeps its monthly amount, split evenly over that month's contribution days, so every schedule has put in the same total by each monthly step.
- **Which days**: the days leading up to each monthly step, after the previous one. `daily` = every trading day; `weekly` = the last trading day of each week; `semi_monthly` = the step plus a partner day about half a month earlier (the 15th for a month-end step; for a day-N step, day N + 15 if N ≤ 13, day N − 15 if N ≥ 16, month-end if N is 14 or 15). A span with no such day gets its money on the step. The start date is unchanged (lump sum plus the first month's amount), and nothing is added after the last contribution step, so more frequent also means about half a month earlier at most.
- **Rules**: between monthly steps a rule only places new money and never sells: `none`, `calendar` and `band` split it by target; `buy_only` and `hybrid` fill the most underweight funds first. Calendar dates, bands and `k × target` are checked at the monthly steps only.
- **Still monthly**: withdrawals, tax bills, the yearly raise, Monte Carlo sampling and every result reported by month.
- **Units** are bought at that day's NAV, so drawdowns aren't masked by the new money.
- **Trading costs** are charged on every contribution. They are per dollar, so a more frequent schedule costs no more; a fixed fee per order would.
- **Taxes**: money added inside a month is taxed on the part of that month's dividend it was held for (by trading days), and in real mode its basis is deflated for the same part. Its shares count as bought at the step that ends the month. A tax bill comes out of the money arriving on the step itself, so off `monthly` it leads to sales more often.
- **IRR** counts each month's money as one cash flow on its average day.
- **UI**: a "How often" selector in "Your plan" for every page. The What if… page compares the four schedules.

## Inflation: nominal or real dollars (`bt/data.py`, `bt/engine.py`)

- Inflation comes from FRED `CPIAUCNS` (CPI-U, not seasonally adjusted, monthly from 1913), cached like the other downloads. FRED labels each month by its first day; that value is used for the month's month-end label. Months CPI hasn't been published for yet are filled at a config fallback rate (2.5%/yr) and listed in the UI.
- A **Nominal / Real** switch applies to every page. Nominal is the default and is unchanged.
- **Real mode** deflates every monthly fund return by that month's CPI change *before* the engine runs: `(1 + r) / (1 + π) − 1`. Daily returns (used for drawdowns) are deflated by spreading each month's inflation evenly across its trading days, so they compound to the deflated monthly return. The engine and rules don't change.
- In real mode the contribution amounts are read as constant purchasing power at the start date (in nominal terms they rise with inflation), and every result is in **start-date dollars**.
- Leveraged-fund simulation uses nominal borrow rates; deflation happens after the fund returns are built.
- Charts, tables and takeaways say which kind of dollars they show. In real mode the takeaway quotes the cumulative inflation over the run (or the range across rolling windows).
- The Data page shows yearly CPI inflation and lists any fallback-filled months.

## Monte Carlo: resampled history (`bt/montecarlo.py`)

- **What it does**: makes many possible futures by replaying past months in a new order, and runs the plan through each one. It can only reshuffle what happened; it is labelled "Resampled history, not a forecast."
- **Sampler**: a stationary block bootstrap. Each path is a chain of blocks of consecutive historical months. Every block starts at a random month of the pool, block lengths are geometric with a 12-month average, and a block that reaches the end of the pool wraps to its start. A block length of 1 gives independent months.
- **Sampled jointly**: a sampled month brings every fund's return, its daily path within the month, that month's inflation and the bond funds' payout yields, so the links between funds and with inflation are kept within each block.
- **Pool**: the months where every fund in the portfolio has data, optionally only from a chosen year on. Portfolios whose funds go back different distances resample different histories; the UI says so.
- **Same engine**: the sampler only replaces the returns, so contribution timing, trading costs, taxes, withdrawals and real dollars work unchanged, and drawdowns stay daily.
- **Repeatable**: 2,000 paths, 12-month blocks and a fixed seed by default (`montecarlo` in `settings.yaml`). Every rule, and every portfolio with the same pool, runs on the same paths.
- **Outputs**: one row per path with the rolling runner's metrics, so percentiles are computed the same way; value percentiles (5/25/50/75/95) by month for a fan chart; the share of paths that end at or above a target value, that end below what was put in, and (with withdrawals) that never ran out. In a taxable account the shares use the after-tax final value.
- **UI**: a **What might happen?** page with the fan chart, those chances, the percentile table, a target value, a "use history from" year, and sampling settings (paths, block length, seed).
- **Speed**: 2,000 paths × 30 years × 5 rules in under about 10 s.

## Forecasts from return assumptions (`bt/forecast.py`, `bt/montecarlo.py`)

- **In scope**: forecasts that run the plan through resampled history shifted to a stated return assumption. The assumption is always shown, always the user's to change, and labelled as an assumption.
- **Out of scope**: predicting where the market goes next (price, macro or machine-learning models, market timing); changing weights, contributions or rules because of a forecast; parametric return models (normal or fat-tailed); and presenting any forecast as the default or as advice.
- **An assumption** is a compound yearly return in actual dollars for each group (stocks, bonds, long Treasuries), plus the T-bill rate and inflation. Every unleveraged fund takes its group's number unless it is set on its own.
- **How it is applied**: each fund's monthly growth is multiplied by one constant, so that its compound return over that portfolio's pool of months equals the assumption. The constant is spread evenly over each month's trading days. Inflation is shifted the same way. Volatility, crashes and the links between funds still come from history, and the rest of the engine doesn't change.
- **Leveraged and inverse funds** follow from their underlying fund and can't be set: yearly log return changes by `L × (the underlying's change) + (1 − L) × (change in the T-bill rate)`.
- **Starting numbers** (`forecast` in `settings.yaml`): bonds, long Treasuries, T-bills and inflation from FRED (`GS10`, `GS20`, `TB3MS`, `T10YIE`), with dated values in settings as the fallback; stocks = the S&P 500's real return since 1928 plus that inflation. Presets: the starting numbers, a valuation-based stock return (1 / CAPE plus inflation), and history's averages.
- **UI**: only on **What might happen?**, behind a switch: **As in history** (the default, unchanged and bit-identical) or **My assumptions**. The page then shows what is assumed next to history, the chances under both, and the chances if stocks return 2 points a year less or more.
- **Track record**: `python -m bt.forecast --check` makes each forecast from every past start with only earlier data and compares it with what happened.

## Rolling windows (`bt/rolling.py`)

- For window lengths of 20 and 30 years (configurable; the app offers 10, 15, 20, 25 and 30), run every monthly start date where full data exists. Name the portfolios left out because their history is shorter than one window.
- For each variant × rule, report the 5th, 25th, 50th, 75th and 95th percentiles of: final value, final value / total contributed, money-weighted return (IRR), max drawdown, and peak effective leverage.
- Flag the overlap problem in the UI: show how many windows there are and how many of them include each major crash (2000–02, 2008–09, 2020, 2022).
- Must be fast enough for interactive use: about 600 start dates × 6 variants × 5 rules in under ~30s. Vectorize or use numba if needed.

## Portfolios to preload (`config/portfolios.yaml`)

- `60_40`: VOO 60, BND 40 (first, so the app opens on a mix whose rules differ)
- `100_voo`: VOO 100
- `100_qqq`: QQQ 100
- `100_tqqq`: TQQQ 100
- `upro_tmf_55_45`: UPRO 55, TMF 45

Contribution defaults are placeholders: initial = 1000, monthly = 100, yearly step = 10. I'll set the real values in the UI.

## UI (`app.py`)

- Sidebar: pick portfolios (multi-select), rule(s), band/k parameters, contribution schedule and contribution day, account type, an optional withdrawal phase, nominal or real dollars, window length, LETF assumptions.
- Tabs:
  1. **Single run**: value chart (log scale toggle), contributions line, drawdown chart, weights-over-time stacked area, and the same run with month-end, day-1 and day-15 contributions.
  2. **Rolling**: percentile table (variants as rows), box or fan chart of final value / contributed, and a scatter of median outcome vs. 5th-percentile outcome.
  3. **Leverage drift**: effective leverage over time per rule, highlighting how buy-only lets TQQQ grow.
  3b. **Will it last?** (with a withdrawal phase): success rates, success rate by withdrawal rate, and every window's value path with depleted runs highlighted.
  3c. **What might happen?**: Monte Carlo fan chart, chances of reaching a target, and percentiles across resampled paths.
  4. **Data check**: spliced series with proxy boundaries, simulated vs. actual for every leveraged and inverse fund, and yearly CPI inflation.
- A small footer: "Simulation based on historical data, not advice."

## Public site (`bt/snapshot.py`, `ui/public.py`)

- The same code serves a public, searchable site on Streamlit Community Cloud when `BT_PUBLIC=1`. Without it, the local app is unchanged.
- Visitors keep their portfolios by downloading and uploading a YAML file. Nothing they enter is written to disk, and visitors never see each other's portfolios.
- Market data comes from a file refreshed weekly (Sundays) by a job in a private repo. The site never downloads from the data providers, and shows the date prices run through, with a warning when they are old.
- Paths and portfolios are capped, and heavy calculations queue, to stay within the free host's memory.
- A short introduction, data credits, a privacy note, and the "not advice" line on every page. Pages must be usable at phone width.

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
