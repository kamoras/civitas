"""Calibrated constants that used to be hand-typed are measured.

AGENTS.md §3a: a value a script or audit produced is generated data, never
a literal pasted into source. Each reference below is measured by the
pipeline from the population it describes, with a bundled fallback file for
before the first run.
"""

import inspect
import json
import os
import time
from unittest.mock import patch

from app.pipeline.analyze import member_figures, president_figures
from app.pipeline.analyze.member_figures import compute_funding_reference
from app.pipeline.analyze.population_reference import FUNDING_REFERENCE
from app.pipeline.analyze.president_figures import compute_president_reference
from app.pipeline.live_references import live_funding_reference


def _funding(small=20, base=1_000_000):
    return {"totalContributions": base, "totalRaised": base, "totalFromPACs": 1, "smallDonorPercentage": small}


class TestFundingReferenceStats:
    def test_the_house_reference_is_the_median_share(self):
        ref = compute_funding_reference([_funding(small=10 + i) for i in range(41)])
        assert ref == {"n": 41, "small_donor_median": 30}

    def test_a_campaign_that_cannot_say_is_left_out_of_the_median(self):
        ref = compute_funding_reference([_funding(small=20)] * 30 + [_funding(small=None)] * 10)
        assert ref == {"n": 40, "small_donor_median": 20}

    def test_too_few_funded_members_measure_nothing(self):
        assert compute_funding_reference([_funding()] * 5) is None


class TestPresidentReference:
    def _row(self, i, **kw):
        return {"id": f"p{i}", "name": f"P{i}", "avg_approval": None, "approval_trend": None,
                "election_margin": None, "historical_legacy_score": None, **kw}

    def test_measures_each_stat_over_the_presidents_that_have_it(self):
        rows = [self._row(i, avg_approval=40 + i, approval_trend=-10.0 + i) for i in range(12)]
        rows += [self._row(100 + i, election_margin=float(i)) for i in range(20)]
        ref = compute_president_reference(rows)
        assert ref["avg_approval"]["n"] == 12 and ref["avg_approval"]["mean"] == 45.5
        assert ref["election_margin"]["n"] == 20
        assert "historical_legacy" not in ref  # too few rated

    def test_a_split_term_president_is_rated_once(self):
        rows = [self._row(i, historical_legacy_score=500 + i) for i in range(10)]
        rows += [
            {**self._row(22, historical_legacy_score=700), "name": "Grover Cleveland"},
            {**self._row(24, historical_legacy_score=700), "name": "Grover Cleveland"},
        ]
        assert compute_president_reference(rows)["historical_legacy"]["n"] == 11


class TestReferenceFiles:
    def test_live_file_overrides_bundled_per_chamber(self, pinned_funding_reference):
        FUNDING_REFERENCE.write("senate", {**pinned_funding_reference["senate"], "small_donor_median": 10.0})
        loaded = FUNDING_REFERENCE.load()
        assert loaded["senate"]["small_donor_median"] == 10.0
        assert loaded["house"] == pinned_funding_reference["house"]  # still bundled

    def test_writes_merge_rather_than_clobber(self, pinned_funding_reference):
        FUNDING_REFERENCE.write("senate", pinned_funding_reference["senate"])
        FUNDING_REFERENCE.write("house", {**pinned_funding_reference["house"], "n": 1})
        on_disk = json.loads(FUNDING_REFERENCE.live_path.read_text())
        assert set(on_disk) == {"senate", "house"}
        assert "computed_at" in on_disk["senate"]

    def test_reader_picks_up_another_process_writing_the_file(self, pinned_funding_reference):
        """The API worker that didn't run the pipeline must not keep serving
        the previous run's reference from its cache."""
        FUNDING_REFERENCE.write("senate", pinned_funding_reference["senate"])
        FUNDING_REFERENCE.load()
        path = FUNDING_REFERENCE.live_path
        data = json.loads(path.read_text())
        data["senate"]["small_donor_median"] = 7.0
        path.write_text(json.dumps(data))
        later = time.time() + 5
        os.utime(path, (later, later))
        assert FUNDING_REFERENCE.load()["senate"]["small_donor_median"] == 7.0

    def test_a_stat_missing_this_run_keeps_its_last_value(self):
        FUNDING_REFERENCE.write("senate", {"small_donor_median": 33.0})
        merged = live_funding_reference("senate", [_funding(small=None) for _ in range(40)])
        assert merged["senate"]["n"] == 40  # measured this run
        assert merged["senate"]["small_donor_median"] == 33.0  # kept


def test_nothing_hand_typed_remains_for_these_constants():
    """The literals these references replaced must not creep back in."""
    assert "12.26" not in inspect.getsource(member_figures)
    ps = inspect.getsource(president_figures)
    for literal in ("50.93", "549.14", "-13.72", "8.39"):
        assert f"= {literal}" not in ps, literal


@patch.object(member_figures, "_small_donor_baseline_fit_cache", None)
def test_bundled_small_donor_fit_still_loads():
    assert member_figures._small_donor_baseline_fit()["A"] > 0
