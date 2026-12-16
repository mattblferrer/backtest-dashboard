"""The public site (BT_PUBLIC=1): nothing is saved on the server, uploads are checked, limits hold. Offline."""
import threading
import time

import pytest
import yaml

from bt import portfolios as pf
from bt.config import ROOT, load_portfolios, load_settings, use_cache_dir

FUNDS = list(load_settings()["funds"])
LIMIT = load_settings()["public"]["max_portfolios"]
HARNESS = f"""
from ui import state as S
import streamlit as st
S.init_state()
st.navigation([st.Page({str(ROOT / "ui" / "page_portfolios.py")!r}, default=True)]).run()
"""


@pytest.fixture(autouse=True)
def public(monkeypatch, tmp_path):
    """Public mode with no data source, and a stand-in for the real portfolios file."""
    monkeypatch.setenv("BT_PUBLIC", "1")
    for name in ("BT_DATA_REPO", "BT_DATA_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    target = tmp_path / "portfolios.yaml"
    monkeypatch.setattr(pf, "PORTFOLIOS_FILE", target)
    yield target
    use_cache_dir(None)


def page():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_string(HARNESS, default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def button(at, label):
    return next(b for b in at.button if b.label == label)


def upload(at, text):
    at.file_uploader[0].upload("mine.yaml", text.encode(), "application/yaml").run()
    assert not at.exception, [e.value for e in at.exception]


# ---------------------------------------------------------------------------
# Reading an uploaded file
# ---------------------------------------------------------------------------
def test_download_then_upload_gives_the_same_portfolios():
    ports = {"60_40": {"VOO": 60.0, "BND": 40.0}, "1.5x - mix": {"TQQQ": 12.5, "VOO": 87.5}}
    text = pf.dump_yaml(ports, pf.DOWNLOAD_HEADER)
    assert pf.parse_yaml(text.encode(), FUNDS, 6) == ports


def test_an_unquoted_name_is_read_as_text():
    assert pf.parse_yaml(b"60_40:\n  VOO: 60\n  BND: 40\n", FUNDS, 6) == {"60_40": {"VOO": 60.0, "BND": 40.0}}


@pytest.mark.parametrize("text, reason", [
    ("", "empty"),
    ("{}", "no portfolios"),
    ("just words", "doesn't look like"),
    ("- VOO\n- BND", "doesn't look like"),
    ("a: 5", "doesn't look like"),
    ("a:\n", "doesn't look like"),
    ("a: {VOO: 60", "valid YAML"),
    ("a: {VOO: 100}\n---\nb: {VOO: 100}", "valid YAML"),
    ("a: &x {VOO: 100}\nb: *x", "aliases"),
    ("a: {VOO: [100]}", "lists inside lists"),
    ("[" * 5000, "lists inside lists"),
    ("a: {VOO: lots}", "isn't a number"),
    ("a: {VOO: !!python/object/apply:os.getcwd []}", "lists inside lists"),
    ("a: {VOO: .nan}", "isn't a number"),
    ("a: {VOO: nan}", "above 0%"),
    ("a: {VOO: 150, BND: -50}", "above 0%"),
    ("a: {VOO: 60}", "not 100%"),
    ("a: {NOPE: 100}", "Unknown fund"),
    ("a: {VOO: 50, VOO: 50}", "twice"),
    ("a: {VOO: 100}\na: {VOO: 100}", "already exists"),
    ("<b>x</b>: {VOO: 100}", "letters, digits"),
    ("\n".join(f"p{i}: {{VOO: 100}}" for i in range(7)), "limit here is 6"),
    ("# " + "x" * pf.MAX_UPLOAD_BYTES, "too big"),
])
def test_bad_files_are_refused_with_a_reason(text, reason):
    with pytest.raises(ValueError, match=reason):
        pf.parse_yaml(text.encode(), FUNDS, 6)


def test_a_binary_file_is_refused():
    with pytest.raises(ValueError, match="plain text"):
        pf.parse_yaml(b"\xff\xfe\x00\x01", FUNDS, 6)


# ---------------------------------------------------------------------------
# The Portfolios page
# ---------------------------------------------------------------------------
def test_no_save_button_and_nothing_is_written(public):
    at = page()
    labels = [b.label for b in at.button]
    assert "Save to portfolios.yaml" not in labels and "Discard changes" not in labels
    assert at.download_button[0].label == "Download my portfolios"
    with pytest.raises(RuntimeError, match="public mode"):
        pf.save({"a": {"VOO": 100}}, FUNDS)
    assert not public.exists()


def test_upload_replaces_the_portfolios_and_examples_come_back():
    at = page()
    at.selectbox(key="builder_sel").set_value("100_qqq").run()
    upload(at, "mine: {VOO: 60, BND: 40}")
    assert at.session_state["portfolios"] == {"mine": {"VOO": 60.0, "BND": 40.0}}
    assert at.selectbox(key="builder_sel").value == "mine" and not at.error
    assert at.number_input(key="w::mine::VOO").value == 60.0
    upload(at, "other: {VOO: 100}")  # the box is usable again
    assert list(at.session_state["portfolios"]) == ["other"]
    button(at, "Back to the examples").click().run()
    assert at.session_state["portfolios"] == load_portfolios()


def test_a_bad_upload_changes_nothing():
    at = page()
    before = dict(at.session_state["portfolios"])
    upload(at, "mine: {VOO: 60}")
    assert any("not 100%" in e.value and "unchanged" in e.value for e in at.error)
    assert at.session_state["portfolios"] == before


def test_portfolio_limit():
    at = page()
    while len(at.session_state["portfolios"]) < LIMIT:
        assert not button(at, "New").disabled
        button(at, "Duplicate").click().run()
    assert button(at, "New").disabled and button(at, "Duplicate").disabled
    button(at, "Delete").click().run()
    assert not button(at, "New").disabled


def test_visitors_do_not_share_portfolios():
    one, two = page(), page()
    upload(one, "mine: {VOO: 100}")
    two.run()
    assert two.session_state["portfolios"] == load_portfolios() == yaml.safe_load(
        (ROOT / "config" / "portfolios.yaml").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Load and startup
# ---------------------------------------------------------------------------
def test_limits_apply_only_in_public_mode(monkeypatch):
    from ui import state as S

    limits = load_settings()["public"]
    assert (S.max_paths(), S.max_portfolios()) == (limits["max_paths"], limits["max_portfolios"])
    monkeypatch.delenv("BT_PUBLIC")
    assert (S.max_paths(), S.max_portfolios()) == (5000, None)


@pytest.mark.parametrize("is_public, most", [(True, 1), (False, 2)])
def test_heavy_runs_take_turns_in_public_mode(monkeypatch, is_public, most):
    from ui import state as S

    if not is_public:
        monkeypatch.delenv("BT_PUBLIC")
    running, seen = [], []
    together = threading.Barrier(2)

    @S.heavy
    def work():
        running.append(1)
        if not is_public:
            together.wait(timeout=10)
        time.sleep(0.05)
        seen.append(len(running))
        if not is_public:
            together.wait(timeout=10)
        running.pop()

    threads = [threading.Thread(target=work) for _ in range(2)]
    [t.start() for t in threads]
    [t.join(timeout=20) for t in threads]
    assert max(seen) == most and len(seen) == 2


def test_app_explains_when_there_is_no_data(monkeypatch):
    from streamlit.testing.v1 import AppTest

    from bt import snapshot
    from ui import state as S

    S._snapshot.clear()
    monkeypatch.setattr(snapshot, "_current", None)
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()
    assert not at.exception
    assert len(at.error) == 1 and "try again in a few minutes" in at.error[0].value


# ---------------------------------------------------------------------------
# Wording and the parts only the public site shows
# ---------------------------------------------------------------------------
FOOTER = """
import pandas as pd
import streamlit as st
from bt.snapshot import Snapshot
from ui import public
from ui import state as S
S.init_state()
day = pd.Timestamp.now().normalize() - pd.Timedelta(days=st.session_state.get("age", 3))
public.sidebar_footer(Snapshot(1, None, {"prices_through": f"{day:%Y-%m-%d}"}))
public.introduction(opening_page=st.session_state.get("opening", True))
"""


def test_footer_shows_the_data_date_and_warns_when_it_is_old():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_string(FOOTER).run()
    assert not at.exception and "Prices through" in at.sidebar.caption[0].value and not at.sidebar.warning
    at.session_state["age"] = load_settings()["public"]["stale_days"] + 1
    assert "out of date" in at.run().sidebar.warning[0].value


def test_introduction_folds_after_visiting_another_page():
    from streamlit.testing.v1 import AppTest

    def intro(at):
        return next((e for e in at.main.expander if e.label.startswith("New here")), None)

    at = AppTest.from_string(FOOTER).run()
    assert intro(at).proto.expanded and intro(at.run()).proto.expanded
    at.session_state["opening"] = False
    assert intro(at.run()) is None
    at.session_state["opening"] = True
    assert not intro(at.run()).proto.expanded


def test_the_portfolios_page_does_not_mention_local_files():
    at = page()
    shown = [e.value for kind in ("caption", "markdown", "warning", "info") for e in getattr(at, kind)]
    shown += [x for b in at.button for x in (b.label, b.help)]
    assert not [x for x in shown if "settings.yaml" in x or "portfolios.yaml" in x]


@pytest.mark.parametrize("agent, phone", [
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile/15E148 Safari/604.1", True),
    ("Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36", True),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36", False),
    (None, False),
])
def test_phones_are_recognized(monkeypatch, agent, phone):
    from types import SimpleNamespace

    from ui import state as S

    headers = {"User-Agent": agent} if agent else {}
    monkeypatch.setattr(S, "st", SimpleNamespace(context=SimpleNamespace(headers=headers)))
    assert S.on_phone() is phone


# ---------------------------------------------------------------------------
# The whole site (needs the real price cache, so it runs with the network suite)
# ---------------------------------------------------------------------------
@pytest.mark.network
def test_every_page_runs_from_a_snapshot_without_downloading(monkeypatch, tmp_path):
    """app.py in public mode on a snapshot of the local cache, with every outside connection refused."""
    import hashlib
    import socket
    from types import SimpleNamespace

    from streamlit.testing.v1 import AppTest

    from bt import snapshot as snap
    from bt.config import cache_dir
    from ui import state as S

    settings = load_settings()
    local = cache_dir(settings)
    snap.pack(local, tmp_path / "snapshot.zip", settings)
    data = (tmp_path / "snapshot.zip").read_bytes()
    asset = {"name": snap.ASSET, "id": 1, "url": "asset", "size": len(data),
             "digest": f"sha256:{hashlib.sha256(data).hexdigest()}"}
    monkeypatch.setattr(snap, "_github",
                        lambda *a, **kw: SimpleNamespace(content=data, json=lambda: {"assets": [asset]}))
    monkeypatch.setattr(snap, "_current", None)
    base = tmp_path / "installed"
    base.mkdir()
    monkeypatch.setattr(snap, "_base_dir", lambda: base)
    monkeypatch.setenv("BT_DATA_REPO", "owner/name")
    S._snapshot.clear()

    tried, here = [], ("localhost", "127.0.0.1", "::1", None)
    lookup, connect = socket.getaddrinfo, socket.socket.connect

    def blocked_lookup(host, *args, **kw):
        if host not in here:
            tried.append(host)
            raise OSError("blocked")
        return lookup(host, *args, **kw)

    def blocked_connect(self, address):
        if isinstance(address, tuple) and address[0] not in here:
            tried.append(address)
            raise OSError("blocked")
        return connect(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", blocked_lookup)
    monkeypatch.setattr(socket.socket, "connect", blocked_connect)

    def check(at, where):
        assert not at.exception, (where, [e.value for e in at.exception])
        assert not at.error, (where, [e.value for e in at.error])
        shown = [e.value for kind in ("caption", "markdown", "warning", "info") for e in getattr(at, kind)]
        shown += [x for b in at.button for x in (b.label, b.help)]
        assert not [x for x in shown if "settings.yaml" in x or "portfolios.yaml" in x], where

    try:
        at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=300).run()
        check(at, "opening page")
        assert cache_dir().is_relative_to(base)
        assert any(c.value.startswith("Prices through") for c in at.sidebar.caption)
        assert at.main.expander[0].label == "New here? Start with this"
        for name in ("portfolios", "start_dates", "last", "might_happen", "leverage", "data"):
            at.switch_page(f"ui/page_{name}.py").run()
            check(at, name)
        at.toggle(key="withdraw_on").set_value(True).run()
        at.switch_page("ui/page_last.py").run()
        check(at, "withdrawing")
        at.switch_page("ui/page_might_happen.py").run()
        assert at.number_input(key="mc_paths").max == settings["public"]["max_paths"]
        next(w for w in at.get("segmented_control") if w.key == "returns_mode").set_value("assumed").run()
        check(at, "assumed returns")
        assert "FRED" in at.session_state["fc_source"] and "couldn't be loaded" not in at.session_state["fc_source"]
        assert not tried
    finally:
        S._snapshot.clear()
