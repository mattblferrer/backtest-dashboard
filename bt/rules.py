"""Rebalancing rules.

Every rule implements `apply(holdings, targets, cash, ctx) -> trades`, batched:
    holdings: (n_runs, n_assets) dollar holdings after this month's market move
    targets:  (n_assets,) target weights summing to 1
    cash:     (n_runs,) new money to invest this step (may be 0), or a withdrawal to raise (negative)
    ctx:      StepContext (step number etc.)
    returns trades (n_runs, n_assets): dollars bought (+) / sold (-) per fund.
Trades always sum to `cash` per run: a contribution is fully invested, and a withdrawal
(cash < 0, never more than the holdings) is raised exactly.

Withdrawals (decision D23): `none` sells pro rata to current holdings; `calendar` and `band`
rebalance to target on the reduced total when due or breached, and otherwise sell pro rata;
`buy_only` becomes sell-only (`reverse_water_fill`: trim the most overweight fund first, never
buy); `hybrid` makes its k x target sales first, then reverse water-fills the rest.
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

    def place(self, holdings: np.ndarray, targets: np.ndarray, cash: np.ndarray) -> np.ndarray:
        """Buys that invest a contribution arriving between monthly steps (decision D35): never sells.

        No rebalancing check happens here. By default the money is split by target weight. For speed
        the runs are the *last* axis, unlike `apply`: holdings (k, n_runs), cash (n_runs,) >= 0,
        returns buys (k, n_runs) that sum to `cash`.
        """
        return targets[:, None] * cash

    def __repr__(self) -> str:
        return self.name


def _rebalance_to_target(holdings: np.ndarray, targets: np.ndarray, cash: np.ndarray) -> np.ndarray:
    total = holdings.sum(axis=1) + cash
    return total[:, None] * targets[None, :] - holdings


def _split_by_target(holdings: np.ndarray, targets: np.ndarray, cash: np.ndarray) -> np.ndarray:
    """A contribution split by target weight; a withdrawal (cash < 0) taken pro rata to current holdings."""
    out = cash[:, None] * targets[None, :] + np.zeros_like(holdings)
    neg = cash < 0
    if neg.any():
        out = np.where(neg[:, None], cash[:, None] * _weights(holdings), out)
    return out


class NoRebalance(Rule):
    """Contributions split by target weight and withdrawals taken pro rata; never rebalances."""

    name = "none"

    def apply(self, holdings, targets, cash, ctx):
        return _split_by_target(holdings, targets, cash)


class Calendar(Rule):
    """Full rebalance to target every `freq` months, counted from the start date.

    Between rebalances, contributions are split by target and withdrawals taken pro rata.
    """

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
    """Full rebalance to target when any fund drifts outside its band; otherwise split a contribution
    by target (or take a withdrawal pro rata).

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


def water_fill_columns(holdings: np.ndarray, targets: np.ndarray, cash: np.ndarray) -> np.ndarray:
    """`water_fill` for (k, n_runs) holdings, without sorting: the same buys to rounding, several times faster.

    The level reached is the lowest of (cash + holdings of S) / (targets of S) over sets S of funds. Start
    with every fund and drop those above the level until none is.
    """
    t = targets[:, None]
    held = targets > 0
    level = (cash + holdings[held].sum(axis=0)) / targets.sum()
    for _ in range(int(held.sum()) - 1):
        below = (holdings < level * t) & held[:, None]
        share = targets @ below
        lower = np.divide(cash + (holdings * below).sum(axis=0), share, out=level.copy(), where=share > 0)
        if not (lower < level * (1.0 - 1e-15)).any():
            break
        level = np.minimum(level, lower)
    buys = np.maximum(level * t - holdings, 0.0)
    total = buys.sum(axis=0)
    return buys * np.divide(cash, total, out=np.zeros_like(total), where=total > 0)


def reverse_water_fill(holdings: np.ndarray, targets: np.ndarray, amount: np.ndarray) -> np.ndarray:
    """Sell-only allocation of a withdrawal `amount` (>= 0) that trims the most overweight funds first.

    The mirror of `water_fill`. Funds are ranked by holdings / target; the highest is lowered to
    the next-highest, then both together, and so on, until the amount is raised. A fund with a
    zero target counts as the most overweight, so those are sold first (pro rata among them).
    Never returns a positive trade; the trades sum to -amount. `amount` must not exceed the
    holdings. Vectorized over runs: (n_runs, k) holdings, (k,) targets, (n_runs,) amount.
    """
    n, k = holdings.shape
    t = np.broadcast_to(targets, (n, k))
    pos = t > 0
    # Zero-target funds first, pro rata among them.
    loose = np.where(pos, 0.0, holdings)
    loose_sum = loose.sum(axis=1)
    from_loose = np.minimum(amount, loose_sum)
    share = np.divide(from_loose, loose_sum, out=np.zeros_like(loose_sum), where=loose_sum > 0)
    sells = loose * share[:, None]
    rest = amount - from_loose

    # Then lower the highest holdings / target levels together.
    h = np.where(pos, holdings, 0.0)
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = np.where(pos, h / np.where(pos, t, 1.0), -np.inf)
    order = np.argsort(-ratio, axis=1, kind="stable")  # most overweight first
    q = np.take_along_axis(ratio, order, axis=1)
    tc = np.cumsum(np.take_along_axis(np.where(pos, t, 0.0), order, axis=1), axis=1)
    hc = np.cumsum(np.take_along_axis(h, order, axis=1), axis=1)
    # Amount raised by lowering the first m funds to level q[m] (m = 0..k-1, 0-based).
    need = np.zeros((n, k))
    with np.errstate(invalid="ignore"):
        need[:, 1:] = hc[:, :-1] - q[:, 1:] * tc[:, :-1]
    need = np.where(np.isfinite(need), need, np.inf)
    active = (need <= rest[:, None] + 1e-12).sum(axis=1)  # funds sharing the final level (>= 1)
    j = active - 1
    tc_j = np.take_along_axis(tc, j[:, None], axis=1)[:, 0]
    hc_j = np.take_along_axis(hc, j[:, None], axis=1)[:, 0]
    level = np.maximum(np.divide(hc_j - rest, tc_j, out=np.zeros_like(rest), where=tc_j > 0), 0.0)
    cut = np.where(pos, np.maximum(h - level[:, None] * t, 0.0), 0.0)
    # Remove float drift so the sales raise exactly `rest`, without selling more than is held.
    c = cut.sum(axis=1)
    scale = np.divide(rest, c, out=np.zeros_like(rest), where=c > 0)
    sells = sells + np.minimum(cut * scale[:, None], h)
    return -sells


class BuyOnly(Rule):
    """Route each contribution to the most underweight funds (water-filling); never sell.

    While withdrawing it becomes sell-only: trim the most overweight funds first; never buy.
    """

    name = "buy_only"

    def apply(self, holdings, targets, cash, ctx):
        neg = cash < 0
        if not neg.any():
            return water_fill(holdings, targets, cash)
        return (water_fill(holdings, targets, np.maximum(cash, 0.0))
                + reverse_water_fill(holdings, targets, np.maximum(-cash, 0.0)))

    def place(self, holdings, targets, cash):
        return water_fill_columns(holdings, targets, cash)


class Hybrid(Rule):
    """Buy-only, plus a sell-down to target for any fund whose weight exceeds k x target.

    The check uses weights after the month's market move and before the contribution.
    Sale proceeds join the contribution in the buy-only water-fill. While withdrawing, the sales
    go toward the withdrawal first; any surplus is water-filled, and any shortfall is raised
    sell-only (reverse water-fill).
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
        rest = cash + sells.sum(axis=1)  # money to place (>= 0) or still to raise (< 0)
        short = rest < 0
        if not short.any():
            return water_fill(holdings - sells, targets, rest) - sells
        left = holdings - sells
        return (water_fill(left, targets, np.maximum(rest, 0.0))
                + reverse_water_fill(left, targets, np.maximum(-rest, 0.0)) - sells)

    def place(self, holdings, targets, cash):
        return water_fill_columns(holdings, targets, cash)


RULES = {"none": NoRebalance, "calendar": Calendar, "band": Band, "buy_only": BuyOnly, "hybrid": Hybrid}


def make_rule(name: str, **params) -> Rule:
    """Build a rule by name, e.g. make_rule("calendar", freq="quarterly")."""
    try:
        cls = RULES[name]
    except KeyError:
        raise ValueError(f"unknown rule {name!r}; available: {sorted(RULES)}") from None
    return cls(**params)


def parse_rule_name(name: str) -> tuple[str, dict]:
    """The kind and settings behind a rule's name (its repr), as `make_rule` takes them:
    'band_abs0.05_rel0.25' -> ('band', {'abs_band': 0.05, 'rel_band': 0.25})."""
    kind = next((k for k in RULES if name.startswith(k)), None)
    if kind is None:
        raise ValueError(f"unknown rule name {name!r}")
    rest = name[len(kind):].lstrip("_")
    if kind == "calendar":
        return kind, {"freq": rest}
    if kind == "hybrid":
        return kind, {"k": float(rest.removeprefix("k"))}
    if kind == "band":
        bands = {part[:3]: float(part[3:]) for part in rest.split("_")}
        return kind, {"abs_band": bands.get("abs"), "rel_band": bands.get("rel")}
    return kind, {}
