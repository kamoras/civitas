"""The economy over a presidency, beside measured populations
(docs/research/president-scores.md)."""

from app.models import President
from app.pipeline.analyze.president_figures import (
    compute_president_reference,
    economy_facts,
    jobs_per_attributed_year,
    peer_relative,
)


def test_gdp_is_stated_beside_its_own_data_regime():
    """Prewar estimates vary more by construction, so growth is beside other
    terms of the same era (conftest pins both means)."""
    prewar, postwar = economy_facts(None, 5.0, 4.0, 1890), economy_facts(None, 5.0, 4.0, 1990)
    assert (prewar["gdpMean"], prewar["gdpSince"]) == (3.317, False)
    assert (postwar["gdpMean"], postwar["gdpSince"]) == (2.8371, True)


def test_postwar_gdp_is_stated_relative_to_peer_economies():
    # 3.5% per person against peers' 2.0%; half a point of the difference
    # was the peers' catch-up, set aside.
    facts = economy_facts(None, 9.9, 4.0, 1990, gdp_per_person=3.5, gdp_peer_median=2.0, gdp_relative=1.0)
    assert facts["gdpRelative"] == 1.0 and facts["gdpRelativeMean"] == 0.0
    assert facts["gdpCatchUp"] == 0.5
    assert facts["gdpMean"] is None  # the raw figure's own comparison is not made beside it


def test_peer_figures_do_not_apply_before_1947_or_when_missing():
    assert peer_relative(1890, 1.0) is None
    assert peer_relative(1990, None) is None
    prewar = economy_facts(None, 3.317, 4.0, 1890, gdp_per_person=9.0, gdp_peer_median=0.0, gdp_relative=9.0)
    assert prewar == economy_facts(None, 3.317, 4.0, 1890)
    # Postwar without peer figures yet: total growth beside postwar terms.
    assert economy_facts(None, 2.8371, 4.0, 1990)["gdpMean"] == 2.8371


def test_jobs_use_the_attributed_window_and_the_measured_population():
    assert jobs_per_attributed_year(7.0, 8.0) == 1.0
    facts = economy_facts(1.2351 * 7, None, 8.0, 2009)
    assert facts["jobsPerYear"] == round(facts["jobsMean"], 3) == 1.235


def test_nothing_on_file_is_no_figure():
    facts = economy_facts(None, None, 4.0, 1990)
    assert set(facts.values()) == {None}


def test_reference_measures_each_new_stat_from_the_population():
    rows = [
        {"id": f"p{i}", "name": f"P{i}", "gdp_growth_avg": 2.0 + i % 3, "term_start_year": 1800 + 10 * i,
         "jobs_created_millions": 4.0 + i % 2, "term_years": 4.0}
        for i in range(24)
    ]
    ref = compute_president_reference(rows)
    assert ref["gdp_growth_prewar"]["n"] == 15  # 1800..1940
    # 1950-2030 is nine presidencies: measured (no count is typed); the
    # caller keeps a persisted value only if it was measured on more
    # (keep_fuller).
    assert ref["gdp_growth_postwar"]["n"] == 9
    assert ref["jobs_per_year"]["n"] == 24
    assert "gdp_growth_relative" not in ref  # no peer figures given


def test_reference_measures_relative_growth_over_postwar_terms_only():
    rows = [
        {"id": f"p{i}", "term_start_year": 1890 + 8 * i, "gdp_growth_relative": float(i % 2)}
        for i in range(20)
    ]
    ref = compute_president_reference(rows)
    # Terms start 1890, 1898, ... 2042: the 12 from 1954 on are postwar.
    assert ref["gdp_growth_relative"]["n"] == 12
    assert "rulemaking_finalized_pct" not in ref


def test_the_stale_adjusted_gdp_column_is_gone():
    assert not hasattr(President, "gdp_growth_adjusted")
