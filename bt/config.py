"""Load YAML config. All modelling assumptions live in config/, not in code."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "config"


@lru_cache(maxsize=4)
def _load(name: str) -> dict:
    return yaml.safe_load((CONFIG_DIR / name).read_text(encoding="utf-8"))


def reload_config() -> None:
    """Forget cached YAML, e.g. after the UI saves portfolios.yaml."""
    _load.cache_clear()


def load_settings() -> dict:
    """Return settings.yaml. Treat the result as read-only (it is cached)."""
    return _load("settings.yaml")


def load_portfolios() -> dict[str, dict[str, float]]:
    """Return portfolios.yaml as {name: {fund: weight_percent}}."""
    return _load("portfolios.yaml")


def cache_dir(settings: dict | None = None) -> Path:
    settings = settings or load_settings()
    path = ROOT / settings["cache"]["dir"]
    path.mkdir(parents=True, exist_ok=True)
    return path
