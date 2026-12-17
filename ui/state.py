"""Shared state, cached computation and widgets for the dashboard pages.

Pages import this module; it owns everything that more than one page needs:
the session's working copy of the portfolios, inputs that persist across pages,
and the cached simulation calls. No finance logic lives here.
"""
from __future__ import annotations

import copy
import datetime as dt
import functools
import logging
import threading
from dataclasses import astuple
from pathlib import Path

import pandas as pd
import streamlit as st

from bt import charts, glossary
from bt import portfolios as pf
from bt.config import cache_dir, load_portfolios, load_settings, public_mode
from bt.data import build_fund, cached_first_date
from bt.deposits import FREQUENCIES
from bt.engine import (ContributionSchedule, cost_rates, daily_path, load_market, month_end_label, parse_step_day,
                       run_single)
from bt.forecast import (NUMBERS, Assumptions, assumption_table, assumptions, group_of, history_numbers, move_group,
                         starting_numbers, track_record)
from bt.letf import letf_funds, validate_letf
from bt.metrics import head_start, max_drawdown, summarize
from bt.montecarlo import Sampling, fan_percentiles, history_pool, montecarlo_paths, pool_table, run_montecarlo
from bt.rolling import TAX_METRICS, crash_overlap, percentile_table, run_rolling, success_by_rate, value_paths
from bt.rules import make_rule
from bt.snapshot import Snapshot, ensure_snapshot
from bt.tax import TaxPlan, tax_plan

SETTINGS = load_settings()
FUND_ORDER = list(SETTINGS["funds"])
FUND_LABELS = {f: spec.get("label", f) for f, spec in SETTINGS["funds"].items()}
LEVERAGE = {f: float(spec.get("leverage", 1)) for f, spec in SETTINGS["funds"].items()}
CATEGORIES = list(SETTINGS["categories"])
FUND_CATEGORY = {f: spec["category"] for f, spec in SETTINGS["funds"].items()}
LETF_FUNDS = letf_funds(SETTINGS)  # funds with a simulated history (leveraged and inverse)
DEFAULTS = SETTINGS["defaults"]
LIMITS = SETTINGS["public"]  # what a visitor to the public site can ask for (decision D47)
CSS = (Path(__file__).parent / "style.css").read_text(encoding="utf-8")

_RD = DEFAULTS["rules"]
_WD = DEFAULTS["withdraw"]
_COSTS = SETTINGS["costs"]
_SPREADS = _COSTS["half_spread_bps"]
_TAX = SETTINGS["tax"]
_MC = SETTINGS["montecarlo"]
_FC = SETTINGS["forecast"]
_FC_START = {**_FC["start"], "stocks": (1 + _FC["start"]["stocks_real"]) * (1 + _FC["start"]["inflation"]) - 1}
GROUP_LABELS = {g: spec["label"] for g, spec in _FC["groups"].items()}
FIRST_YEAR = 1926  # the earliest data any fund's proxies have
_YIELDS = _TAX["dividend_yield"]
_ORDINARY = _TAX["ordinary_share"]
FREQS = ["monthly", "quarterly", "yearly"]
DAY_OPTIONS = ["month_end", *range(1, 29)]  # contribution day choices (decision D25)

# Inputs that several pages share. They live in session state under these keys and are
# re-assigned at the top of every run, so switching pages never resets them.
PERSISTED = {
    "plan_initial": int(DEFAULTS["initial"]),
    "plan_monthly": int(DEFAULTS["monthly"]),
    "plan_step": int(DEFAULTS["yearly_step"]),
    "dollars": "nominal",  # "nominal" | "real" (start-date dollars)
    "contribution_day": DEFAULTS.get("contribution_day", "month_end"),  # "month_end" | 1-28
    "frequency": DEFAULTS.get("contribution_frequency", "monthly"),  # one of bt.deposits.FREQUENCIES
    # withdrawal phase: contribute for plan_accumulate years, then withdraw for plan_withdraw_years
    "withdraw_on": False,
    "plan_accumulate": int(_WD["accumulate_years"]),
    "plan_withdraw_years": int(_WD["years"]),
    "withdraw_strategy": _WD["strategy"],
    "withdraw_rate": round(float(_WD["rate"]) * 100, 4),  # percent a year
    "rules": list(charts.RULE_KINDS),
    "cal_freq": _RD["calendar"]["freq"],
    "band_abs": float((_RD["band"]["abs_band"] or 0) * 100),
    "band_rel": float((_RD["band"]["rel_band"] or 0) * 100),
    "hybrid_k": float(_RD["hybrid"]["k"]),
    "start": dt.date(1996, 12, 31),
    "horizon": 20,
    "window_years": int(DEFAULTS["window_years"][0]),
    "letf_fallback": round(SETTINGS["letf"]["borrow_rate"]["fallback"] * 100, 4),
    # one expense ratio and borrow spread per simulated fund, in percent
    **{f"letf_er::{f}": round(SETTINGS["letf"][f]["expense_ratio"] * 100, 4) for f in LETF_FUNDS},
    **{f"letf_spread::{f}": round(SETTINGS["letf"][f].get("borrow_spread", 0.0) * 100, 4) for f in LETF_FUNDS},
    # trading costs (basis points): on/off, one commission, one half-spread per fund
    "costs_on": True,
    "cost_commission": float(_COSTS.get("commission_bps", 0.0)),
    **{f"cost_spread::{f}": float(_SPREADS.get(f, _SPREADS.get("default", 0.0))) for f in FUND_ORDER},
    # taxes (percent): account type, three rates, one dividend yield and ordinary-income share per fund
    "account": _TAX["account"],  # "tax_deferred" | "taxable"
    "tax_dividend": round(float(_TAX["dividend_rate"]) * 100, 4),
    "tax_gains": round(float(_TAX["capital_gains_rate"]) * 100, 4),
    "tax_ordinary": round(float(_TAX["ordinary_rate"]) * 100, 4),  # short-term gains and interest
    "tax_interest_history": True,  # bond funds' actual payouts instead of their constant yields
    **{f"div_yield::{f}": round(float(_YIELDS.get(f, _YIELDS.get("default", 0.0))) * 100, 4) for f in FUND_ORDER},
    **{f"ord_share::{f}": float(_ORDINARY.get(f, _ORDINARY.get("default", 0.0))) * 100 for f in FUND_ORDER},
    # Monte Carlo ("What might happen?")
    "mc_target": int(_MC["target_value"]),
    "mc_from_year": FIRST_YEAR,  # = all the history there is
    "mc_paths": int(_MC["n_paths"]),
    "mc_block": int(_MC["mean_block_months"]),
    "mc_seed": int(_MC["seed"]),
    "returns_mode": "history",  # "history" | "assumed" (decision D42)
    # assumed yearly returns, T-bills and inflation (percent); today's values are filled in on first use
    **{f"fc_{k}": round(_FC_START[k] * 100, 2) for k in NUMBERS},
    "fc_own": [],  # funds that don't take their group's number
    **{f"fc_rate::{f}": round(_FC_START[g] * 100, 2) for f, g in _FC["fund_group"].items()},
    "fc_source": "",  # where the current numbers came from; "" until first use
}


# ---------------------------------------------------------------------------
# The public site (BT_PUBLIC=1; decisions D44-D47)
# ---------------------------------------------------------------------------
_turn = threading.RLock()


def heavy(fn):
    """On the public site, run this one at a time across all visitors, so that several big simulations at once
    can't use up the server's memory. Goes under the cache decorator, so cached results never wait.

    Never put it on something another heavy function calls through a cache (such as `get_market`): one visitor
    would hold the turn and wait for the cache entry while another holds the entry and waits for the turn.
    """
    @functools.wraps(fn)
    def run(*args, **kwargs):
        if not public_mode():
            return fn(*args, **kwargs)
        with _turn:
            return fn(*args, **kwargs)
    return run


def waiting(text: str) -> str:
    """Spinner text for a heavy function; on the public site it explains why it can take long."""
    return f"{text} This can take a minute or two when several people are using the site." if public_mode() else text


def max_paths() -> int:
    """Most Monte Carlo paths one run can have."""
    return int(LIMITS["max_paths"]) if public_mode() else 5000


def max_portfolios() -> int | None:
    """Most portfolios one visitor can have; None = no limit."""
    return int(LIMITS["max_portfolios"]) if public_mode() else None


def portfolios_full() -> bool:
    limit = max_portfolios()
    return limit is not None and len(portfolios()) >= limit


@st.cache_resource(show_spinner="Loading market data…", ttl=3600 * LIMITS["snapshot_check_hours"])
def _snapshot() -> Snapshot:
    return ensure_snapshot()


def use_snapshot() -> Snapshot | None:
    """Point the data layer at the published market data, looking for a newer copy every few hours.

    Called on every run, because a code update resets the data layer but not Streamlit's caches.
    None if there is no data at all (and a later run tries again).
    """
    try:
        snap = _snapshot()
        if not snap.directory.exists():  # something cleaned up the temp folder
            _snapshot.clear()
            snap = _snapshot()
    except Exception:
        logging.getLogger(__name__).exception("no market data")
        return None
    snap.activate()
    return snap


def init_state() -> None:
    """Runs before anything else on every run. Streamlit forgets a widget's value once a page without that widget
    runs, unless it is assigned again."""
    s = st.session_state
    for key, default in PERSISTED.items():
        s[key] = s.get(key, default)
    for key in s.get("remembered", ()):
        if key in s:
            s[key] = s[key]
    if "portfolios" not in s:
        s["portfolios"] = copy.deepcopy(load_portfolios())


def remember(key: str, default) -> str:
    """Start a page's own input at `default` and keep what is chosen while other pages are open. Returns the key.

    For inputs that only one page has (shared ones are in `PERSISTED`). Call it where the widget is made, and give
    the widget no value or default of its own.
    """
    s = st.session_state
    s.setdefault("remembered", set()).add(key)
    s.setdefault(key, default)
    return key


def remember_choice(key: str, options: list, default=None) -> str:
    """`remember` for a choice among `options`: back to `default` (or the first one) when the chosen option is gone."""
    if st.session_state.get(key) not in options:
        st.session_state[key] = default if default in options else options[0]
    return remember(key, options[0])


# ---------------------------------------------------------------------------
# Portfolios (session working copy)
# ---------------------------------------------------------------------------
def portfolios() -> dict[str, dict[str, float]]:
    return st.session_state["portfolios"]


def runnable() -> dict[str, dict[str, float]]:
    """Portfolios whose weights are complete and valid."""
    return {n: w for n, w in portfolios().items() if not pf.problems(w, FUND_ORDER)}


def ready_portfolios() -> dict[str, dict[str, float]]:
    """The `runnable` portfolios, after naming the ones that aren't. Stops the page if there are none."""
    broken_portfolios_note()
    ports = runnable()
    if not ports:
        st.info("No portfolio is ready to run. Fix one on the Portfolios page.")
        st.stop()
    return ports


def held_funds(ports: dict[str, dict[str, float]]) -> set[str]:
    return {f for w in ports.values() for f in w}


def variant_order() -> list[str]:
    return list(portfolios())


def is_leveraged(weights: dict[str, float]) -> bool:
    """Holds a leveraged or an inverse fund (any leverage other than 1×)."""
    return any(LEVERAGE.get(f, 1.0) != 1 for f in weights)


def has_inverse(weights: dict[str, float]) -> bool:
    return any(LEVERAGE.get(f, 1.0) < 0 for f in weights)


def gross_exposure(weights: dict[str, float]) -> float:
    """Σ weight × |leverage| (equals effective leverage when nothing is inverse)."""
    return pf.effective_leverage(weights, {f: abs(v) for f, v in LEVERAGE.items()})


def fund_badge(fund: str) -> str:
    """Markdown badge for a fund's leverage: orange for leveraged, violet for inverse, nothing for 1×."""
    lev = LEVERAGE.get(fund, 1.0)
    if lev == 1:
        return ""
    return f" :{'violet' if lev < 0 else 'orange'}-badge[{lev:g}×]"


@st.cache_data(show_spinner=False, max_entries=2)
def fund_first_dates(stamp: float) -> dict[str, pd.Timestamp | None]:
    """Each fund's first date of real (not proxy) history, from cached data only."""
    return {f: cached_first_date(f, SETTINGS) for f in FUND_ORDER}


def fund_option_label(fund: str) -> str:
    """'TLT: Long-term (20+ year) US Treasuries · real data from 2002' (leverage in the label already)."""
    first = fund_first_dates(data_stamp()).get(fund)
    since = f" · real data from {first:%Y}" if first is not None else ""
    lev = LEVERAGE.get(fund, 1.0)
    lev_note = f" · {lev:g}×" if lev != 1 and f"{abs(lev):g}×" not in FUND_LABELS.get(fund, "") else ""
    return f"{fund}: {FUND_LABELS.get(fund, '')}{lev_note}{since}"


def funds_by_category(funds) -> list[str]:
    """`funds` in category order (config order within a category)."""
    rank = {c: i for i, c in enumerate(CATEGORIES)}
    return sorted(funds, key=lambda f: (rank.get(FUND_CATEGORY.get(f), len(rank)), FUND_ORDER.index(f)))


def broken_portfolios_note() -> None:
    broken = [n for n, w in portfolios().items() if pf.problems(w, FUND_ORDER)]
    if broken:
        st.warning(
            f"Left out until fixed on the Portfolios page: {', '.join(broken)} "
            f"(weights don't add up to 100% or a fund is missing).",
            icon=":material/edit_note:",
        )


def short_history_note(ports: dict[str, dict[str, float]], overlap: pd.DataFrame, years: int) -> None:
    """Name the portfolios that rolling results leave out because their history is shorter than one window.

    overlap: `bt.rolling.crash_overlap`.
    """
    short = {v: ports[v] for v in overlap.index[overlap["windows"] == 0]}
    if short:
        first = pool_table(day_market(contribution_day()), short)["first"]  # first month of returns
        note = ", ".join(f"{v} (history from {d:%b %Y})" for v, d in first.items())
        st.warning(f"**Left out, with less than {years} years of history:** {note}. That includes the proxies used "
                   "before its funds existed.", icon=":material/event_busy:")


def weights_key(weights: dict[str, float]) -> tuple:
    return tuple((f, float(w)) for f, w in weights.items())


def ports_key(ports: dict[str, dict[str, float]]) -> tuple:
    return tuple((name, weights_key(w)) for name, w in ports.items())


# ---------------------------------------------------------------------------
# Inputs read by several pages
# ---------------------------------------------------------------------------
def letf_key() -> tuple:
    """Every simulated fund's (fund, expense ratio, spread) plus the fallback rate: part of every cache key."""
    s = st.session_state
    per_fund = tuple((f, s[f"letf_er::{f}"] / 100, s[f"letf_spread::{f}"] / 100) for f in LETF_FUNDS)
    return (per_fund, s["letf_fallback"] / 100)


def cost_key(funds) -> tuple:
    """(fund, cost per dollar traded) for `funds`, from the Data page's inputs; () when costs are off.

    Part of every simulation's cache key. Only the funds a run holds are included, so editing
    another fund's spread doesn't throw away cached results.
    """
    s = st.session_state
    if not s["costs_on"]:
        return ()
    spreads = {f: s[f"cost_spread::{f}"] for f in funds}
    rates = cost_rates(SETTINGS, sorted(funds), commission_bps=s["cost_commission"], half_spread_bps=spreads)
    return tuple(rates.items()) if any(rates.values()) else ()


def taxable() -> bool:
    """True when the plan's account is taxable."""
    return st.session_state["account"] == "taxable"


def tax_key(funds) -> tuple:
    """`TaxPlan` arguments for `funds` from the sidebar and the Data page; () in a tax-deferred account.

    Part of every simulation's cache key, with only the held funds' yields (as in `cost_key`).
    """
    s = st.session_state
    plan = tax_plan(SETTINGS, sorted(funds), account=s["account"], dividend_rate=s["tax_dividend"] / 100,
                    gains_rate=s["tax_gains"] / 100, yields={f: s[f"div_yield::{f}"] / 100 for f in funds},
                    ordinary_rate=s["tax_ordinary"] / 100, ordinary={f: s[f"ord_share::{f}"] / 100 for f in funds},
                    interest_history=s["tax_interest_history"])
    return () if plan is None else astuple(plan)


def build_tax(key: tuple) -> TaxPlan | None:
    return TaxPlan(*key) if key else None


def costs_phrase(on: bool) -> str:
    """How taxes and trading are charged, for captions."""
    account = ("in a taxable account (tax on dividends, interest and gains from selling)" if taxable()
               else "in a tax-deferred account (no taxes)")
    if not on:
        return f"{account}, with free trading (trading costs are off on the Data and assumptions page)"
    return (f"{account}, after trading costs (bid/ask spreads and commissions, set on the Data and assumptions "
            "page)")


def real_mode() -> bool:
    """True when the sidebar asks for real (start-date) dollars and CPI data is available.

    Call once per page run (it shows a warning when CPI is missing) and pass the result on.
    """
    if st.session_state["dollars"] != "real":
        return False
    if market().inflation is None:
        st.warning("Inflation data (CPI) couldn't be loaded, so results are in nominal dollars.",
                   icon=":material/cloud_off:")
        return False
    return True


def run_inflation(start: pd.Timestamp, years: int) -> float:
    """Cumulative CPI change over a run on the plan's contribution day (0.85 = prices up 85%)."""
    return float(day_market(contribution_day()).cumulative_inflation([start], int(years) * 12)[0])


def withdrawing() -> bool:
    """True when the plan has a withdrawal phase ("Then withdraw" in the sidebar)."""
    return bool(st.session_state["withdraw_on"])


def plan_years() -> int:
    """Run length set by the plan when it withdraws: contribution years plus withdrawal years."""
    s = st.session_state
    return int(s["plan_accumulate"]) + int(s["plan_withdraw_years"])


def withdraw_phrase() -> str:
    s = st.session_state
    return glossary.withdraw_phrase(s["withdraw_strategy"], float(s["withdraw_rate"]), int(s["plan_withdraw_years"]))


def schedule(frequency: str | None = None) -> tuple:
    """ContributionSchedule arguments; part of every simulation's cache key. frequency: None = the plan's.

    With withdrawals and no contribution years, the monthly amounts are never used, so they are
    left out (editing them then doesn't throw away cached results).
    """
    s = st.session_state
    frequency = frequency or s["frequency"]
    base = (float(s["plan_initial"]), float(s["plan_monthly"]), float(s["plan_step"]))
    if not withdrawing():
        return base + (0, _WD["strategy"], float(_WD["rate"]), frequency)
    if int(s["plan_accumulate"]) == 0:
        base, frequency = (base[0], 0.0, 0.0), "monthly"
    return base + (int(s["plan_withdraw_years"]), s["withdraw_strategy"], float(s["withdraw_rate"]) / 100, frequency)


def contributes() -> bool:
    """True when the plan adds money after its start date."""
    s = st.session_state
    return bool(s["plan_monthly"] or s["plan_step"]) and (not withdrawing() or s["plan_accumulate"] > 0)


def plan_problem() -> str | None:
    """Why the plan can't run, in plain words, or None."""
    s = st.session_state
    first = float(s["plan_initial"]) + (float(s["plan_monthly"]) if not withdrawing() or s["plan_accumulate"] else 0)
    if first <= 0:
        if withdrawing() and not s["plan_accumulate"]:
            return ("With no contribution years, withdrawals come out of the initial lump sum: set one in "
                    "**Your plan**.")
        return "Set an initial lump sum or a monthly contribution in **Your plan**."
    if withdrawing() and (s["withdraw_strategy"] == "fixed_rate" or real_requested()) and market().inflation is None:
        return "Inflation data (CPI) couldn't be loaded, and these withdrawals need it."
    return None


def real_requested() -> bool:
    return st.session_state["dollars"] == "real"


def check_plan(funds) -> None:
    """Stop the page with a warning when the plan can't run, and say which of the `funds` it holds have old prices."""
    problem = plan_problem()
    if problem:
        st.warning(problem, icon=":material/edit_note:")
        st.stop()
    stopped = day_market(contribution_day()).stopped()
    old = [f"{f} (last price {d.day} {d:%b %Y})" for f, d in stopped.items() if f in funds]
    if old:
        st.warning(f"**Newer prices couldn't be downloaded for {', '.join(old)}.** Results that hold "
                   f"{'it' if len(old) == 1 else 'one of them'} use the history up to then.",
                   icon=":material/cloud_off:")


def rule_specs() -> tuple:
    s = st.session_state
    band_abs, band_rel = s["band_abs"], s["band_rel"]
    if not band_abs and not band_rel:
        band_abs = 5.0
    params = {
        "calendar": {"freq": s["cal_freq"]},
        "band": {"abs_band": band_abs / 100 if band_abs else None, "rel_band": band_rel / 100 if band_rel else None},
        "hybrid": {"k": s["hybrid_k"]},
    }
    kinds = [k for k in charts.RULE_KINDS if k in s["rules"]]
    return tuple((k, tuple(sorted(params.get(k, {}).items()))) for k in kinds)


def build_rule(spec: tuple):
    kind, params = spec
    return make_rule(kind, **dict(params))


def rule_name(spec: tuple) -> str:
    return repr(build_rule(spec))


def rules_by_name(weights: dict[str, float], specs: tuple) -> dict[str, tuple]:
    """The rules worth running for a portfolio, by name: for a single fund just one, as `charts.ANY_RULE`."""
    return {charts.ANY_RULE: specs[0]} if len(weights) == 1 else {rule_name(spec): spec for spec in specs}


# ---------------------------------------------------------------------------
# Cached computation
# ---------------------------------------------------------------------------
def letf_settings(per_fund: tuple, fallback: float) -> dict:
    """Settings with the sidebar's LETF assumptions applied (see `letf_key`)."""
    s = copy.deepcopy(SETTINGS)
    for fund, er, spread in per_fund:
        s["letf"][fund]["expense_ratio"] = er
        s["letf"][fund]["borrow_spread"] = spread
    s["letf"]["borrow_rate"]["fallback"] = fallback
    return s


def data_stamp() -> float:
    """Latest cache-file modification time: part of every cache key so refreshed data recomputes."""
    files = list(cache_dir(SETTINGS).glob("*.parquet"))
    return max((f.stat().st_mtime for f in files), default=0.0)


@st.cache_resource(show_spinner="Loading and splicing price data…",
                   max_entries=int(LIMITS["max_markets"]) if public_mode() else 4)
def get_market(letf: tuple, stamp: float):
    return load_market(letf_settings(*letf))


def market():
    """The month-end market (data and assumptions; the Data page)."""
    return get_market(letf_key(), data_stamp())


def contribution_day() -> int | None:
    """The plan's contribution day: None for month-end, else 1-28. Part of every simulation's cache key."""
    return parse_step_day(st.session_state["contribution_day"])


def compare_days() -> list[int | None]:
    """Contribution days the What if page compares: settings' `compare_days` plus the plan's own day."""
    days = {parse_step_day(d) for d in DEFAULTS.get("compare_days", ["month_end", 1, 15])} | {contribution_day()}
    return sorted(days, key=lambda d: 0 if d is None else d)


def day_market(day: int | None):
    """The market with each month's step on `day` (built once per day from the month-end market)."""
    return market().for_day(day)


@st.cache_resource(show_spinner=False, max_entries=8)
def get_spliced(fund: str, letf: tuple, stamp: float):
    return build_fund(fund, letf_settings(*letf))


@st.cache_data(show_spinner=waiting("Checking the simulated funds against the real ones…"), max_entries=4)
@heavy
def get_tracking(letf: tuple, stamp: float) -> dict:
    """fund -> TrackingReport (simulated vs. real since launch) for every simulated fund."""
    s = letf_settings(*letf)
    return {f: validate_letf(f, s) for f in LETF_FUNDS}


@st.cache_data(show_spinner=waiting("Running every start date…"), max_entries=8)
@heavy
def get_rolling(letf: tuple, stamp: float, ports: tuple, specs: tuple, years: int, sched: tuple, real: bool,
                costs: tuple = (), day: int | None = None, tax: tuple = ()):
    mkt = get_market(letf, stamp).for_day(day)
    weights = {name: dict(w) for name, w in ports}
    res = run_rolling(mkt, weights, [build_rule(r) for r in specs], years, ContributionSchedule(*sched), real=real,
                      costs=dict(costs) or None, tax=build_tax(tax))
    overlap = crash_overlap(mkt, weights, years, SETTINGS["crashes"])
    return res, overlap


@st.cache_data(show_spinner="Simulating…", max_entries=64)
def get_single(letf: tuple, stamp: float, weights: tuple, spec: tuple, start: pd.Timestamp, years: int, sched: tuple,
               real: bool, costs: tuple = (), day: int | None = None, tax: tuple = ()):
    mkt = get_market(letf, stamp).for_day(day)
    plan = ContributionSchedule(*sched)

    def run(tax_plan):
        return run_single(mkt, dict(weights), start, years, plan, build_rule(spec), real=real,
                          costs=dict(costs) or None, tax=tax_plan)

    res = run(build_tax(tax))
    frame = res.frame()
    path = daily_path(mkt, res)
    summary = summarize(res, plan, run(None) if tax else None).iloc[0].to_dict()
    if res.withdraws:
        dep = int(res.depleted_step[0])
        summary["depleted_at"] = res.dates[dep] if dep >= 0 else pd.NaT
        summary["withdraw_start"] = res.dates[res.withdraw_start]
    summary["max_drawdown_monthly"] = summary["max_drawdown"]
    summary["head_start"] = float(head_start(res, plan)[0])
    nav = path["nav"]
    summary["max_drawdown"] = float(max_drawdown(nav.to_numpy()))
    summary["trough"] = (nav / nav.cummax() - 1).idxmin()
    return frame, path, summary


def rolling_results(ports: dict[str, dict[str, float]], specs: tuple, years: int, real: bool):
    funds = held_funds(ports)
    return get_rolling(letf_key(), data_stamp(), ports_key(ports), specs, int(years), schedule(), real,
                       cost_key(funds), contribution_day(), tax_key(funds))


@st.cache_data(show_spinner=waiting("Trying every withdrawal rate…"), max_entries=8)
@heavy
def get_success_by_rate(letf: tuple, stamp: float, ports: tuple, specs: tuple, years: int, sched: tuple, real: bool,
                        costs: tuple, rates: tuple, day: int | None = None, tax: tuple = ()) -> pd.DataFrame:
    mkt = get_market(letf, stamp).for_day(day)
    weights = {name: dict(w) for name, w in ports}
    return success_by_rate(mkt, weights, [build_rule(r) for r in specs], years, ContributionSchedule(*sched),
                           list(rates), real=real, costs=dict(costs) or None, tax=build_tax(tax))


@st.cache_data(show_spinner=waiting("Running every start date…"), max_entries=8)
@heavy
def get_value_paths(letf: tuple, stamp: float, weights: tuple, spec: tuple, years: int, sched: tuple, real: bool,
                    costs: tuple = (), day: int | None = None, tax: tuple = ()) -> tuple:
    """(value by month of every window, which ones ran out, first withdrawal step): what `value_paths_chart` draws.
    The rest of the result is about ten times as big, so it isn't kept."""
    _, res = value_paths(get_market(letf, stamp).for_day(day), dict(weights), build_rule(spec), years,
                         ContributionSchedule(*sched), real=real, costs=dict(costs) or None, tax=build_tax(tax))
    return res.value, res.depleted, res.withdraw_start


def sampling_key() -> tuple:
    """`Sampling` arguments from the What might happen? page; part of every Monte Carlo cache key."""
    s = st.session_state
    year = int(s["mc_from_year"])
    return (min(int(s["mc_paths"]), max_paths()), float(s["mc_block"]), int(s["mc_seed"]),
            year if year > FIRST_YEAR else None)


@st.cache_data(show_spinner=waiting("Resampling history…"), max_entries=8)
@heavy
def get_montecarlo(letf: tuple, stamp: float, ports: tuple, specs: tuple, years: int, sched: tuple, real: bool,
                   sample: tuple, costs: tuple = (), day: int | None = None, tax: tuple = (),
                   assume: tuple = ()) -> pd.DataFrame:
    return run_montecarlo(get_market(letf, stamp).for_day(day), {name: dict(w) for name, w in ports},
                          [build_rule(r) for r in specs], years, ContributionSchedule(*sched), Sampling(*sample),
                          real=real, costs=dict(costs) or None, tax=build_tax(tax), assume=build_assume(assume))


@st.cache_data(show_spinner=waiting("Resampling history…"), max_entries=16)
@heavy
def get_fan(letf: tuple, stamp: float, weights: tuple, spec: tuple, years: int, sched: tuple, real: bool,
            sample: tuple, costs: tuple = (), day: int | None = None, tax: tuple = (), assume: tuple = ()) -> tuple:
    """(value percentiles by month, first withdrawal step or None) of the paths `get_montecarlo` runs."""
    res = montecarlo_paths(get_market(letf, stamp).for_day(day), dict(weights), build_rule(spec), years,
                           ContributionSchedule(*sched), Sampling(*sample), real=real, costs=dict(costs) or None,
                           tax=build_tax(tax), assume=build_assume(assume))
    return fan_percentiles(res), res.withdraw_start


def montecarlo_results(ports: dict[str, dict[str, float]], specs: tuple, years: int, real: bool,
                       assume: tuple = ()) -> pd.DataFrame:
    funds = held_funds(ports)
    return get_montecarlo(letf_key(), data_stamp(), ports_key(ports), specs, int(years), schedule(), real,
                          sampling_key(), cost_key(funds), contribution_day(), tax_key(funds), assume)


def montecarlo_fan(weights: dict[str, float], spec: tuple, years: int, real: bool, assume: tuple = ()) -> tuple:
    return get_fan(letf_key(), data_stamp(), weights_key(weights), spec, int(years), schedule(), real,
                   sampling_key(), cost_key(weights), contribution_day(), tax_key(weights), assume)


def assume_key() -> tuple:
    """`Assumptions` arguments from the What might happen? page; () when returns are as in history.

    Part of every Monte Carlo cache key.
    """
    s = st.session_state
    if s["returns_mode"] == "history":
        return ()
    own = {f: s[f"fc_rate::{f}"] / 100 for f in s["fc_own"]}
    return _assume_args(assumptions(SETTINGS, {k: s[f"fc_{k}"] / 100 for k in NUMBERS}, own))


def _assume_args(a: Assumptions) -> tuple:
    return a.returns, a.tbills, a.inflation, a.underlying


def build_assume(key: tuple) -> Assumptions | None:
    return Assumptions(*key) if key else None


def move_stocks(key: tuple, points: float) -> tuple:
    """The same assumptions with every stock fund returning `points` percentage points more a year."""
    return _assume_args(move_group(build_assume(key), SETTINGS, "stocks", points / 100))


def holds_stocks(weights: dict[str, float]) -> bool:
    return any(group_of(SETTINGS, f) == "stocks" for f in weights)


def fill_assumptions(preset: str, funds: tuple = ()) -> None:
    """Fill in the assumption inputs: "start", "valuation" or "history" (averages over the months that every
    fund in `funds` has). Runs before the widgets are drawn (a button callback, or on first use)."""
    s = st.session_state
    if preset == "history":
        mkt = market()
        values = history_numbers(mkt, SETTINGS, history_pool(mkt, list(funds), sampling_key()[3]))
        source = ("history's averages over the months all the chosen portfolios share, with VOO for stocks, BND for "
                  "bonds and TLT for long Treasuries.")
    else:
        nums = starting_numbers(SETTINGS, valuation=preset == "valuation")
        values, v = nums.values, _FC["valuation"]
        source = (f"1 / CAPE ({v['cape']:g}, looked up {v['checked']:%b %Y}) plus inflation for stocks."
                  if preset == "valuation" else
                  f"the S&P 500's return after inflation since 1928 ({_FC['start']['stocks_real']:.1%} a year) plus "
                  "assumed inflation for stocks.")
        if nums.dates:
            source += f" Bond and T-bill yields and expected inflation are from FRED ({max(nums.dates.values()):%b %Y})."
        if nums.missing:
            source += (f" {', '.join(nums.missing)} couldn't be loaded, so those numbers are from "
                       f"{_FC['checked']:%b %Y}.")
    for k in NUMBERS:
        s[f"fc_{k}"] = round(values[k] * 100, 2)
    s["fc_own"] = []
    s["fc_source"] = source


def assumed_returns(weights: dict[str, float], assume: tuple) -> pd.DataFrame:
    """Each held fund's yearly return in its portfolio's pool of history, and what is assumed."""
    mkt, funds = day_market(contribution_day()), list(weights)
    return assumption_table(mkt, funds, history_pool(mkt, funds, sampling_key()[3]), build_assume(assume))


@st.cache_data(show_spinner=waiting("Making each forecast from what was known at the time…"), max_entries=2)
@heavy
def get_track_record(letf: tuple, stamp: float) -> dict[str, pd.DataFrame]:
    return track_record(get_market(letf, stamp), SETTINGS)


def montecarlo_pools(ports: dict[str, dict[str, float]]) -> pd.DataFrame:
    """Which months each portfolio's paths are drawn from (`bt.montecarlo.pool_table`)."""
    return pool_table(day_market(contribution_day()), ports, sampling_key()[3])


def success_sweep(ports: dict[str, dict[str, float]], specs: tuple, years: int, real: bool) -> pd.DataFrame:
    funds = held_funds(ports)
    rates = tuple(float(r) for r in sorted({*_WD["sweep_rates"], st.session_state["withdraw_rate"] / 100}))
    return get_success_by_rate(letf_key(), data_stamp(), ports_key(ports), specs, int(years), schedule(), real,
                               cost_key(funds), rates, contribution_day(), tax_key(funds))


def window_paths(weights: dict[str, float], spec: tuple, years: int, real: bool) -> tuple:
    return get_value_paths(letf_key(), data_stamp(), weights_key(weights), spec, int(years), schedule(), real,
                           cost_key(weights), contribution_day(), tax_key(weights))


def start_problem(weights: dict[str, float], month: pd.Timestamp, horizon: int, day: int | None) -> str | None:
    """Why a run of `horizon` years can't start in `month` on contribution day `day`, or None."""
    mkt = day_market(day)
    valid = mkt.valid_starts(list(weights), horizon * 12)
    if mkt.step_label([month])[0] in valid:
        return None
    if not len(valid):
        return f"there isn't enough history for a {horizon}-year run"
    first, last = (mkt.step_month[mkt.monthly.index.get_indexer(valid[[0, -1]])] if day is not None
                   else valid[[0, -1]])
    return (f"it can't start in {month:%b %Y} for {horizon} years: its funds' history (including proxies) allows "
            f"start months from {first:%b %Y} to {last:%b %Y}")


def single_runs(variant: str, weights: dict[str, float], start: pd.Timestamp, horizon: int, specs: tuple,
                real: bool, day="plan", warn: bool = True, frequency: str | None = None):
    """Run every selected rule for one portfolio, starting on the step of `start`'s month: (monthly frames, daily
    paths, summaries), each by rule name. A single fund gives the same result under every rule, so it runs once,
    as `charts.ANY_RULE`.

    day: "plan" (the plan's contribution day), or None / "month_end" / 1-28. frequency: None = the plan's.
    None (with a warning shown if `warn`) if the portfolio can't start then.
    """
    day = contribution_day() if day == "plan" else parse_step_day(day)
    problem = start_problem(weights, start, horizon, day)
    if problem:
        if warn:
            st.warning(f"**{variant}**: {problem}.", icon=":material/event_busy:")
        return None
    step = day_market(day).step_label([start])[0]
    frames, paths, sums = {}, {}, {}
    costs = cost_key(weights)
    for name, spec in rules_by_name(weights, specs).items():
        frames[name], paths[name], sums[name] = get_single(
            letf_key(), data_stamp(), weights_key(weights), spec, step, horizon, schedule(frequency), real, costs, day,
            tax_key(weights))
    return frames, paths, sums


def dedupe_single_fund(results: pd.DataFrame) -> pd.DataFrame:
    """Single-fund portfolios give identical results under every rule: keep one row, labeled 'any rule'."""
    ports = portfolios()
    single = [v for v in results["variant"].unique() if len(ports.get(v, {})) == 1]
    if not single:
        return results
    keep = ~results["variant"].isin(single) | (results["rule"] == results["rule"].iloc[0])
    out = results[keep].copy()
    out.loc[out["variant"].isin(single), "rule"] = charts.ANY_RULE
    return out


# ---------------------------------------------------------------------------
# Widgets shared by pages
# ---------------------------------------------------------------------------
def on_phone() -> bool:
    """Whether the visitor's browser says it's a phone (tablets and desktops get the normal layout)."""
    return "Mobi" in (st.context.headers.get("User-Agent") or "")


def plot(fig, **kw) -> None:
    """`st.plotly_chart`, rearranged on phones."""
    st.plotly_chart(charts.for_phone(fig) if on_phone() else fig, **kw)


def table(df: pd.DataFrame, header_rows: int = 1, **kw) -> None:
    """`st.dataframe`, tall enough to show every row."""
    st.dataframe(df, width="stretch", height=35 * (len(df) + header_rows) + 3, **kw)


def log_toggle(container, key: str) -> bool:
    return container.toggle("Log scale", key=remember(key, True), help=glossary.TERMS["log_scale"].help)


def download_results(what: str, results: pd.DataFrame, filename: str) -> None:
    """The raw rows behind a page as a CSV file, built only when the button is clicked."""
    with st.expander(f"Download all {what} results"):
        st.download_button("Download CSV", lambda: results.to_csv(index=False).encode(), filename, "text/csv",
                           icon=":material/download:")


def page_header(title: str, subtitle: str) -> None:
    st.title(title)
    st.markdown(f'<p class="ep-subtitle">{subtitle}</p>', unsafe_allow_html=True)


def plan_sidebar() -> None:
    sb = st.sidebar
    sb.subheader("Your plan")
    sb.number_input("Initial lump sum ($)", 0, 10_000_000, step=1000, key="plan_initial",
                    help="Invested on the start date, together with the first monthly contribution.")
    sb.number_input("Monthly contribution ($)", 0, 1_000_000, step=50, key="plan_monthly",
                    help="Added every month after the start, all at once or split up (How often, below); the run's "
                         "last day is valuation only.")
    t = glossary.TERMS
    s = st.session_state
    sb.selectbox(t["frequency"].label, list(FREQUENCIES), key="frequency",
                 format_func=glossary.FREQUENCY_LABELS.get, help=t["frequency"].help)
    often = s["frequency"] != "monthly"
    if often and s["plan_monthly"]:
        sb.caption(glossary.frequency_size(s["frequency"], float(s["plan_monthly"])) + ", leading up to each monthly check.")
    sb.number_input("Yearly raise to the monthly amount ($)", 0, 100_000, step=25, key="plan_step",
                    help="The monthly amount grows by this much on each anniversary of the start date.")
    day_term = t["check_day" if often else "contribution_day"]
    sb.selectbox(day_term.label, DAY_OPTIONS, key="contribution_day",
                 format_func=lambda d: glossary.contribution_day_label(parse_step_day(d)),
                 help=day_term.help)
    sb.segmented_control(
        "Dollars", ["nominal", "real"], key="dollars", required=True,
        format_func={"nominal": "Nominal", "real": "Real (start-date $)"}.get,
        help=f"**Nominal**: {t['nominal'].help}\n\n**Real**: {t['real'].help}",
    )
    sb.segmented_control("Account", list(glossary.ACCOUNT_LABELS), key="account", required=True,
                         format_func=glossary.ACCOUNT_LABELS.get,
                         help=f"{t['account'].help}\n\nTax rates are on the Data and assumptions page.")
    sb.toggle("Then withdraw", key="withdraw_on", help=t["withdrawals"].help)
    if withdrawing():
        c1, c2 = sb.columns(2)
        c1.number_input("Contribute for (years)", 0, 60, step=1, key="plan_accumulate",
                        help="Years of contributions before withdrawals begin. 0 = start withdrawing from the "
                             "initial lump sum straight away.")
        c2.number_input("Withdraw for (years)", 1, 60, step=1, key="plan_withdraw_years",
                        help="How long the withdrawals have to last.")
        sb.selectbox("Withdrawals", list(glossary.WITHDRAW_STRATEGY_LABELS), key="withdraw_strategy",
                     format_func=glossary.WITHDRAW_STRATEGY_LABELS.get,
                     help=f"**{t['fixed_rate'].label}**: {t['fixed_rate'].help}\n\n"
                          f"**{t['percent_of_value'].label}**: {t['percent_of_value'].help}")
        sb.number_input("Withdrawal rate (% a year)", 0.0, 30.0, step=0.25, format="%.2f", key="withdraw_rate",
                        help="A year's withdrawals as a share of the value they are based on, paid monthly.")
        sb.caption(f"Every page now runs {plan_years()} years: {s['plan_accumulate']} contributing, then "
                   f"{s['plan_withdraw_years']} withdrawing."
                   + (" The monthly contribution isn't used." if not s["plan_accumulate"] else ""))


def choose(label: str, options: list[str], key: str, default: str | None = None, **kw) -> str:
    """Selectbox whose choice is remembered, also when portfolios are renamed or deleted."""
    return st.selectbox(label, options, key=remember_choice(key, options, default), **kw)


def pick_portfolios(ports: dict[str, dict[str, float]], key: str) -> dict[str, dict[str, float]]:
    """Pills to pick which portfolios to compare. Everything starts picked, and so does a portfolio added later."""
    s = st.session_state
    picked, seen = s.get(key, ()), s.get(f"{key}_seen", ())
    s[key] = [v for v in ports if v in picked or v not in seen]
    s[f"{key}_seen"] = list(ports)
    st.pills("Portfolios", list(ports), selection_mode="multi", key=remember(key, []),
             help="Pick the portfolios to compare.")
    return {v: w for v, w in ports.items() if v in s[key]}


def pick_run(ports: dict[str, dict[str, float]], specs: tuple, key: str, c1, c2) -> tuple[str, str, tuple]:
    """Pickers for one portfolio and one rule, in two columns: (portfolio, rule name, rule spec)."""
    with c1:
        variant = choose("Portfolio", list(ports), key=f"{key}_variant")
    names = rules_by_name(ports[variant], specs)
    with c2:
        rule = choose("Rule", list(names), key=f"{key}_rule", format_func=charts.rule_label)
    return variant, rule, names[rule]


def _plan_length_note(container, label: str) -> None:
    s = st.session_state
    t = glossary.TERMS["withdrawals"]
    container.markdown(f"**{label}**  \n{plan_years()} years: {s['plan_accumulate']} contributing + "
                       f"{s['plan_withdraw_years']} withdrawing", help=f"Set by **Then withdraw** in Your plan. "
                       f"{t.help}")


def start_horizon(col_start, col_horizon) -> tuple[pd.Timestamp, int]:
    col_start.date_input("Start month", min_value=dt.date(1926, 8, 1), max_value=dt.date.today(), key="start",
                         format="YYYY/MM/DD",
                         help="Any day works: the run starts on that month's contribution day (month-end by default).")
    return month_end_label([st.session_state["start"]])[0], horizon_picker(col_horizon)


def horizon_picker(container=st) -> int:
    if withdrawing():
        _plan_length_note(container, "Horizon")
        return plan_years()
    container.slider("Horizon (years)", 1, 60, key="horizon", help="How long you keep contributing and holding.")
    return int(st.session_state["horizon"])


def window_picker(container=st) -> int:
    if withdrawing():
        _plan_length_note(container, "Window length")
        return plan_years()
    container.segmented_control(
        "Window length", DEFAULTS["window_choices"], key="window_years", required=True,
        format_func=lambda n: f"{n} years", help=glossary.TERMS["window"].help,
    )
    return int(st.session_state["window_years"])


def rule_picker() -> tuple:
    """Rule toggles, a popover with each rule's settings, and a one-line hint per selected rule."""
    c1, c2 = st.columns([5, 1], vertical_alignment="bottom")
    c1.pills("Rebalancing rules", charts.RULE_KINDS, selection_mode="multi", key="rules",
             format_func=glossary.RULE_NAMES.get,
             help="How the portfolio steers back toward its target mix. Each rule is run side by side.")
    with c2.popover("Rule settings", icon=":material/tune:", width="stretch"):
        st.selectbox("Calendar: how often", FREQS, key="cal_freq",
                     help="Counted from the start date, so every start is treated the same.")
        st.number_input("Band: drift in points (±pp)", 0.0, 50.0, step=1.0, key="band_abs",
                        help="Rebalance when a fund's weight is this many percentage points off target. 0 = off.")
        st.number_input("Band: drift relative to target (±%)", 0.0, 500.0, step=5.0, key="band_rel",
                        help="Rebalance when a fund is this far off target in relative terms "
                             "(25 means a 20% target can drift to 15–25%). 0 = off.")
        st.slider("Hybrid: sell above k × target", 1.0, 3.0, step=0.05, key="hybrid_k",
                  help="Buy-only, except a fund is sold back to target once its weight passes k times its target.")
        if not st.session_state["band_abs"] and not st.session_state["band_rel"]:
            st.caption("Both band limits are off, so the band rule uses ±5 points.")
    specs = rule_specs()
    if specs:
        lines = [f"**{charts.rule_label(rule_name(s))}**: {glossary.rule_hint_from_name(rule_name(s))}" for s in specs]
        st.caption("  \n".join(lines))
    return specs


def percentile_section(shown: pd.DataFrame, real: bool, funds, *, key: str, unit: str = "window",
                       dollars_note: str = "") -> None:
    """Metric picker, percentile table (a row per portfolio and rule) and explanations, for rolling
    windows or resampled paths (`unit`). `funds`: every fund held, for the trading-cost note."""
    metric_choices = ["multiple", "final_value", "irr", "max_drawdown", "peak_leverage", "peak_gross_leverage",
                      "twr_cagr", "costs_paid", "cost_share", "turnover"]
    default_metrics = ["multiple", "irr", "max_drawdown", "peak_leverage", "costs_paid"]
    if withdrawing():
        metric_choices = ["success", "years_lasted", "total_withdrawn", "lowest_value", "retire_value"] + metric_choices
        default_metrics = ["success", "years_lasted", "final_value", "total_withdrawn", "max_drawdown"]
    if taxable():  # after-tax outcomes first
        metric_choices = TAX_METRICS + metric_choices
        default_metrics = [{"multiple": "multiple_after_tax", "irr": "irr_after_tax",
                            "final_value": "final_after_tax", "peak_leverage": "tax_drag",
                            "costs_paid": "taxes_paid"}.get(m, m) for m in default_metrics]
    key += ("_wd" if withdrawing() else "") + ("_tax" if taxable() else "")
    metrics = st.multiselect("Metrics", metric_choices, key=remember(key, default_metrics),
                             format_func=lambda m: glossary.metric(m, real).label)
    if not metrics:
        return
    tab = percentile_table(shown, metrics)
    tab.index = charts.rule_index(tab.index)
    for col in tab.columns:
        if col[0] in charts.FORMATTERS:
            tab[col] = tab[col].map(charts.FORMATTERS[col[0]])
    tab.columns = pd.MultiIndex.from_tuples(
        [(f"{unit.capitalize()}s" if m == "windows" else glossary.metric(m, real).label, p) for m, p in tab.columns]
    )
    table(tab, header_rows=2)
    st.caption(f"Amounts are in {glossary.dollars_phrase(real)}{dollars_note}, {costs_phrase(bool(cost_key(funds)))}.")
    with st.expander("What these columns mean"):
        lines = [f"**{glossary.TERMS['percentiles'].label}**: {glossary.TERMS['percentiles'].help} "
                 f"For max drawdown, p5 is the worst 5% of {unit}s (the deepest losses)."
                 + (f" Success rate is one number: the share of {unit}s where the money lasted."
                    if "success" in metrics else "")]
        lines += [f"**{glossary.metric(m, real).label}**: {glossary.metric(m, real).help}" for m in metrics]
        st.markdown("\n\n".join(lines))


def takeaway(text: str) -> None:
    st.html(charts.takeaway_html(text))


def mix_summary(weights: dict[str, float]) -> None:
    st.html(charts.mix_bar_html(weights, FUND_ORDER, FUND_LABELS))
    lev = pf.effective_leverage(weights, LEVERAGE)
    t = glossary.TERMS["effective_leverage"]
    html = f'{charts.term_html(t.label, t.help)} <span class="ep-num ep-big">{lev:.2f}×</span>'
    if has_inverse(weights):
        g = glossary.TERMS["gross_exposure"]
        html += (f' &nbsp;&nbsp; {charts.term_html(g.label, g.help)} '
                 f'<span class="ep-num ep-big">{gross_exposure(weights):.2f}×</span>')
    st.html(f'<p class="ep-meta">{html}</p>')
