"""Sanity checks on config files, so a typo fails fast instead of deep inside a run."""
import pytest


def test_portfolio_weights_sum_to_100(portfolios):
    for name, weights in portfolios.items():
        assert sum(weights.values()) == pytest.approx(100.0), name


def test_portfolio_funds_are_defined(portfolios, settings):
    funds = settings["funds"]
    for name, weights in portfolios.items():
        for fund in weights:
            assert fund in funds, f"{name}: {fund} missing from settings.funds"


def test_fund_chains_reference_known_sources(settings):
    sources = settings["sources"]
    for fund, spec in settings["funds"].items():
        assert spec["chain"], fund
        for src in spec["chain"]:
            assert src in sources, f"{fund}: unknown source {src}"


def test_letf_underlyings_are_known_sources_or_funds(settings):
    sources, funds = settings["sources"], settings["funds"]
    for key, spec in settings["letf"].items():
        if key == "borrow_rate":
            continue
        assert ("underlying" in spec) != ("underlying_fund" in spec), f"{key}: give exactly one underlying"
        if "underlying" in spec:
            assert spec["underlying"] in sources, key
        else:
            assert spec["underlying_fund"] in funds, key
            assert key not in funds[spec["underlying_fund"]]["chain"], key
        assert spec["leverage"] > 1 or spec["leverage"] < 0, key  # leveraged or inverse
        assert spec["leverage"] == funds[key]["leverage"], f"{key}: leverage differs between letf and funds"
        assert {"expense_ratio", "borrow_spread"} <= set(spec), key


def test_every_simulated_source_has_a_letf_entry(settings):
    for key, src in settings["sources"].items():
        if src["type"] == "letf":
            assert src["fund"] in settings["letf"], key


def test_every_fund_has_a_known_category_and_label(settings):
    cats = settings["categories"]
    for fund, spec in settings["funds"].items():
        assert spec.get("category") in cats, fund
        assert spec.get("label"), fund
        lev = spec["leverage"]
        assert (spec["category"] == "Inverse") == (lev < 0), fund
        assert (spec["category"] == "Leveraged") == (lev > 1), fund


def test_blend_sources_reference_funds_and_sum_to_one(settings):
    for key, src in settings["sources"].items():
        if src["type"] == "blend":
            assert all(f in settings["funds"] for f in src["parts"]), key
            assert sum(src["parts"].values()) == pytest.approx(1.0), key


def test_fama_french_sources_name_a_column(settings):
    for key, src in settings["sources"].items():
        if src["type"] == "fama_french":
            assert ("column" in src) != ("columns" in src), key


def test_price_only_indexes_have_dividend_yield(settings):
    for key, src in settings["sources"].items():
        if src["type"] == "yahoo_index":
            assert "dividend_yield" in src, key


def test_synthetic_fixtures_are_well_formed(synthetic_prices, constant_return_prices):
    assert synthetic_prices.notna().all().all()
    assert (synthetic_prices > 0).all().all()
    assert constant_return_prices.pct_change().dropna().round(12).nunique() == 1


def test_portfolio_names_are_strings(portfolios):
    # unquoted names like 60_40 parse as integers in YAML
    assert all(isinstance(name, str) for name in portfolios)
    assert "100_voo" in portfolios
