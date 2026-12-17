"""Published data snapshots for the public site (decision D44).

The public site never downloads prices itself: Yahoo often blocks shared cloud servers. Instead a
scheduled job in a private GitHub repo (deploy/refresh-data.yml) runs `--build`, which refreshes every
raw series once and packs the cache into one snapshot.zip, and publishes that file as a release asset.
The site installs the newest one with `ensure_snapshot`.

    python -m bt.snapshot --build OUT [--previous ZIP]   refresh every series and pack them
    python -m bt.snapshot --pack OUT                     pack the local cache as it is (the first snapshot)
    python -m bt.snapshot --check ZIP                    print what's in it; exit code 1 if prices are old

A series that can't be downloaded, or that comes back shorter than before, keeps its previous copy.
"""
from __future__ import annotations

import argparse
import atexit
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from bt.config import cache_dir, load_settings, use_cache_dir
from bt.data import (_read_series, build_universe, interest_tickers, load_borrow_rate, load_cpi, load_fama_french,
                     load_fred, load_payouts, load_yahoo)

log = logging.getLogger(__name__)

ASSET = "snapshot.zip"
MANIFEST = "manifest.json"
TAG = "data"
MAX_BYTES = 200_000_000  # unpacked size no real snapshot comes near
_MEMBER = re.compile(r"^[A-Za-z0-9_.-]+\.parquet$")


# ---------------------------------------------------------------------------
# Building (the scheduled job)
# ---------------------------------------------------------------------------
def raw_loaders(settings: dict) -> dict[str, Callable[[], object]]:
    """One forced download per raw series (or group stored together), by a readable name."""
    from bt.forecast import load_shiller

    out: dict[str, Callable[[], object]] = {}
    for src in settings["sources"].values():
        if src["type"] in ("yahoo", "yahoo_index"):
            out[f"yahoo {src['ticker']}"] = lambda t=src["ticker"]: load_yahoo(t, refresh=True)
        elif src["type"] == "fama_french":
            for col in src.get("columns") or [src["column"]]:
                out[f"french {src['dataset']} {col}"] = (
                    lambda d=src["dataset"], c=col: load_fama_french(d, c, refresh=True))
    for fund in settings["tax"].get("interest_history", []):
        for ticker in interest_tickers(fund, settings):
            out[f"payouts {ticker}"] = lambda t=ticker: load_payouts(t, refresh=True)
    rate = settings["letf"]["borrow_rate"]
    fred = [rate["fred_series"], rate.get("monthly_series"), *settings["forecast"]["fred"].values()]
    for series_id in filter(None, fred):
        out[f"fred {series_id}"] = lambda s=series_id: load_fred(s, refresh=True)
    out["cpi"] = lambda: load_cpi(settings, refresh=True)
    out["shiller"] = lambda: load_shiller(settings, refresh=True)
    return out


def _stamps(directory: Path) -> dict[str, int]:
    return {p.name: p.stat().st_mtime_ns for p in directory.glob("*.parquet")}


def refresh_all(directory: Path, settings: dict, *, attempts: int = 3, pause: float = 60.0,
                gap: float = 1.0) -> list[str]:
    """Download every raw series into `directory`, which may hold older copies. Returns what failed every time.

    Tries the failures again, up to `attempts` rounds `pause` seconds apart, and leaves `gap` seconds
    between downloads. `bt.data.cached` hides a failure when there is an older copy, so a series counts
    as refreshed only if one of its files was written.
    """
    left = raw_loaders(settings)
    for attempt in range(attempts):
        if attempt:
            log.warning("%d series failed; trying again in %g s", len(left), pause)
            time.sleep(pause)
        for name, load in list(left.items()):
            before = _stamps(directory)
            try:
                load()
            except Exception as exc:  # no older copy to fall back on
                log.warning("%s: %s", name, exc)
            if _stamps(directory) != before:
                del left[name]
            time.sleep(gap)
        if not left:
            break
    return list(left)


def keep_longer(directory: Path, previous: Path) -> list[str]:
    """Put back the previous copy of any series that now starts later, ends earlier or has fewer rows."""
    kept = []
    for old_path in sorted(previous.glob("*.parquet")):
        path = directory / old_path.name
        old = _read_series(old_path)
        if path.exists():
            new = _read_series(path)
            if len(new) >= len(old) and new.index[0] <= old.index[0] and new.index[-1] >= old.index[-1]:
                continue
        shutil.copy2(old_path, path)
        kept.append(old_path.stem)
    return kept


def prices_through(directory: Path, settings: dict) -> pd.Timestamp:
    """Last date every fund has a price for. Builds every fund and loads everything else the app needs from
    the files in `directory` alone, so it also checks that the set is complete."""
    from bt.data import load_interest
    from bt.forecast import load_shiller, starting_numbers

    use_cache_dir(directory, downloads=False)
    try:
        last = min(s.end for s in build_universe(settings).values())
        load_borrow_rate(settings)
        load_cpi(settings)
        load_interest(settings)
        load_shiller(settings)
        if missing := starting_numbers(settings).missing:
            raise RuntimeError(f"missing FRED series: {', '.join(missing)}")
    finally:
        use_cache_dir(None)
    return last


def pack(directory: Path, out: Path, settings: dict, old: list[str] = ()) -> dict:
    """Check `directory`'s series and write them to `out` with a manifest, which is returned."""
    through = prices_through(directory, settings)
    files = sorted(directory.glob("*.parquet"))
    manifest = {
        "built_at": pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds"),
        "prices_through": f"{through:%Y-%m-%d}",
        "not_refreshed": sorted(old),
        "series": {p.stem: {"last": f"{s.index[-1]:%Y-%m-%d}", "rows": len(s)}
                   for p, s in ((p, _read_series(p)) for p in files)},
    }
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(MANIFEST, json.dumps(manifest, indent=1))
        for p in files:
            zf.write(p, p.name)
    os.replace(tmp, out)
    return manifest


def build(out: Path, previous: Path | None = None, settings: dict | None = None, **retry) -> dict:
    """Refresh every series (starting from the `previous` snapshot's copies) and pack them into `out`."""
    settings = settings or load_settings()
    with tempfile.TemporaryDirectory(prefix="bt-build-") as tmp:
        old_dir, new_dir = Path(tmp) / "old", Path(tmp) / "new"
        old_dir.mkdir()
        if previous is not None:
            unpack(previous, old_dir)
        shutil.copytree(old_dir, new_dir)
        use_cache_dir(new_dir)
        try:
            failed = refresh_all(new_dir, settings, **retry)
        finally:
            use_cache_dir(None)
        return pack(new_dir, out, settings, failed + keep_longer(new_dir, old_dir))


def unpack(path: Path, directory: Path) -> dict:
    """Unpack a snapshot into an empty `directory` and return its manifest. Raises if anything is off."""
    with zipfile.ZipFile(path) as zf:
        if bad := zf.testzip():
            raise ValueError(f"{bad} is damaged")
        manifest = json.loads(zf.read(MANIFEST))
        members = [i for i in zf.infolist() if i.filename != MANIFEST]
        names = [i.filename for i in members]
        if any(not _MEMBER.match(n) for n in names) or sum(i.file_size for i in members) > MAX_BYTES:
            raise ValueError("unexpected files in the snapshot")
        if sorted(names) != sorted(f"{k}.parquet" for k in manifest["series"]):
            raise ValueError("the snapshot's files don't match its manifest")
        zf.extractall(directory, names)
    built = pd.Timestamp(manifest["built_at"]).timestamp()
    for n in names:
        os.utime(directory / n, (built, built))  # the same stamp on every server start (ui.state.data_stamp)
    return manifest


# ---------------------------------------------------------------------------
# Installing (the public site)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Snapshot:
    asset_id: int
    directory: Path
    manifest: dict

    @property
    def prices_through(self) -> pd.Timestamp:
        return pd.Timestamp(self.manifest["prices_through"])

    def age_days(self, today=None) -> int:
        """Days since the last price every fund has."""
        return (pd.Timestamp(today or pd.Timestamp.now()).normalize() - self.prices_through).days

    def activate(self) -> None:
        """Make the data layer read this snapshot and nothing else. Cheap, so the app does it on every run."""
        use_cache_dir(self.directory, downloads=False)


_current: Snapshot | None = None
_lock = threading.Lock()


def _base_dir() -> Path:
    """This process's folder for installed snapshots, removed at exit."""
    path = Path(tempfile.gettempdir()) / f"backtest-dashboard-{os.getpid()}"
    if not path.exists():
        path.mkdir(mode=0o700)
        atexit.register(shutil.rmtree, path, ignore_errors=True)
    return path


def _github(url: str, token: str, accept: str, **kw):
    import requests

    headers = {"Accept": accept, "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "backtest-dashboard"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    r = requests.get(url, headers=headers, timeout=30, **kw)  # drops the token when redirected to storage
    r.raise_for_status()
    return r


def latest_asset(repo: str, token: str) -> dict:
    """GitHub's description of the published snapshot file (id, url, size, digest)."""
    release = _github(f"https://api.github.com/repos/{repo}/releases/tags/{TAG}", token,
                      "application/vnd.github+json").json()
    for asset in release["assets"]:
        if asset["name"] == ASSET:
            return asset
    raise RuntimeError(f"the {TAG!r} release has no {ASSET}")


def _install(asset: dict, token: str) -> Snapshot:
    data = _github(asset["url"], token, "application/octet-stream").content
    digest = asset.get("digest") or ""
    if len(data) != asset["size"] or (
            digest.startswith("sha256:") and hashlib.sha256(data).hexdigest() != digest.removeprefix("sha256:")):
        raise ValueError("the snapshot arrived incomplete")
    base = _base_dir()
    work = Path(tempfile.mkdtemp(dir=base, prefix=".new-"))
    try:
        (work / ASSET).write_bytes(data)
        files = work / "files"
        files.mkdir()
        manifest = unpack(work / ASSET, files)
        target = base / f"{time.time_ns()}-{asset['id']}"
        os.replace(files, target)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    for stale in sorted(p for p in base.iterdir() if not p.name.startswith("."))[:-2]:
        shutil.rmtree(stale, ignore_errors=True)  # the one before this stays: a page may still be reading it
    return Snapshot(asset["id"], target, manifest)


def ensure_snapshot(repo: str | None = None, token: str | None = None) -> Snapshot:
    """The newest published snapshot, downloaded if this process doesn't have it yet.

    Keeps the current one if GitHub can't be reached or the new file is damaged; raises only when there
    is none. repo ("owner/name") and token default to BT_DATA_REPO and BT_DATA_TOKEN.
    """
    global _current
    repo = repo or os.environ.get("BT_DATA_REPO", "")
    token = token or os.environ.get("BT_DATA_TOKEN", "")
    with _lock:
        try:
            if not repo:
                raise RuntimeError("BT_DATA_REPO isn't set")
            asset = latest_asset(repo, token)
            if _current is None or _current.asset_id != asset["id"] or not _current.directory.exists():
                _current = _install(asset, token)
        except Exception as exc:
            if _current is None or not _current.directory.exists():
                raise
            log.warning("couldn't check for newer data (%s): keeping prices through %s", exc,
                        _current.manifest["prices_through"])
        return _current


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def describe(manifest: dict) -> str:
    lines = [f"built {manifest['built_at']}, {len(manifest['series'])} series, prices through "
             f"{manifest['prices_through']}"]
    old = manifest["not_refreshed"]
    lines.append(f"not refreshed ({len(old)}): {', '.join(old)}" if old else "every series was refreshed")
    return "\n".join(lines)


def _main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build, pack or check a data snapshot for the public site.")
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--build", metavar="OUT", type=Path, help="refresh every series and pack them")
    what.add_argument("--pack", metavar="OUT", type=Path, help="pack the local cache without downloading")
    what.add_argument("--check", metavar="ZIP", type=Path, help="describe a snapshot; exit 1 if its prices are old"
                                                                " or a series wasn't refreshed")
    ap.add_argument("--previous", metavar="ZIP", type=Path, help="with --build: the snapshot to fall back on")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    settings = load_settings()
    if args.build:
        print(describe(build(args.build, args.previous, settings)))
    elif args.pack:
        print(describe(pack(cache_dir(settings), args.pack, settings)).splitlines()[0])
    else:
        with tempfile.TemporaryDirectory(prefix="bt-check-") as tmp:
            manifest = unpack(args.check, Path(tmp))
        print(describe(manifest))
        age = Snapshot(0, Path(), manifest).age_days()
        limit = settings["public"]["stale_days"]
        if age > limit:
            print(f"prices are {age} days old (limit {limit})")
        if age > limit or manifest["not_refreshed"]:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(_main())
