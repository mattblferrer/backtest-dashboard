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


RULES = {"none": NoRebalance, "calendar": Calendar}


def make_rule(name: str, **params) -> Rule:
    """Build a rule by name, e.g. make_rule("calendar", freq="quarterly")."""
    try:
        cls = RULES[name]
    except KeyError:
        raise ValueError(f"unknown rule {name!r}; available: {sorted(RULES)}") from None
    return cls(**params)
