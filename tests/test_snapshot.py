"""Data snapshots: building, checking and installing them. GitHub and every data source are faked."""
import hashlib
import json
import zipfile

import numpy as np
import pandas as pd
import pytest

from bt import snapshot as snap
from bt.config import cache_dir, downloads_allowed, load_settings, use_cache_dir
from bt.data import _read_series, _write_series, cached


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    """No snapshot in use before or after, and installs go under the test's folder."""
    base = tmp_path / "installed"
    base.mkdir()
    monkeypatch.setattr(snap, "_base_dir", lambda: base)
    monkeypatch.setattr(snap, "_current", None)
    for name in ("BT_PUBLIC", "BT_DATA_REPO", "BT_DATA_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    yield
    use_cache_dir(None)


def series(n=10, start="2020-01-01", value=1.0):
    return pd.Series(np.full(n, value), index=pd.bdate_range(start, periods=n))


@pytest.fixture
def world(monkeypatch):
    """Two raw series whose downloads the test controls, and a data check that skips the real funds."""
    fetch = {"yahoo_A": lambda: series(10), "fred_B": lambda: series(5)}
    monkeypatch.setattr(snap, "raw_loaders", lambda settings: {
        k: lambda k=k: cached(k, lambda: fetch[k](), refresh=True) for k in fetch})
    monkeypatch.setattr(snap, "prices_through",
                        lambda directory, settings: _read_series(directory / "yahoo_A.parquet").index[-1])
    return fetch


QUICK = {"attempts": 2, "pause": 0, "gap": 0}


def broken():
    raise ConnectionError("blocked")


def test_build_and_unpack_round_trip(world, tmp_path):
    manifest = snap.build(tmp_path / "s.zip", **QUICK)
    assert manifest["not_refreshed"] == [] and set(manifest["series"]) == {"yahoo_A", "fred_B"}
    assert manifest["prices_through"] == f"{series(10).index[-1]:%Y-%m-%d}"
    out = tmp_path / "out"
    out.mkdir()
    assert snap.unpack(tmp_path / "s.zip", out) == manifest
    pd.testing.assert_series_equal(_read_series(out / "yahoo_A.parquet"), series(10), check_names=False,
                                   check_freq=False, check_index_type=False)
    assert downloads_allowed()  # building leaves no switch behind


def test_a_failed_series_keeps_its_previous_copy(world, tmp_path):
    snap.build(tmp_path / "old.zip", **QUICK)
    tries = []
    world["fred_B"] = lambda: tries.append(1) or broken()
    world["yahoo_A"] = lambda: series(11)
    manifest = snap.build(tmp_path / "new.zip", tmp_path / "old.zip", **QUICK)
    assert manifest["not_refreshed"] == ["fred_B"] and len(tries) == 2
    assert manifest["series"]["fred_B"]["rows"] == 5 and manifest["series"]["yahoo_A"]["rows"] == 11


def test_a_series_that_recovers_on_a_later_try_counts_as_refreshed(world, tmp_path):
    tries = []
    world["fred_B"] = lambda: series(5) if len(tries) else tries.append(1) or broken()
    assert snap.build(tmp_path / "s.zip", **QUICK)["not_refreshed"] == []


@pytest.mark.parametrize("new", [series(8), series(10, "2019-12-01"), series(10, "2020-01-08")],
                         ids=["fewer rows", "ends earlier", "starts later"])
def test_a_shorter_series_is_rejected(world, tmp_path, new):
    snap.build(tmp_path / "old.zip", **QUICK)
    world["yahoo_A"] = lambda: new
    manifest = snap.build(tmp_path / "new.zip", tmp_path / "old.zip", **QUICK)
    assert manifest["not_refreshed"] == ["yahoo_A"]
    assert manifest["series"]["yahoo_A"] == {"last": f"{series(10).index[-1]:%Y-%m-%d}", "rows": 10}


def test_nothing_is_written_when_the_data_is_incomplete(world, tmp_path, monkeypatch):
    def incomplete(directory, settings):
        raise RuntimeError("no cached data")

    monkeypatch.setattr(snap, "prices_through", incomplete)
    with pytest.raises(RuntimeError):
        snap.build(tmp_path / "s.zip", **QUICK)
    assert not (tmp_path / "s.zip").exists() and downloads_allowed()


def test_every_configured_raw_series_has_one_loader(monkeypatch, tmp_path):
    """Run the real loaders against a fake `cached`: each key is fetched once, and covers every source."""
    keys = []

    def fake(key, fetch, refresh=False, **kw):
        assert refresh
        keys.append(key)
        return pd.Series(1.0, index=pd.date_range("2020-01-01", periods=24, freq="MS"))

    monkeypatch.setattr("bt.data.cached", fake)
    monkeypatch.setattr("bt.forecast.cached", fake)
    settings = load_settings()
    for load in snap.raw_loaders(settings).values():
        load()
    assert len(keys) == len(set(keys))
    tickers = {s["ticker"] for s in settings["sources"].values() if "ticker" in s}
    assert {f"yahoo_{t}" for t in tickers} <= set(keys)
    assert {"cpi_CPIAUCNS", "fred_DTB3", "fred_TB3MS", "fred_GS10", "payouts_VUSTX", "shiller_cape"} <= set(keys)


@pytest.mark.parametrize("change", ["extra", "missing", "path"])
def test_unpack_refuses_unexpected_contents(world, tmp_path, change):
    snap.build(tmp_path / "s.zip", **QUICK)
    with zipfile.ZipFile(tmp_path / "s.zip") as zf:
        files = {n: zf.read(n) for n in zf.namelist()}
    if change == "missing":
        del files["fred_B.parquet"]
    else:
        files["extra.parquet" if change == "extra" else "../evil.parquet"] = b"x"
    with zipfile.ZipFile(tmp_path / "bad.zip", "w") as zf:
        for n, data in files.items():
            zf.writestr(n, data)
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(ValueError):
        snap.unpack(tmp_path / "bad.zip", out)
    assert not list(tmp_path.glob("*.parquet")) and not list(out.iterdir())


# ---------------------------------------------------------------------------
# Installing
# ---------------------------------------------------------------------------
class FakeGitHub:
    def __init__(self):
        self.asset_id, self.data, self.down, self.downloads = 1, b"", False, 0

    def __call__(self, url, token, accept, **kw):
        assert token == "secret"
        if self.down:
            raise ConnectionError("GitHub is down")
        if url.endswith("/releases/tags/data"):
            assert url == "https://api.github.com/repos/me/data/releases/tags/data"
            body = {"assets": [{"name": "snapshot.zip", "id": self.asset_id, "url": "https://asset",
                                "size": len(self.data), "digest": f"sha256:{hashlib.sha256(self.data).hexdigest()}"}]}
            return type("R", (), {"json": lambda s: json.loads(json.dumps(body))})()
        self.downloads += 1
        return type("R", (), {"content": self.sent()})()

    def sent(self):
        return self.data


@pytest.fixture
def github(world, tmp_path, monkeypatch):
    fake = FakeGitHub()
    snap.build(tmp_path / "s.zip", **QUICK)
    fake.data = (tmp_path / "s.zip").read_bytes()
    monkeypatch.setattr(snap, "_github", fake)
    monkeypatch.setenv("BT_DATA_REPO", "me/data")
    monkeypatch.setenv("BT_DATA_TOKEN", "secret")
    return fake


def publish(github, world, tmp_path, rows):
    world["yahoo_A"] = lambda: series(rows)
    snap.build(tmp_path / f"{rows}.zip", **QUICK)
    github.data, github.asset_id = (tmp_path / f"{rows}.zip").read_bytes(), rows


def test_install_then_reuse_then_update(github, world, tmp_path):
    first = snap.ensure_snapshot()
    assert snap.ensure_snapshot() is first and github.downloads == 1

    for rows in (11, 12):
        publish(github, world, tmp_path, rows)
        new = snap.ensure_snapshot()
        assert len(_read_series(new.directory / "yahoo_A.parquet")) == rows
    assert github.downloads == 3
    assert not first.directory.exists()  # two back: gone; the previous one stays for pages still reading it
    assert len([p for p in new.directory.parent.iterdir()]) == 2


def test_a_snapshot_in_use_is_never_refetched(github):
    s = snap.ensure_snapshot()
    s.activate()
    assert cache_dir() == s.directory and not downloads_allowed()
    assert len(cached("yahoo_A", broken, refresh=True, max_age_hours=0)) == 10
    with pytest.raises(RuntimeError, match="downloads are off"):
        cached("yahoo_NEW", lambda: pytest.fail("downloaded"))


def test_problems_keep_the_current_snapshot(github, world, tmp_path, monkeypatch):
    first = snap.ensure_snapshot()
    github.down = True
    assert snap.ensure_snapshot() is first
    github.down = False
    publish(github, world, tmp_path, 11)
    monkeypatch.setattr(github, "sent", lambda: github.data[:-10], raising=False)
    assert snap.ensure_snapshot() is first and first.directory.exists()
    assert len(list(first.directory.parent.iterdir())) == 1  # nothing half-installed left behind


def test_no_snapshot_at_all_raises(github):
    github.down = True
    with pytest.raises(ConnectionError):
        snap.ensure_snapshot()


def test_public_mode_never_downloads(monkeypatch, tmp_path):
    monkeypatch.setenv("BT_PUBLIC", "1")
    with pytest.raises(RuntimeError, match="downloads are off"):
        cached("k", lambda: pytest.fail("downloaded"), directory=tmp_path)
    _write_series(series(), tmp_path / "k.parquet")
    assert len(cached("k", lambda: pytest.fail("downloaded"), directory=tmp_path, max_age_hours=0)) == 10


def test_age_counts_from_the_last_price():
    s = snap.Snapshot(1, None, {"prices_through": "2026-12-14"})
    assert s.age_days("2026-12-16 23:00") == 2


def test_check_fails_when_a_series_was_not_refreshed(world, tmp_path):
    """The scheduled job ends with this check, so GitHub emails the owner about a partly failed refresh."""
    today = pd.Timestamp.now().normalize()
    world["yahoo_A"] = lambda: pd.Series(1.0, index=pd.date_range(end=today, periods=10))
    snap.build(tmp_path / "old.zip", **QUICK)
    assert snap._main(["--check", str(tmp_path / "old.zip")]) == 0
    world["fred_B"] = broken
    snap.build(tmp_path / "new.zip", tmp_path / "old.zip", **QUICK)
    assert snap._main(["--check", str(tmp_path / "new.zip")]) == 1
