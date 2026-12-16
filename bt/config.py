"""Load YAML config. All modelling assumptions live in config/, not in code."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "config"

# Where cached data is read from when it isn't settings.yaml's folder, and whether missing or old series may
# be downloaded (see `use_cache_dir`).
_cache_dir: Path | None = None
_downloads = True


def public_mode() -> bool:
    """True on the public site (environment variable BT_PUBLIC=1): nothing is saved to config/ and data
    only comes from a published snapshot (bt/snapshot.py)."""
    return os.environ.get("BT_PUBLIC", "").strip().lower() in ("1", "true", "yes", "on")


def use_cache_dir(path: Path | None, downloads: bool = True) -> None:
    """Read cached data from `path` (None = settings.yaml's folder); downloads=False never fetches anything."""
    global _cache_dir, _downloads
    _cache_dir, _downloads = (None if path is None else Path(path)), downloads


def downloads_allowed() -> bool:
    return _downloads and not public_mode()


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
    if _cache_dir is not None:
        return _cache_dir
    settings = settings or load_settings()
    path = ROOT / settings["cache"]["dir"]
    path.mkdir(parents=True, exist_ok=True)
    return path
