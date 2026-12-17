"""Portfolio editing helpers: validation, leverage, scaling and the YAML round trip."""
import random

import pytest
import yaml

from bt import portfolios as pf
from bt.config import load_portfolios, load_settings

FUNDS = ["VOO", "QQQ", "QQQM", "TQQQ", "AVUV", "AVDV", "VYMI"]
LEV = {"TQQQ": 3.0}


def test_valid_portfolios_have_no_problems():
    for name, weights in load_portfolios().items():
        assert pf.problems(weights, list(load_settings()["funds"])) == [], name


def test_examples_fit_on_the_public_site():
    assert len(load_portfolios()) <= load_settings()["public"]["max_portfolios"]


@pytest.mark.parametrize(
    "weights,fragment",
    [
        ({}, "Add at least one fund"),
        ({"VOO": 60, "XYZ": 40}, "Unknown fund: XYZ"),
        ({"VOO": 100, "QQQ": 0}, "above 0%"),
        ({"VOO": 110, "QQQ": -10}, "above 0%"),
        ({"VOO": 60, "QQQ": 30}, "add up to 90%"),
    ],
)
def test_problems_explain_what_is_wrong(weights, fragment):
    assert any(fragment in p for p in pf.problems(weights, FUNDS))


def test_name_rules():
    existing = {"core": {}, "tilt": {}}
    assert pf.name_problem("", existing) == "Give the portfolio a name."
    assert "already exists" in pf.name_problem("core", existing)
    assert pf.name_problem("core", existing, current="core") is None  # renaming to itself is fine
    assert pf.name_problem("my mix 2", existing) is None
    assert pf.name_problem("bad:name", existing) is not None
    assert pf.unique_name("core", existing) == "core 2"
    assert pf.unique_name("new", existing) == "new"


def test_effective_leverage():
    assert pf.effective_leverage({"VOO": 85, "TQQQ": 15}, LEV) == pytest.approx(1.30)
    assert pf.effective_leverage({"VOO": 50, "QQQ": 30, "TQQQ": 20}, LEV) == pytest.approx(1.40)
    assert pf.effective_leverage({"VOO": 50, "TQQQ": 25}, LEV) == pytest.approx(5 / 3)  # normalized first


def test_scale_to_100_is_exact_and_keeps_proportions():
    rng = random.Random(7)
    for _ in range(200):
        w = {f: rng.uniform(0.5, 60) for f in rng.sample(FUNDS, rng.randint(1, 7))}
        out = pf.scale_to_100(w)
        assert sum(out.values()) == pytest.approx(100.0, abs=1e-9)
        assert pf.problems(out, FUNDS) == []
        biggest = max(w, key=w.get)
        for f in w:
            if f != biggest:
                assert out[f] == pytest.approx(w[f] * 100 / sum(w.values()), abs=0.005)


def test_yaml_round_trip_keeps_names_as_strings():
    ports = {**load_portfolios(), "60_40": {"VOO": 60, "QQQ": 40}}
    text = pf.dump_yaml(ports)
    assert '"60_40":' in text  # quoted: unquoted digit-underscore keys parse as integers
    assert yaml.safe_load(text) == ports


def test_save_writes_atomically_and_validates(tmp_path):
    path = tmp_path / "portfolios.yaml"
    ports = {"60_40": {"VOO": 60, "QQQ": 40}, "my mix": {"VOO": 72.5, "AVUV": 27.5}}
    pf.save(ports, FUNDS, path)
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == ports
    assert [p.name for p in tmp_path.iterdir()] == ["portfolios.yaml"]  # no temp files left

    with pytest.raises(ValueError, match="add up to 90%"):
        pf.save({"bad": {"VOO": 90}}, FUNDS, path)
    with pytest.raises(ValueError, match="at least one"):
        pf.save({}, FUNDS, path)
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == ports  # a failed save changes nothing
