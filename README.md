# Backtest Dashboard

**Try it online: [backtest-dashboard.streamlit.app](https://backtest-dashboard.streamlit.app)** (it may take a minute to wake up)

![Backtest Dashboard's What might happen? page, with a fan chart of 2,000 resampled paths for a 60/40 portfolio over 20 years](.github/images/what-might-happen.png)

*The **What might happen?** page: a 60/40 portfolio run through 2,000 resampled histories.*

A personal Streamlit tool for comparing long-term ETF allocations, including leveraged and inverse ETFs, under a rising contribution schedule and custom rebalancing rules. It explores history, and can show what a plan would do under returns you assume; it doesn't predict markets or give advice.

What it does that testfol.io / Portfolio Visualizer don't:

- **Buy-only rebalancing**: new money goes to the most underweight funds, nothing is ever sold.
- **Hybrid rule**: buy-only, plus a sell-down to target when a fund passes k × its target weight.
- **Rising contributions**: initial lump sum, then a monthly amount that steps up every year, added monthly, twice a month, weekly or daily.
- **Rolling windows**: every monthly start date for 10- to 30-year horizons, summarized as percentiles, across many portfolios and rules at once.
- **Resampled history (Monte Carlo)**: thousands of possible futures made from real past months, run through the same rules, costs and taxes.
- **Your own return assumptions**: the same futures, shifted so each fund's average return is one you choose, next to what history alone gives.
- **Transparent leveraged- and inverse-ETF simulation**: you control each fund's expense ratio and borrowing cost, and the app shows how each simulation tracks its real fund (TQQQ, SSO, UPRO, QLD, TMF, SH, SPXU, PSQ, SQQQ).

## Funds

22 funds, each with history extended back by proxies (see Assumptions):

| Category | Funds |
|---|---|
| US stocks | VOO, QQQ, QQQM, AVUV, VTI |
| International and global stocks | AVDV, VYMI, VT, VXUS, VEA, VWO |
| Bonds | BND, TLT |
| Leveraged | TQQQ (3× Nasdaq-100), SSO (2× S&P 500), UPRO (3× S&P 500), QLD (2× Nasdaq-100), TMF (3× long Treasuries) |
| Inverse | SH (−1× S&P 500), SPXU (−3× S&P 500), PSQ (−1× Nasdaq-100), SQQQ (−3× Nasdaq-100) |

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

The first launch downloads price data (Yahoo Finance, Ken French data library, FRED) into `data/cache/` and takes a little longer. After that, cached data is reused and refreshed once it is more than 24 hours old. If a download fails, the last cached copy is used and the app tries again ten minutes later. If that leaves a fund's prices behind the others', its history ends with its last complete month, and the pages that use it say so.

The first page load takes a few seconds. Each page computes only when you open it, and results are cached, so changing inputs afterwards is quick.

### The pages

The sidebar holds **Your plan** (lump sum, monthly contribution, how often it goes in, yearly raise, contribution day, nominal or real dollars, a tax-deferred or taxable account, and an optional **Then withdraw** phase), which every page uses. Each page has its own controls at the top, opens with a one-paragraph takeaway written from the results, and keeps technical terms (IRR, TWR CAGR, max drawdown…) as labels: hover or tab to one for a plain-language explanation.

| Page | Shows |
|---|---|
| **Portfolios** | Edit one portfolio at a time: each fund with a plain description and a weight, a fund picker grouped by category (with leverage and the year real data starts), the mix as a bar, effective leverage (plus gross exposure when an inverse fund is held), and a check that weights add up to 100% (with a one-click rescale). New, Duplicate, Rename and Delete. Edits apply to every page at once; **Save to portfolios.yaml** keeps them. |
| **What if I'd started in…?** | One portfolio from a chosen start month: a results table per rule, value (with contributions), daily drawdown, and weights over time. **Does the contribution day or schedule matter?** reruns the same plan with month-end, day-1 and day-15 contributions (plus your plan's day), then monthly, twice a month, weekly and daily. |
| **How do all start dates compare?** | Every valid start date for 10-, 15-, 20-, 25- or 30-year windows: a percentile table, box plots of final value ÷ contributed, a median vs. 5th-percentile scatter, and how few of the windows are truly independent. |
| **Will it last?** | With **Then withdraw** on: how often the money lasted from every start month (per portfolio and rule), success rate by withdrawal rate, and every window's value path with the ones that ran out highlighted. |
| **What might happen?** | Monte Carlo: your plan run through 2,000 futures made by replaying past months in a new order. A fan chart of portfolio value, the chances of reaching a target, of ending below what you put in or (with withdrawals) of the money lasting, and the same percentile table. Choose which year's history to start from, and the sampling settings. Switch **Returns** to **My assumptions** to set the yearly return of stocks, bonds and long Treasuries yourself. |
| **Leverage creep** | Effective leverage (Σ weight × leverage) over time for each rule, how far the leveraged or inverse fund drifts from its target, and peak leverage across rolling windows. With an inverse fund, gross exposure (Σ weight × \|leverage\|) is shown next to net. |
| **Data and assumptions** | A tracking table for every simulated fund, per-fund cost inputs with simulated vs. actual charts, trading costs (on/off, commission, an editable half-spread per fund), tax rates, an editable dividend yield and ordinary-income share per fund, and a switch for the interest bond funds actually paid, each fund's spliced history with proxy hand-over points marked, and yearly CPI inflation. |

The look ("Engineering paper": drafting blue on cool paper, or blueprint in dark mode, Barlow type) is set in `.streamlit/config.toml` and `ui/style.css`. Switch light/dark in Streamlit's Settings menu.

## The public site

The same code also runs as a [public site](https://backtest-dashboard.streamlit.app) on Streamlit Community Cloud, switched on by the environment variable `BT_PUBLIC=1`. Without it, nothing below applies. On the public site:

- Visitors **download** their portfolios as a YAML file and **upload** it next time. Nothing is saved on the server, and each visitor has their own portfolios.
- Monte Carlo paths and the number of portfolios are capped, and heavy calculations run one at a time (`public` in `config/settings.yaml`).
- Market data comes only from a file that a weekly job publishes. The site never contacts Yahoo, FRED or Ken French itself.

**How the data gets there.** The private repo `backtest-data` runs `deploy/refresh-data.yml` (a copy of its `.github/workflows/refresh-data.yml`: keep the two the same) every Sunday. It checks out this repo's `main`, refreshes every series, checks that the market builds, and replaces `snapshot.zip` on the release named `data`. A series that fails or comes back shorter keeps its previous copy, and the job then fails after publishing so that GitHub sends an email. The site looks for a newer file every 6 hours.

**Secrets**, in the app's settings on Streamlit (all in quotes):

```toml
BT_PUBLIC = "1"
BT_DATA_REPO = "mattblferrer/backtest-data"
BT_DATA_TOKEN = "github_pat_..."
```

The token is a fine-grained GitHub token limited to the `backtest-data` repo with **Contents: Read-only**. Never commit it.

**Looking after it**

- *Deploy a change*: push to `main`, which goes live without waiting for the tests. Run `pytest` first; the same tests then run on Linux (`.github/workflows/tests.yml`).
- *Undo a change*: `git revert` the commit and push.
- *Refresh the data now*: in `backtest-data`, **Actions**, then run the job by hand.
- *Renew the token* before it expires: create a new one on GitHub and replace `BT_DATA_TOKEN` in the app's secrets. With an expired token the running site keeps the data it has, but can't load any after a restart.
- *Try public mode locally*:

```powershell
$env:BT_PUBLIC = "1"; $env:BT_DATA_REPO = "mattblferrer/backtest-data"; $env:BT_DATA_TOKEN = gh auth token
streamlit run app.py      # close this window afterwards to go back to normal
```

## Command-line tools

```powershell
python -m bt.data --refresh       # re-download everything (prices, T-bill, CPI) and print a summary of every series
python -m bt.letf --validate      # every simulated fund vs. its real fund (+ saves data/cache/<fund>_validation.html)
python -m bt.letf --validate SQQQ # one fund
python -m bt.rolling --bench      # time all portfolios x rules x window lengths, print summary tables (--real: inflation-adjusted)
python -m bt.rolling --withdraw   # success rates of the withdrawal plan in settings.yaml (--rate 0.035, --strategy, --real)
                                  # both take --day 15 (contributions on the first trading day on or after the 15th)
                                  # and --frequency weekly (semi_monthly, weekly or daily contributions)
                                  # and --taxable (a taxable account)
python -m bt.montecarlo           # Monte Carlo percentiles next to rolling windows (--years, --paths, --block, --seed, --from-year, --withdraw, ...)
python -m bt.forecast             # today's starting numbers for return assumptions (--check: how good such forecasts would have been)
pytest                            # offline tests (synthetic data, about a minute)
pytest -m network                 # tests on real downloaded data, including a headless run of the app
```

## Changing things

**Add or edit a portfolio**: on the **Portfolios** page, or directly in `config/portfolios.yaml`. Weights are in percent and must sum to 100. Quote the name (`"60_40":`), because YAML reads unquoted names like `60_40` as the number 6040 (the page's Save does this for you).

**Add a fund or swap a proxy**: `config/settings.yaml`.
- `sources` defines raw series: a Yahoo fund (`type: yahoo`), a price-only index plus an assumed dividend yield (`yahoo_index`), a Ken French portfolio or factor sum (`fama_french`, with `column` or `columns`), a simulated leveraged or inverse fund (`letf`), or a daily-rebalanced mix of other funds (`blend`).
- `funds` lists each fund's `chain`, from the real fund back through its proxies, its leverage factor (negative = inverse), a `category` and a `label` (the plain description the UI shows). Earlier dates are filled from the next link in the chain.
- A new fund needs only these entries (plus a `letf` entry if it's simulated). It gets its own chart color automatically.

**Leveraged and inverse ETF assumptions**: `letf` in `config/settings.yaml`, or live on the **Data and assumptions** page. For leverage L (negative for inverse funds) the simulated daily return is

```
L × index return − expense ratio / 252 + (1 − L) × T-bill / 252 − |1 − L| × borrow spread / 252
```

floored at −100% (a wiped-out fund stays at 0). A leveraged fund pays the T-bill rate on what it borrows; an inverse fund earns it on its cash collateral. The T-bill rate is FRED's daily `DTB3` from 1954, monthly `TB3MS` for 1934–1953, and a 3% fallback before that. Each fund's borrow spread is calibrated so its simulated CAGR matches the real fund since launch (`python -m bt.letf --validate`):

| Fund | L | Index | Since | Spread | Gap at spread 0 |
|---|---|---|---|---|---|
| TQQQ | 3 | ^NDX + 0.7% yield | 2010-02 | 0.32% | +0.87%/yr |
| SSO | 2 | VOO chain | 2006-06 | 0.71% | +0.82%/yr |
| UPRO | 3 | VOO chain | 2009-06 | 0.64% | +1.69%/yr |
| QLD | 2 | ^NDX + 0.7% yield | 2006-06 | 0.39% | +0.48%/yr |
| TMF | 3 | TLT chain | 2009-04 | 0.50% | +0.94%/yr |
| SH | −1 | VOO chain | 2006-06 | −0.12% | −0.21%/yr |
| SPXU | −3 | VOO chain | 2009-06 | 0.00% | +0.01%/yr |
| PSQ | −1 | ^NDX + 0.7% yield | 2006-06 | 0.03% | +0.05%/yr |
| SQQQ | −3 | ^NDX + 0.7% yield | 2010-02 | 0.15% | +0.30%/yr |

With the calibrated spreads every fund's tracking difference is within ±0.01%/yr. (SH's spread is slightly negative: it earned a little more than the T-bill rate on its collateral.)

**Inflation**: `inflation` in `config/settings.yaml`: the FRED CPI series (`CPIAUCNS`) and the fallback rate (2.5%/yr) used for months CPI hasn't been published for yet.

**Monte Carlo**: `montecarlo` in `config/settings.yaml`: the number of paths, the average block length, the random seed and the page's starting target.

**Return assumptions**: `forecast` in `config/settings.yaml`: each fund's group, the fund each leveraged or inverse fund tracks, the starting numbers used when FRED can't be reached, and the CAPE ratio with the date it was looked up.

**Defaults** (contributions, contribution day, withdrawals, window lengths, rule parameters, crash dates): `defaults` and `crashes` in `config/settings.yaml`. `window_choices` is what the app offers; `window_years` is what the command-line tools run, and its first entry is the app's starting choice.

## Rules

| Rule | Behavior |
|---|---|
| `none` (**No rebalancing** in the app) | Contributions split by target weight; never rebalances. |
| `calendar` | Full rebalance to target every 1, 3 or 12 months, counted from the start date. |
| `band` | Full rebalance when any fund drifts beyond ± x percentage points, or ± y% of its own target. |
| `buy_only` | Each contribution tops up the most underweight fund first, then shares out once funds catch up with each other. Never sells. |
| `hybrid` | Buy-only, plus selling any fund above k × target back down to target. The proceeds join that month's contribution. |

Withdrawals: `none` sells pro rata to what you hold; `calendar` and `band` rebalance to target on the reduced total when due or breached, and otherwise sell pro rata; `buy_only` becomes sell-only, trimming the most overweight fund first and never buying; `hybrid` sells funds above k × target first, then trims the most overweight.

Timing: the initial lump sum and first monthly contribution are invested at target weights on the start date. Each later month applies market returns, adds the contribution, then applies the rule, then pays trading costs on the rule's trades. The run's last step is valuation only. That gives exactly 12 contributions per year. With a withdrawal phase, the last W years take a withdrawal at each step instead (with no contribution years, the first one comes out of the lump sum on the start date). Each month's step is its last trading day by default. With a **contribution day** N (1–28), it is the first trading day on or after the Nth instead. The whole step moves (returns since the last step, then the contribution or withdrawal, then the rule's trades), so a weekend or holiday pushes it later, and a day-28 February step can land on 1 or 2 March.

## Assumptions and limitations

- **Proxies before launch.** Most funds are young, so earlier history comes from proxies:
  - VOO: SPY, then ^SP500TR (from 1988), then ^GSPC plus an assumed 3% dividend yield (before 1988).
  - QQQ / QQQM: ^NDX plus an assumed 0.7% yield (before 1999).
  - TQQQ, QLD, PSQ, SQQQ: simulated from ^NDX plus yield (back to 1985). SSO, UPRO, SH, SPXU: simulated from the VOO chain (back to 1928). TMF: simulated from the TLT chain (back to 1986).
  - AVUV / AVDV / VYMI: Ken French small-value, developed ex-US small-value and developed ex-US large-value portfolios.
  - VTI: VTSMX (from 1992), then the Ken French US market (1926). VXUS: VGTSX (1996), then Ken French developed ex-US market (1990; no emerging markets in that stretch). VEA: VTMGX (1999), then the same Ken French series. VWO: VEIEX (1994; there is no daily Ken French emerging-markets series, so VWO starts in 1994). BND: VBMFX (1986). TLT: VUSTX (1986). The Vanguard mutual funds track their ETFs within 0.3%/yr over the overlap.
  - VT: before 2008, 60% VTI chain + 40% VXUS chain, rebalanced daily (it grew 0.7%/yr faster than VT over their overlap).

  These are approximations of what the funds would have done. Constant dividend yields are the crudest part.
- **Rolling windows overlap heavily.** With data back to 1985 (Nasdaq) or 1990 (developed ex-US), a 30-year window has only one independent stretch of history. The percentiles describe *when you started* within that one history, not independent outcomes. The **How do all start dates compare?** page shows the counts.
- **Assumed returns are only as good as the assumption.** They move every replayed month by a constant, so the average changes but crashes, volatility and the links between funds stay as they were. Leveraged and inverse funds follow the fund they track: at 8.1% a year for the Nasdaq instead of its past 14.9%, TQQQ goes from 14.8% to about −6%. Bond yields have been a good guide to the next 10 years; stock valuations have a mixed record, so they are an option and not the starting point. In a taxable account, bond funds' dividend tax still uses their actual past payouts.
- **Monte Carlo is resampled history, not a forecast.** Each path is a chain of random stretches of past months, 12 months long on average (a stationary block bootstrap). All funds and inflation replay the same month together, so they move together as they did. It can only reuse months that happened. Things to keep in mind:
  - The range is much wider than the rolling windows', and that's the point: overlapping windows understate it. Over 30 years, 100% VOO's IRR runs from 2.0% (5th percentile) to 15.7% (95th) resampled, against 7.5% to 13.9% across rolling windows. The 4% rule lasts in 83% of paths, against 89% of windows.
  - Patterns slower than a stretch get cut up, such as a crash and its long recovery or a decade of inflation. That tends to widen the range. With 120-month stretches VOO's 5th-to-95th-percentile IRR range narrows from 13.6 to 11.2 points.
  - Portfolios replay the months all their funds have, so 100% VOO draws on 1928 onward and 100% QQQ only on 1985 onward, a kind period. Set **Use history from** to compare them on the same months.
  - The good tail of leveraged funds is not believable: the 95th percentile of 100% TQQQ over 30 years is over 9,000× what was put in, from chaining its luckiest stretches.
- **Trading costs are a flat cost per dollar traded.** Every buy and sell pays half the fund's bid/ask spread plus a commission (`costs` in `config/settings.yaml`, or live on the **Data and assumptions** page): 0.5 bp for the large, liquid unlevered funds and 3 bp for AVUV, AVDV, VYMI and the leveraged and inverse funds, with no commission. These are starting estimates not yet checked against live quotes. Costs are constant over time, so they are too low for the proxy decades, when spreads and commissions were far wider. The rule picks its trades as if trading were free; the engine then takes the costs out of the sale proceeds and buys a little less. Costs lower the portfolio's value, not what you put in. They also apply to the start date's purchase and to every contribution. At these rates costs are small: over 20-year windows a monthly-rebalanced 55/45 UPRO/TMF mix pays a median 0.15% of its final value, and the rule ranking doesn't change. Switch costs off to get the free-trading results exactly.
- **Taxes are off by default and simplified when on.** The sidebar's **Account** switch is **Tax-deferred** (no tax) or **Taxable**. A taxable account pays:
  - *Tax on dividends and interest* every month: the fund's yield × its rate / 12. Stock funds' dividends pay the dividend rate (15%). Payouts of bond, leveraged and inverse funds pay your ordinary income rate (22%; set your own bracket on the **Data and assumptions** page). What's left is reinvested and adds to the cost basis, so it isn't taxed again as a gain.
  - *Yields* are each fund's average since launch, held constant, which is too low for stock funds' proxy decades (the S&P 500 paid 3–6% before 1990). BND and TLT instead use what they and their proxy mutual funds actually paid (Yahoo distributions since 1987 and 1986): BND 8.9% in 1988, 2.0% in 2021. TMF keeps a constant yield.
  - *Capital gains tax* on each anniversary of the start date, on the year's realized gains at average cost, less losses carried forward. The oldest shares are sold first. Shares held a year or more pay the long-term rate (15%) and the rest your ordinary income rate. The bill comes out of that month's contribution, and the rule sells something only if the contribution doesn't cover it. Short-term rates turn out to matter little: after the first year there are nearly always old shares to sell.
  - *Tax to cash out*: results show the final value both before and after the tax due if you sold everything at the end.

  Tax is on nominal gains even in real-dollar mode, as in law. International stock funds' dividends are treated as fully qualified, which is a little too kind. There are no state taxes, no choice of tax lots, no loss harvesting, and no income tax on withdrawals from a tax-deferred account.
- **Nominal dollars by default; real dollars optional.** The sidebar's **Real (start-date $)** setting takes CPI-U inflation (FRED `CPIAUCNS`, not seasonally adjusted) out of every monthly return before the simulation runs, and spreads each month's inflation evenly over its trading days for daily drawdowns. Results are then in start-date dollars, and the contribution amounts are read as constant purchasing power (in actual dollars they rise with prices). Over the example portfolios' history, a 20-year window saw prices rise 37–245% (median 85%).
  - CPI for the latest month or two isn't published yet; those months use the 2.5%/yr fallback. October 2025 was never published (US government shutdown), so October and November 2025 are interpolated across the gap. The **Data and assumptions** page lists both.
  - Leveraged-fund borrowing costs use nominal T-bill rates, as in reality; the deflation happens after the fund's returns are built.
- **Withdrawals are monthly, in actual dollars.** **Fixed, raised with inflation** (the "4% rule") pays the rate times the value when withdrawals begin, monthly, raised by CPI on each anniversary. **Percent of value** pays the rate times the value on the last anniversary, in 12 monthly parts; it runs out only on a near-total loss within a year. In real mode the same withdrawals are shown in start-date dollars. If a withdrawal is more than what's left it takes the rest, the run is marked as having run out, and nothing more is paid. With costs on, sales are grossed up so you receive the full withdrawal. The 4% rule from a lump sum over 30-year windows: 100% S&P 500 (VOO chain, from 1928) lasted in 89% of 827 start months, failing in 1928–31, 1936–37, 1964–69 and 1972–73 starts. The usual quoted figure is ~95%: the constant 3% dividend yield assumed before 1988 understates the 4–6% the S&P paid before 1960, which makes the early windows pessimistic.
- **How often you contribute hardly matters.** Twice a month, weekly and daily split the same monthly amount over the days leading up to each monthly step, so the money goes in up to about half a month sooner. Over 20-year windows that moved the median final value by 0.1–0.4% for unleveraged mixes and up to about 1% for UPRO/TMF. With a 3× mix and a rule that sells at a limit, single start dates can move a lot either way, because a small nudge shifts a sale by a month. Costs are per dollar, so a fixed fee per order isn't covered.
- **Monthly decisions.** Rebalancing and withdrawals (and contributions, unless you split them up) happen once a month, at month-end unless you pick a contribution day. Drawdowns are still measured on daily data, holding the funds fixed between steps. With a contribution day, each month's inflation is spread evenly over its trading days, so a step that spans two months gets each month's share. The day hardly matters for a single fund or an unlevered mix: over 20-year windows, 100% VOO's median final value moves less than 0.4% against month-end (day 1, 15 or 28), and 60/40 VOO/BND's less than 1%. Individual windows move more (100% VOO: 90% of them within about ±7% for day 1 and ±2% for day 28), because each run also starts and ends on a different day. Rules that react to thresholds on leveraged funds are much more sensitive: a 55/45 UPRO/TMF band rule ends a median 17% higher with day-1 contributions over 20-year windows, almost all of it from where the rebalances fell around the March 2009 bottom. Windows overlap so heavily that one event like that shifts nearly all of them.
- **Leveraged-fund tracking varies with interest rates.** The simulation runs about 1–2%/yr behind the real fund in low-rate years and ahead in high-rate years. The constant spread only zeroes the full-period average. Simulations before 1954 use monthly T-bill averages, and before 1934 a flat 3%.
- **Inverse funds are held like any other fund.** Holdings can't go negative, and the most a fund can lose is what's in it. Effective leverage is the net Σ weight × leverage, which can fall below 1× or 0× with an inverse fund; gross exposure (Σ weight × |leverage|) is shown next to it. If a simulated fund ever fell 100% in a day it would stay at 0. No history here does: the worst simulated days are UPRO −61% (19 Oct 1987), SQQQ −56% (3 Jan 2001) and SPXU −50% (15 Mar 1933). Over decades, though, daily resets take the 3× and inverse funds through drawdowns of 98–100%.

## Project layout

```
app.py                  Streamlit entry point: theme CSS, sidebar ("Your plan"), page navigation
ui/state.py             shared session state, cached computation, widgets used by several pages
ui/page_*.py            one file per page
ui/public.py            what only the public site shows: introduction, credits, privacy note
ui/style.css            "Engineering paper" details (numerals, hover terms, graph-paper charts)
.streamlit/config.toml  theme: colors (light and dark), fonts
config/portfolios.yaml  named allocations (also saved from the Portfolios page)
config/settings.yaml    data sources, proxy chains, LETF costs, trading costs, crash dates, defaults
bt/data.py              downloads, parquet cache, proxy splicing
bt/snapshot.py          the public site's data file: build, check, publish, install
bt/letf.py              leveraged and inverse ETF simulation and validation
bt/engine.py            monthly portfolio engine (batched over start dates)
bt/rules.py             rebalancing rules
bt/rolling.py           rolling-window runner, percentiles, crash overlap
bt/deposits.py          contributions inside the month (twice a month, weekly, daily)
bt/montecarlo.py        Monte Carlo: resampled history (block bootstrap)
bt/forecast.py          return assumptions for Monte Carlo, and their track record
bt/metrics.py           CAGR, IRR, drawdown
bt/tax.py               taxable accounts: tax on payouts, cost basis, short- and long-term gains tax
bt/charts.py            Plotly figures, table formatting, HTML results table and mix bar
bt/glossary.py          plain-language help for every metric, term and rule
bt/narrative.py         auto-written takeaways for each page
bt/portfolios.py        portfolio validation, effective leverage, YAML save
deploy/refresh-data.yml weekly data job, copied into the private data repo
docs/SPEC.md            original spec
docs/IMPLEMENTATION_PLAN.md   build checklist with results and decisions per phase
tests/                  pytest (offline by default; `-m network` for real data)
```

---

*Simulation based on historical data, not advice.*
