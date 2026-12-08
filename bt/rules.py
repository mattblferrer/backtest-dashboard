"""Rebalancing rules.

Every rule implements `apply(holdings, targets, cash, ctx) -> trades`, batched:
    holdings: (n_runs, n_assets) dollar holdings after this month's market move
    targets:  (n_assets,) target weights summing to 1
    cash:     (n_runs,) new money to invest this step (may be 0)
    ctx:      StepContext (step number etc.)
    returns trades (n_runs, n_assets): dollars bought (+) / sold (-) per fund.
Trades always sum to `cash` per run, so all cash is invested and nothing is withdrawn.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class StepContext:
    step: int  # month index since the start date (0 = start date)


class Rule:
    name: str = "rule"

    def apply(self, holdings: np.ndarray, targets: np.ndarray, cash: np.ndarray, ctx: StepContext) -> np.ndarray:
        raise NotImplementedError

    def __repr__(self) -> str:
        return self.name


def _rebalance_to_target(holdings: np.ndarray, targets: np.ndarray, cash: np.ndarray) -> np.ndarray:
    total = holdings.sum(axis=1) + cash
    return total[:, None] * targets[None, :] - holdings


def _split_by_target(holdings: np.ndarray, targets: np.ndarray, cash: np.ndarray) -> np.ndarray:
    return cash[:, None] * targets[None, :] + np.zeros_like(holdings)


class NoRebalance(Rule):
    """Contributions split by target weight; never sells."""

    name = "none"

    def apply(self, holdings, targets, cash, ctx):
        return _split_by_target(holdings, targets, cash)


class Calendar(Rule):
    """Full rebalance to target every `freq` months, counted from the start date."""

    PERIODS = {"monthly": 1, "quarterly": 3, "yearly": 12}

    def __init__(self, freq: str = "yearly"):
        if freq not in self.PERIODS:
            raise ValueError(f"freq must be one of {list(self.PERIODS)}")
        self.freq = freq
        self.every = self.PERIODS[freq]
        self.name = f"calendar_{freq}"

    def apply(self, holdings, targets, cash, ctx):
        if ctx.step > 0 and ctx.step % self.every == 0:
            return _rebalance_to_target(holdings, targets, cash)
        return _split_by_target(holdings, targets, cash)


def _weights(holdings: np.ndarray) -> np.ndarray:
    total = holdings.sum(axis=1, keepdims=True)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(total > 0, holdings / total, 0.0)


class Band(Rule):
    """Full rebalance to target when any fund drifts outside its band; otherwise split cash by target.

    abs_band: absolute drift in weight (0.05 = 5 percentage points)
    rel_band: drift relative to the fund's target (0.25 = 25% of target)
    Drift is measured after the month's market move, before the contribution.
    """

    def __init__(self, abs_band: float | None = 0.05, rel_band: float | None = None):
        if abs_band is None and rel_band is None:
            raise ValueError("band needs abs_band and/or rel_band")
        self.abs_band, self.rel_band = abs_band, rel_band
        parts = ([f"abs{abs_band:g}"] if abs_band is not None else []) + (
            [f"rel{rel_band:g}"] if rel_band is not None else []
        )
        self.name = "band_" + "_".join(parts)

    def breached(self, holdings: np.ndarray, targets: np.ndarray) -> np.ndarray:
        drift = np.abs(_weights(holdings) - targets[None, :])
        hit = np.zeros(len(holdings), dtype=bool)
        if self.abs_band is not None:
            hit |= (drift > self.abs_band).any(axis=1)
        if self.rel_band is not None:
            pos = targets > 0
            hit |= (drift[:, pos] > self.rel_band * targets[pos]).any(axis=1)
        return hit

    def apply(self, holdings, targets, cash, ctx):
        hit = self.breached(holdings, targets)
        return np.where(
            hit[:, None],
            _rebalance_to_target(holdings, targets, cash),
            _split_by_target(holdings, targets, cash),
        )


def water_fill(holdings: np.ndarray, targets: np.ndarray, cash: np.ndarray) -> np.ndarray:
    """Buy-only allocation of `cash` that lifts the most underweight funds first.

    Funds are ranked by holdings / target. The lowest is raised to the next-lowest, then
    both together, and so on, until the cash runs out. Once every fund reaches its target
    weight, the remainder is split by target weight. Never returns a negative trade.
    Vectorized over runs: (n_runs, k) holdings, (k,) targets, (n_runs,) cash.
    """
    n, k = holdings.shape
    t = np.broadcast_to(targets, (n, k))
    pos = t > 0
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = np.where(pos, holdings / np.where(pos, t, 1.0), np.inf)
    order = np.argsort(ratio, axis=1, kind="stable")
    q = np.take_along_axis(ratio, order, axis=1)  # sorted levels
    ts = np.take_along_axis(t, order, axis=1)
    hs = np.take_along_axis(holdings, order, axis=1)
    tc = np.cumsum(ts, axis=1)
    hc = np.cumsum(hs, axis=1)
    # Cash needed to lift the first m funds up to level q[m] (m = 0..k-1, 0-based).
    need = np.zeros((n, k))
    with np.errstate(invalid="ignore"):
        need[:, 1:] = q[:, 1:] * tc[:, :-1] - hc[:, :-1]
    need = np.where(np.isfinite(need), need, np.inf)
    active = (need <= cash[:, None] + 1e-12).sum(axis=1)  # funds sharing the final level (>= 1)
    j = active - 1
    tc_j = np.take_along_axis(tc, j[:, None], axis=1)[:, 0]
    hc_j = np.take_along_axis(hc, j[:, None], axis=1)[:, 0]
    level = (cash + hc_j) / tc_j
    buys = np.where(pos, np.maximum(level[:, None] * t - holdings, 0.0), 0.0)
    # Remove float drift so buys sum to cash exactly.
    s = buys.sum(axis=1)
    scale = np.divide(cash, s, out=np.zeros_like(cash, dtype=float), where=s > 0)
    return buys * scale[:, None]


class BuyOnly(Rule):
    """Route each contribution to the most underweight funds (water-filling); never sell."""

    name = "buy_only"

    def apply(self, holdings, targets, cash, ctx):
        return water_fill(holdings, targets, cash)


class Hybrid(Rule):
    """Buy-only, plus a sell-down to target for any fund whose weight exceeds k x target.

    The check uses weights after the month's market move and before the contribution.
    Sale proceeds join the contribution in the buy-only water-fill.
    """

    def __init__(self, k: float = 1.5):
        if k < 1:
            raise ValueError("k must be >= 1")
        self.k = k
        self.name = f"hybrid_k{k:g}"

    def apply(self, holdings, targets, cash, ctx):
        total = holdings.sum(axis=1, keepdims=True)
        over = (_weights(holdings) > self.k * targets[None, :]) & (targets[None, :] > 0)
        sells = np.where(over, np.maximum(holdings - total * targets[None, :], 0.0), 0.0)
        buys = water_fill(holdings - sells, targets, cash + sells.sum(axis=1))
        return buys - sells


RULES = {"none": NoRebalance, "calendar": Calendar, "band": Band, "buy_only": BuyOnly, "hybrid": Hybrid}


def make_rule(name: str, **params) -> Rule:
    """Build a rule by name, e.g. make_rule("calendar", freq="quarterly")."""
    try:
        cls = RULES[name]
    except KeyError:
        raise ValueError(f"unknown rule {name!r}; available: {sorted(RULES)}") from None
    return cls(**params)
