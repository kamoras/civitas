"""How often a member breaks with their party beside how often same-party
members of seats like theirs do (docs/research/constituent-alignment.md).

- The seat's expected break rate is measured from the chamber every run,
  per party (compute_constituent_reference), not a hand-set curve.
- Every party-line roll call counts once, unweighted.
- A position is congress-specific Nokken-Poole, not career DW-NOMINATE.

conftest pins the reference: expected break rate 10% in a swing seat, 5% in
a maximally safe one, 30% in a maximally opposed one.
"""

import json
import pathlib

import pytest

from app.config_definitions import CONSTITUENT_REFERENCE_STATISTIC
from app.pipeline.analyze import member_figures
from app.pipeline.analyze.member_figures import (
    _expected_break_rate,
    _fractional_logit,
    compute_constituent_reference,
    constituent_reference_inputs,
    expected_break_rate,
    party_break_rate,
)
from app.pipeline.analyze.population_reference import CONSTITUENT_REFERENCE
from app.pipeline.fetch.voteview import _position_column, build_chamber_ideal_points


@pytest.fixture(autouse=True)
def seats(monkeypatch):
    """SW is a swing state, DS is D+15 (maximally safe for a D, maximally
    opposed for an R)."""
    monkeypatch.setattr(member_figures, "_state_pvi", lambda: {"SW": 0, "DS": -15, "AL": 15})
    monkeypatch.setattr(member_figures, "_district_pvi_cache", {"AL-7": -13})
    monkeypatch.setattr(member_figures, "_district_pvi_stamp", None)
    monkeypatch.setattr(member_figures, "_member_ideal_points_cache", {})


def record(breaks, total=100, **extra):
    votes = [
        {"billId": f"b{i}", "votedWithParty": i >= breaks, "policyArea": "JUSTICE", **extra}
        for i in range(total)
    ]
    return {"keyVotes": votes, "recentVotes": []}


def expected(state="SW", party="D", district=None, caucus=None, reference=None):
    return expected_break_rate(state, party, caucus, district, reference)


class TestExpectedRate:
    def test_it_follows_the_seats_lean_toward_the_members_party(self):
        assert expected() == pytest.approx(0.10)
        assert expected("DS") == pytest.approx(0.05)  # a D in a D+15 state
        assert expected("DS", party="R") == pytest.approx(0.30)  # an R there

    def test_it_is_per_party(self):
        ref = {"senate": {"statistic": CONSTITUENT_REFERENCE_STATISTIC, "expected": {
            "D": {"a": 0.10, "b": 0.0}, "R": {"a": 0.0, "b": 0.0}}}}
        assert expected(reference=ref) == pytest.approx(0.10)
        assert expected(party="R", reference=ref) == 0

    def test_a_house_member_is_read_on_their_districts_lean(self):
        # AL-7 is D+13 while Alabama is R+15: a Democrat there holds a safe
        # seat, expected to break about 5.7%, where the state alone would
        # expect 30%.
        assert expected("AL", district=7) == pytest.approx(0.1 - 0.05 * 13 / 15)
        assert expected("AL") == pytest.approx(0.30)
        assert expected("AL", district=99) == expected("AL")  # an unknown district: the state's

    def test_an_independent_is_beside_the_party_they_caucus_with(self):
        assert expected(party="I", caucus="D") == expected()
        assert expected(party="I") is None  # neither party's line to compare with

    def test_a_reference_measured_on_another_statistic_is_not_used(self):
        """An older release's reference left on the /data volume is on
        another scale: the bundled one stands in (conftest's 10%)."""
        stale = {c: {"expected": {"D": {"a": 0.0, "b": 0.0}}} for c in ("senate", "house")}
        CONSTITUENT_REFERENCE.live_path.write_text(json.dumps(stale))
        CONSTITUENT_REFERENCE._cache = None
        assert expected() == pytest.approx(0.10)
        # Passed in, unstamped, it isn't used either.
        assert expected(reference=stale) == pytest.approx(0.10)

    def test_a_malformed_stored_entry_falls_back_instead_of_crashing(self):
        CONSTITUENT_REFERENCE.live_path.write_text(json.dumps({"senate": "x", "house": [1, 2]}))
        CONSTITUENT_REFERENCE._cache = None
        assert expected() == pytest.approx(0.10)

    def test_no_usable_reference_states_no_expectation(self):
        CONSTITUENT_REFERENCE.live_path.write_text("{}")
        CONSTITUENT_REFERENCE.bundled_path.write_text("{}")
        CONSTITUENT_REFERENCE._cache = None
        assert expected() is None

    def test_measured_references_carry_the_statistic(self):
        ref = compute_constituent_reference(
            [("D", 0.0, 0.1 + 0.01 * (i % 5), 40) for i in range(25)]
            + [("R", 0.0, 0.1 + 0.01 * (i % 5), 40) for i in range(25)]
        )
        assert ref["statistic"] == CONSTITUENT_REFERENCE_STATISTIC


class TestBreakRate:
    def test_each_party_labeled_roll_call_counts_once_unweighted(self):
        # v6.15: partyAlignmentWeight is the bill's content lean, not how
        # the roll call split; weighting by it made a content-bipartisan
        # bill (0.0, read as 1.0) outweigh a 0.01-lean one a hundredfold.
        rec = {"keyVotes": [
            {"billId": "a", "votedWithParty": False, "partyAlignmentWeight": 1.0},
            {"billId": "b", "votedWithParty": True, "partyAlignmentWeight": 0.0},
            {"billId": "c", "votedWithParty": True, "partyAlignmentWeight": 0.01},
        ], "recentVotes": []}
        assert party_break_rate(rec) == (pytest.approx(1 / 3), 3)

    def test_malformed_vote_entries_are_skipped(self):
        # A None left by a partial normalize must not crash the break rate
        # (or calculate_confidence, which counts through it).
        rec = record(10)
        rec["recentVotes"] = [None, "junk"]
        assert party_break_rate(rec) == (0.1, 100)
        assert member_figures.calculate_confidence({"votingRecord": rec})["constituentAlignment"] == "high"

    def test_each_roll_call_counts_once(self):
        rec = record(10)
        rec["recentVotes"] = [dict(v) for v in rec["keyVotes"] if not v["votedWithParty"]]
        assert party_break_rate(rec) == (0.1, 100)


class TestMeasuredReference:
    def _members(self, party, n=40, a=-2.2, b=-0.6, c=-1.2, opposed=True, votes=40):
        """Rates from a known kinked logit, with symmetric multiplicative
        noise so the fit has something to average out."""
        import math

        out = []
        for i in range(n):
            al = (i / (n - 1)) * 2 - 1 if opposed else i / (n - 1)
            rate = 1 / (1 + math.exp(-(a + b * al + c * min(al, 0.0))))
            out.append((party, al, rate * (1.02 if i % 2 else 0.98), votes))
        return out

    def test_recovers_the_chambers_kinked_expectation(self):
        ref = compute_constituent_reference(self._members("D") + self._members("R", a=-2.9))
        d, r = ref["expected"]["D"], ref["expected"]["R"]
        assert d["link"] == r["link"] == "logit"
        assert (d["a"], d["b"], d["b_opposed"]) == pytest.approx((-2.2, -0.6, -1.2), abs=0.03)
        assert r["a"] == pytest.approx(-2.9, abs=0.03)

    def test_keeps_each_partys_average_rate(self):
        # The logit fit's score equations match the fitted to the observed
        # sum, so the expectation stays on the party's own average (to the
        # stored coefficients' 5-decimal rounding).
        members = self._members("D") + self._members("R", a=-2.9)
        ref = compute_constituent_reference(members)
        for party in ("D", "R"):
            rows = [(al, br) for p, al, br, _ in members if p == party]
            fitted = sum(_expected_break_rate(ref["expected"][party], al) for al, _ in rows)
            assert fitted == pytest.approx(sum(br for _, br in rows), rel=1e-4)

    def test_never_predicts_zero(self):
        # The line it replaced gave the safest seats 0%, where no residual
        # can be read.
        members = [(p, al, max(0.0, 0.08 - 0.1 * al) + 0.001 * (i % 3), 40)
                   for p in ("D", "R") for i, al in enumerate(x / 20 for x in range(-20, 21))]
        ref = compute_constituent_reference(members)
        assert _expected_break_rate(ref["expected"]["D"], 1.0) > 0

    # The 118th Senate's Democrats with 20+ party-unity votes (Voteview):
    # party-signed seat alignment and break rate, rounded to 4 places.
    _SENATE_118_D = list(zip(
        [-0.1407, -0.1407, 0.8427, 0.8427, 0.8427, 0.3114, 0.3114, 0.5285, 0.5285, 0.4906, 0.4906, -0.1432, -0.1432, 0.851, 0.851, 0.4261, 0.4261, 0.1602, 0.9841, 0.9841, 0.9898, 0.9898, -0.057, -0.057, 0.0914, 0.0914, -0.711, -0.0697, -0.0697, 0.0987, 0.0987, 0.3869, 0.3869, 0.3869, 0.2167, 0.2167, 0.6299, 0.6299, -0.423, 0.4026, 0.4026, -0.1119, -0.1119, 0.5554, 0.5554, 1.0, 1.0, 0.1924, 0.1924, 0.5105, 0.5105, -1.0, -1.0, -0.1299],
        [0.0116, 0.0865, 0.0059, 0.0033, 0.0102, 0.0075, 0.0115, 0.0019, 0.0, 0.0075, 0.0019, 0.0076, 0.0, 0.0037, 0.0019, 0.002, 0.0, 0.019, 0.0019, 0.0, 0.0077, 0.0056, 0.0113, 0.0038, 0.0076, 0.0, 0.0527, 0.0281, 0.0056, 0.0078, 0.0094, 0.0211, 0.0039, 0.0, 0.0019, 0.0038, 0.0225, 0.0019, 0.0246, 0.0057, 0.0116, 0.0096, 0.012, 0.0019, 0.0, 0.0019, 0.0417, 0.0038, 0.0056, 0.0, 0.0019, 0.2288, 0.1266, 0.0094],
    ))

    def test_fit_converges_where_plain_reweighting_diverged(self):
        # Plain iteratively reweighted least squares overshot to coefficients
        # in the billions on this chamber (and then overflowed exp()); the
        # step-halving Newton fit lands on the convex objective's minimum.
        import numpy as np
        from scipy.optimize import minimize

        al = np.array([a for a, _ in self._SENATE_118_D])
        br = np.array([b for _, b in self._SENATE_118_D])
        X = np.column_stack([np.ones_like(al), al, np.minimum(al, 0.0)])
        beta = _fractional_logit(X, br)

        def loss(b):
            return float(np.sum(np.logaddexp(0.0, X @ b) - br * (X @ b)))

        best = minimize(loss, np.zeros(3), method="BFGS")
        assert np.all(np.abs(beta) < 50)
        assert loss(beta) <= best.fun + 1e-8


    def test_separable_opposed_seats_fall_back_to_one_slope(self):
        # Every opposed-seat member at zero breaks (common early in a
        # Congress): the kink has no finite coefficient. The fit drops the
        # kink instead of running it off to a step at the swing seat.
        members = [("D", al, 0.0 if al < 0 else 0.05 + 0.01 * (i % 3), 40)
                   for i, al in enumerate(x / 12 for x in range(-12, 13))]
        members += self._members("R", a=-2.9)
        ref = compute_constituent_reference(members)
        d = ref["expected"]["D"]
        assert d["b_opposed"] == 0.0 and abs(d["a"]) < 50 and abs(d["b"]) < 50

    def test_no_finite_fit_means_no_reference(self):
        # One member breaks, at the edge of the lean; everyone else never
        # does. No slope, kinked or not, is finite: fall back rather than
        # extrapolate toward a 100% expectation.
        members = [("D", al, 0.0, 40) for al in (x / 12 for x in range(-12, 12))] + [("D", 1.0, 0.2, 40)]
        members += self._members("R", a=-2.9)
        assert compute_constituent_reference(members) is None

    def test_no_bend_without_opposed_seats(self):
        ref = compute_constituent_reference(self._members("D", opposed=False) + self._members("R"))
        assert ref["expected"]["D"]["b_opposed"] == 0.0
        assert ref["expected"]["D"]["kink"] == {"opposed": 0, "kept": False, "loo_gain": None, "loo_se": None}

    @staticmethod
    def _chamber(party, n, opposed, kink, seed, a=-2.4, b=-1.2, votes=300):
        """A synthetic party: `opposed` of `n` members in seats leaning to the
        other party, break rates drawn as binomial counts over `votes` from a
        logit with opposed-seat slope change `kink` (0 for none). Seeded, so
        the population is the same every run."""
        import numpy as np

        rng = np.random.default_rng(seed)
        al = np.concatenate([-rng.uniform(0.02, 0.8, opposed), rng.uniform(0.02, 1.0, n - opposed)])
        p = 1 / (1 + np.exp(-(a + b * al + kink * np.minimum(al, 0.0))))
        return [(party, float(x), float(k) / votes, votes) for x, k in zip(al, rng.binomial(votes, p))]

    def test_keeps_a_kink_the_held_out_fit_supports(self):
        # 108th-House-like: 29 opposed seats whose members break far more
        # than the aligned-seat slope predicts (the research note's measured
        # 25.5% in strongly opposed seats).
        ref = compute_constituent_reference(
            self._chamber("D", 220, 29, -3.0, seed=1) + self._chamber("R", 220, 0, 0.0, seed=2))
        d = ref["expected"]["D"]
        assert d["kink"]["kept"] and d["kink"]["opposed"] == 29
        assert d["kink"]["loo_gain"] > d["kink"]["loo_se"]
        assert d["b_opposed"] == pytest.approx(-3.0, abs=1.0)

    def test_drops_a_kink_the_held_out_fit_does_not_support(self):
        # 119th-House-like: seven opposed seats, no real change of slope at
        # the swing seat. Seven points are enough to fit a kink, not to
        # predict with one.
        ref = compute_constituent_reference(
            self._chamber("D", 212, 7, 0.0, seed=3) + self._chamber("R", 219, 3, 0.0, seed=4))
        for party in ("D", "R"):
            fit = ref["expected"][party]
            assert not fit["kink"]["kept"] and fit["b_opposed"] == 0.0
            assert fit["kink"]["loo_gain"] <= fit["kink"]["loo_se"]

    def test_the_kink_decision_is_deterministic(self):
        members = self._chamber("D", 120, 12, -1.5, seed=5) + self._chamber("R", 120, 4, 0.0, seed=6)
        assert compute_constituent_reference(members) == compute_constituent_reference(list(members))

    def test_presidential_support_chooses_its_kink_the_same_way(self):
        from app.pipeline.analyze.presidential_support import fit_expectation

        rows = [(p, al, round(rate * votes), votes)
                for p, al, rate, votes in self._chamber("D", 212, 7, 0.0, seed=3) + self._chamber("R", 219, 3, 0.0, seed=4)]
        fits = fit_expectation(rows)
        assert fits["D"]["kink"]["opposed"] == 7 and not fits["D"]["kink"]["kept"]
        assert fits["D"]["b_opposed"] == 0.0

    def test_both_parties_or_neither(self):
        assert compute_constituent_reference(self._members("D") + self._members("R", n=10)) is None

    def test_a_party_that_never_breaks_has_no_expectation(self):
        members = self._members("D") + [("R", 0.5, 0.0, 40) for _ in range(30)]
        assert compute_constituent_reference(members) is None


    def test_inputs_are_the_rates_worth_fitting(self):
        members = [
            {"state": "SW", "party": "D", "votingRecord": record(20)},
            {"state": "DS", "party": "I", "votingRecord": {**record(10), "effectiveParty": "D"}},
            {"state": "SW", "party": "I", "votingRecord": record(10)},  # no caucus: excluded
            {"state": "SW", "party": "R", "votingRecord": record(1, total=2)},  # too few votes
            # Thin: it has a rate, and is kept out of the fit everyone else
            # is compared with.
            {"state": "SW", "party": "R", "votingRecord": record(5, total=10)},
        ]
        assert constituent_reference_inputs(members) == [("D", 0.0, 0.2, 100), ("D", 1.0, 0.1, 100)]

    def test_pipeline_persists_this_runs_reference(self):
        from app.pipeline.live_references import live_constituent_reference

        members = [{"state": "SW", "party": p, "votingRecord": record(10 + i % 5)}
                   for p in ("D", "R") for i in range(25)]
        merged = live_constituent_reference("house", members)
        assert merged["house"]["n"] == 50
        assert CONSTITUENT_REFERENCE.load()["house"]["n"] == 50
        assert "computed_at" not in merged["senate"]  # untouched

    def test_too_few_members_keeps_the_last_reference(self):
        from app.pipeline.live_references import live_constituent_reference

        merged = live_constituent_reference("senate", [{"state": "SW", "party": "D", "votingRecord": record(10)}])
        assert merged == CONSTITUENT_REFERENCE.load()


class TestPositionMeasure:
    def _rows(self, with_np=True):
        return [
            {"bioguide_id": f"B{i}", "nominate_dim1": "0.3", "nokken_poole_dim1": "0.5" if with_np else "",
             "party_code": "200", "state_abbrev": "SW", "district_code": "0"}
            for i in range(10)
        ]

    def test_prefers_congress_specific_nokken_poole(self):
        assert _position_column(self._rows()) == ("nokken_poole_dim1", "Nokken-Poole")

    def test_whole_chamber_falls_back_when_unpublished(self):
        rows = self._rows()
        for r in rows[:2]:
            r["nokken_poole_dim1"] = ""
        assert _position_column(rows) == ("nominate_dim1", "DW-NOMINATE")
        assert _position_column(self._rows(with_np=False))[0] == "nominate_dim1"

    def test_build_records_the_measure_and_uses_its_values(self):
        data, _ = build_chamber_ideal_points(self._rows(), "senate", {"SW": 0}, {}, reliability={})
        assert data["measure"] == "Nokken-Poole"
        assert set(data["members"].values()) == {0.5}


class TestIndependentsInTheBreakdown:
    """The API rebuilds a member from the database; it used to set
    effectiveParty to None, so an Independent's figures read as belonging to
    no party while the run's used their caucus."""

    def test_validator_keeps_the_caucus(self):
        from app.pipeline.assemble.validator import validate_senator

        s = validate_senator({"id": "x", "name": "N", "state": "VT", "party": "I",
                              "votingRecord": {"effectiveParty": "D"}})
        assert s["votingRecord"]["effectiveParty"] == "D"

    def test_breakdown_entity_reads_the_stored_caucus(self, db_session):
        from app.models import Senator
        from app.services._scorecard_common import member_from_rows

        db_session.add(Senator(id="s1", name="N", state="VT", party="I", caucus_party="D"))
        db_session.commit()
        entity = member_from_rows(db_session.get(Senator, "s1"))
        assert entity["votingRecord"]["effectiveParty"] == "D"


def test_votes_without_an_identity_are_not_collapsed():
    from app.pipeline.transform.normalize_votes import dedupe_votes

    votes = [{"votedWithParty": True}, {"votedWithParty": False}, {"billId": "a"}, {"billId": "a"}]
    assert len(dedupe_votes(votes)) == 3


def test_the_bundled_prior_is_stamped_with_the_current_statistic():
    # The loader skips a chamber entry measured on another statistic. v6.20
    # changed the statistic without restamping this file, so a deployment
    # before its first run had no expected break rate at all.
    bundled = json.loads(
        (pathlib.Path(__file__).resolve().parent.parent / "app" / "data" / "constituent_reference.json").read_text()
    )
    for chamber in ("senate", "house"):
        assert bundled[chamber]["statistic"] == CONSTITUENT_REFERENCE_STATISTIC, chamber
