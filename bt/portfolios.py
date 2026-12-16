"""Portfolio editing helpers: validation, effective leverage, YAML save and upload (no Streamlit imports)."""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
from pathlib import Path

import yaml

from bt.config import CONFIG_DIR, public_mode, reload_config

PORTFOLIOS_FILE = CONFIG_DIR / "portfolios.yaml"
TOLERANCE = 1e-6  # percent
NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.+-]{0,39}$")
MAX_UPLOAD_BYTES = 50_000  # far more than any real file of portfolios

HEADER = """\
# Named allocations. Weights are in percent and must sum to 100.
# Fund keys must exist under `funds` in config/settings.yaml.
# Quote portfolio names: YAML reads 60_40 as the integer 6040.
# The dashboard's Portfolios page can edit and save this file.
"""

DOWNLOAD_HEADER = """\
# Portfolios from the backtest dashboard. Upload this file on its Portfolios page to load them again.
# Weights are in percent and must sum to 100.
"""


def total(weights: dict[str, float]) -> float:
    return float(sum(weights.values()))


def problems(weights: dict[str, float], known_funds) -> list[str]:
    """Reasons a portfolio can't be run, in plain words. Empty list = valid."""
    out = []
    if not weights:
        return ["Add at least one fund."]
    unknown = [f for f in weights if f not in known_funds]
    if unknown:
        out.append(f"Unknown fund{'s' if len(unknown) > 1 else ''}: {', '.join(unknown)}.")
    bad = [f for f, w in weights.items() if not (isinstance(w, (int, float)) and math.isfinite(w) and w > 0)]
    if bad:
        out.append(f"Weights must be above 0% ({', '.join(bad)}).")
    t = total(weights) if not bad else float("nan")
    if not bad and abs(t - 100.0) > TOLERANCE:
        out.append(f"Weights add up to {t:g}%, not 100%.")
    return out


def name_problem(name: str, existing, current: str | None = None) -> str | None:
    """Why `name` can't be used as a portfolio name, or None if it's fine."""
    name = name.strip()
    if not name:
        return "Give the portfolio a name."
    if not NAME_PATTERN.match(name):
        return "Use up to 40 letters, digits, spaces or _ . + - characters, starting with a letter or digit."
    if name != current and name in existing:
        return f"A portfolio called “{name}” already exists."
    return None


def effective_leverage(weights: dict[str, float], leverage: dict[str, float]) -> float:
    """Σ weight × leverage, with weights normalized to sum to 1."""
    t = total(weights)
    if t <= 0:
        return float("nan")
    return sum(w * float(leverage.get(f, 1.0)) for f, w in weights.items()) / t


def scale_to_100(weights: dict[str, float], decimals: int = 2) -> dict[str, float]:
    """Scale weights proportionally so they sum to exactly 100 (rounding fixed on the largest)."""
    t = total(weights)
    if t <= 0:
        return dict(weights)
    out = {f: round(w * 100.0 / t, decimals) for f, w in weights.items()}
    biggest = max(out, key=out.get)
    out[biggest] = round(out[biggest] + 100.0 - sum(out.values()), decimals)
    return out


def unique_name(base: str, existing) -> str:
    if base not in existing:
        return base
    i = 2
    while f"{base} {i}" in existing:
        i += 1
    return f"{base} {i}"


def _num(w: float):
    w = float(w)
    return int(w) if w.is_integer() else round(w, 6)


def dump_yaml(portfolios: dict[str, dict[str, float]], header: str = HEADER) -> str:
    """portfolios.yaml text: header comment, quoted names, weights in percent."""
    lines = [header]
    for name, weights in portfolios.items():
        lines.append(f"{json.dumps(str(name))}:")  # double-quoted YAML scalar (names are ASCII)
        for fund, w in weights.items():
            lines.append(f"  {fund}: {_num(w)}")
        lines.append("")
    return "\n".join(lines)


def _entries(node) -> list[tuple[str, yaml.Node]]:
    """A YAML mapping's (key text, value node) pairs."""
    if not isinstance(node, yaml.MappingNode) or any(not isinstance(k, yaml.ScalarNode) for k, _ in node.value):
        raise ValueError("This doesn't look like a portfolios file. Each portfolio needs a name, with its funds and "
                         "weights listed under it.")
    return [(k.value.strip(), v) for k, v in node.value]


def parse_yaml(data: bytes, known_funds, max_portfolios: int) -> dict[str, dict[str, float]]:
    """Portfolios from an uploaded file. Raises ValueError with a plain-language reason if it can't be used.

    The file comes from a stranger, so nothing in it is turned into Python objects: names and weights are
    read as text (which also keeps an unquoted 60_40 from becoming 6040), and aliases and deep nesting,
    which can make a tiny file expand into a huge one, are refused before the tree is built.
    """
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError(f"The file is too big (the limit is {MAX_UPLOAD_BYTES // 1000} KB).")
    try:
        text = data.decode("utf-8-sig")
        depth = 0
        for event in yaml.parse(text, Loader=yaml.SafeLoader):
            if isinstance(event, yaml.AliasEvent):
                raise ValueError("The file uses YAML aliases (*name), which aren't supported.")
            depth += isinstance(event, yaml.CollectionStartEvent) - isinstance(event, yaml.CollectionEndEvent)
            if depth > 2:
                raise ValueError("The file has lists inside lists. Put each fund and its weight on a line of its own.")
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except UnicodeDecodeError:
        raise ValueError("The file isn't plain text.") from None
    except yaml.MarkedYAMLError as e:
        where = f" (near line {e.problem_mark.line + 1})" if e.problem_mark else ""
        raise ValueError(f"The file isn't valid YAML{where}.") from None
    except yaml.YAMLError:
        raise ValueError("The file isn't valid YAML.") from None
    if root is None:
        raise ValueError("The file is empty.")
    entries = _entries(root)
    if not entries:
        raise ValueError("The file has no portfolios in it.")
    if len(entries) > max_portfolios:
        raise ValueError(f"The file has {len(entries)} portfolios, and the limit here is {max_portfolios}.")
    out: dict[str, dict[str, float]] = {}
    for name, node in entries:
        if err := name_problem(name, out):
            raise ValueError(f"“{name[:40]}”: {err}")
        weights: dict[str, float] = {}
        for fund, value in _entries(node):
            if fund in weights:
                raise ValueError(f"“{name}” lists {fund[:40]} twice.")
            try:
                weights[fund] = float(value.value)
            except (TypeError, ValueError):
                raise ValueError(f"“{name}”: the weight of {fund[:40]} isn't a number.") from None
        if errs := problems(weights, known_funds):
            raise ValueError(f"“{name}”: {' '.join(errs)[:300]}")
        out[name] = weights
    return out


def save(portfolios: dict[str, dict[str, float]], known_funds, path: Path | None = None) -> Path:
    """Validate every portfolio, then write the YAML atomically (temp file + rename).

    Never on the public site: every visitor shares that file.
    """
    if public_mode():
        raise RuntimeError("portfolios can't be saved to the server in public mode")
    if not portfolios:
        raise ValueError("Keep at least one portfolio.")
    for name, weights in portfolios.items():
        if err := name_problem(name, {}):
            raise ValueError(f"{name}: {err}")
        if errs := problems(weights, known_funds):
            raise ValueError(f"{name}: {' '.join(errs)}")
    path = Path(path or PORTFOLIOS_FILE)
    text = dump_yaml(portfolios)
    assert yaml.safe_load(text) == {n: {f: _num(w) for f, w in ws.items()} for n, ws in portfolios.items()}
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    reload_config()
    return path
