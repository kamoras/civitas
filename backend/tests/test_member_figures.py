"""The figures on a member's page (member_figures): shares, counts and rates
from the member's own record, each beside what is expected for the seat.
No score, weight or rank comes out of any of it."""

import json
import math

from app.api.senators import get_config
from app.config_definitions import BillStage
from app.pipeline.analyze.member_figures import (
    LES_BILLS_STATUS,
    _les_bill_stage,
    calculate_confidence,
    confidence_vote_grades,
    member_figures,
    small_donor_baseline_fit,
    small_donor_expected,
)
from app.pipeline.transform.normalize_finance import normalize_finance

FUNDING = {
    "totalRaised": 1_200_000, "totalContributions": 1_000_000, "totalFromPACs": 300_000, "smallDonorPercentage": 17,
}


def _facts(dimension: str, **member) -> dict | None:
    member = {"state": "CA", "party": "D", "yearsInOffice": 6, **member}
    return member_figures(member)[dimension].get("facts")


def _bills(*rows) -> list[dict]:
    return [{"billType": kind, "congress": 119, "stage": stage, "isLaw": stage == "ENACTED"} for kind, stage in rows]


def test_only_figures_come_out():
    """Each dimension is its facts and nothing else: no score, weight,
    component or rank anywhere in what a run stores."""
    breakdown = member_figures({"state": "CA", "party": "D", "district": 2, "funding": FUNDING})
    assert set(breakdown) == {"fundingIndependence", "constituentAlignment", "legislativeEffectiveness"}
    for part in breakdown.values():
        assert set(part) <= {"facts"}


class TestFunding:
    def test_shares_are_of_contributions(self):
        facts = _facts("fundingIndependence", funding=FUNDING, district=2)
        assert facts["contributions"] == 1_000_000
        assert facts["pacShare"] == 0.3
        assert facts["smallDonorShare"] == 0.17
        assert facts["smallDonorComparison"] == "house-median"
        assert _facts("fundingIndependence", funding=FUNDING)["smallDonorComparison"] == "state-size"

    def test_no_contributions_on_file_is_no_figure(self):
        assert _facts("fundingIndependence", funding={"totalRaised": 0}) is None

    def test_a_small_state_is_expected_to_raise_less_in_small_gifts(self):
        assert small_donor_expected("WY", None) < small_donor_expected("CA", None)

    def test_an_unknown_state_is_expected_to_raise_the_national_mean(self):
        assert small_donor_expected("XX", None) == small_donor_expected("", None)

    def test_a_house_member_is_beside_the_house_median_whatever_the_state(self, pinned_funding_reference):
        median = pinned_funding_reference["house"]["small_donor_median"]
        for state in ("WY", "CA"):
            facts = _facts("fundingIndependence", funding=FUNDING, state=state, district=1)
            assert facts["smallDonorExpectedShare"] == round(median / 100, 4)

    def test_an_unmeasured_expectation_is_none_not_zero(self, monkeypatch):
        from app.pipeline.analyze import member_figures as mf

        monkeypatch.setattr(mf.FUNDING_REFERENCE, "load", lambda: {})
        assert _facts("fundingIndependence", funding=FUNDING, district=1)["smallDonorExpectedShare"] is None

    def test_a_campaign_that_itemizes_every_gift_has_no_measured_small_donor_share(self):
        """$0 unitemized with real contributions: the small donors are among
        the itemized, so the share is unknown, not 0% (2026-10-08: 26 House
        members raising over $500K read 0%)."""
        row = {"candidate_election_year": 2024, "receipts": 900_000, "contributions": 900_000,
               "individual_unitemized_contributions": 0, "individual_itemized_contributions": 800_000}
        f = normalize_finance(None, [row], [], [])
        assert f["smallDonorPercentage"] is None
        facts = _facts("fundingIndependence", funding={**f, "totalFromPACs": 90_000}, state="TX", district=3)
        assert facts["smallDonorShare"] is None and facts["smallDonorExpectedShare"] is None


class TestSenateSmallDonorBaselineIsMeasured:
    """v6.24: the Senate's small-donor baseline is fitted each run over the
    senators in the run, never a frozen fit."""

    def test_fit_recovers_a_known_line(self):
        # 40 senators on 10 + 5*ln(pop): each of 20 states' pair sits 2
        # above and 2 below the line, so the residuals spread and cancel.
        pops = [0.6 + 0.9 * k for k in range(20)]
        pairs = [(pop, 10 + 5 * math.log(pop) + d) for pop in pops for d in (2, -2)]
        fit = small_donor_baseline_fit(pairs)
        assert round(fit["A"], 4) == 10.0 and round(fit["B"], 4) == 5.0
        assert fit["n"] == 40 and set(fit) == {"A", "B", "n", "national_mean_pct", "min_expected_pct", "max_expected_pct"}
        assert fit["min_expected_pct"] < fit["max_expected_pct"]

    def test_too_few_senators_keep_the_last_fit(self):
        assert small_donor_baseline_fit([(1.0, 20.0)] * 5) is None

    def test_the_senate_reference_carries_the_fit_and_the_expected_share_uses_it(self, monkeypatch):
        from app.pipeline.analyze import member_figures as sc

        monkeypatch.setattr(sc, "_state_population", lambda: {f"S{i}": 0.5 + i for i in range(40)})
        fundings = [
            {"totalContributions": 1_000_000, "totalFromPACs": 100_000, "smallDonorPercentage": 30.0}
            for _ in range(40)
        ]
        # Everyone at 30% but for a spread: the fit centres on the Senate.
        for i, f in enumerate(fundings):
            f["smallDonorPercentage"] = 30.0 + (3 if i % 2 else -3)
        ref = sc.compute_funding_reference(fundings, [f"S{i}" for i in range(40)])
        fit = ref["small_donor_fit"]
        assert round(fit["national_mean_pct"], 1) == 30.0
        # A senator exactly at what the run's fit expects for their state
        # reads as expected, whatever the bundled file says.
        expected = sc._state_small_donor_baseline("S5", fit)
        facts = sc.member_figures({
            "state": "S5", "party": "D", "fundingReference": {"senate": ref},
            "funding": {"totalContributions": 1_000_000, "totalFromPACs": 100_000, "smallDonorPercentage": expected},
        })["fundingIndependence"]["facts"]
        assert facts["smallDonorShare"] == facts["smallDonorExpectedShare"] == round(expected / 100, 4)

    def test_the_house_reference_has_no_state_fit(self):
        from app.pipeline.analyze import member_figures as sc

        fundings = [{"totalContributions": 1_000_000, "totalFromPACs": 100_000, "smallDonorPercentage": 20.0 + i % 5}
                    for i in range(40)]
        assert "small_donor_fit" not in sc.compute_funding_reference(fundings)


class TestVotes:
    def test_the_breaks_are_counted(self):
        votes = [{"votedWithParty": True} for _ in range(18)] + [{"votedWithParty": False} for _ in range(2)]
        facts = _facts("constituentAlignment", votingRecord={"keyVotes": votes})
        assert facts["party"] == "D"
        assert facts["partyVotes"] == 20 and facts["breaks"] == 2
        assert facts["breakRate"] == 0.1

    def test_too_few_votes_have_no_rate(self):
        facts = _facts("constituentAlignment", votingRecord={"keyVotes": [{"votedWithParty": False}]})
        assert facts["breakRate"] is None and facts["breaks"] is None

    def test_the_expected_rate_follows_the_seat(self):
        """conftest's reference: 10% in a swing seat, less in a safe one,
        more in one that leans the other way."""
        votes = {"keyVotes": [{"votedWithParty": True}] * 30}

        def expected(state):
            return _facts("constituentAlignment", votingRecord=votes, state=state)["expectedBreakRate"]

        assert expected("MA") < 0.10 < expected("WY")


class TestBills:
    def test_bills_are_counted_by_furthest_stage(self):
        facts = _facts("legislativeEffectiveness", sponsoredBills=_bills(
            ("s", "REFERRED"), ("s", "IN_COMMITTEE"), ("s", "REPORTED"), ("s", "IN_OTHER_CHAMBER"),
            ("s", "ENACTED"), ("s", "ENACTED"),
        ))
        assert facts["billsByStage"] == [1, 1, 1, 1, 2]
        assert facts["bills"] == 6 and facts["resolutions"] == 0

    def test_a_resolution_is_not_a_bill_that_passed(self):
        """A simple resolution the chamber agreed to (electing a member to a
        committee) is counted apart from the bills."""
        facts = _facts("legislativeEffectiveness", sponsoredBills=_bills(
            ("hr", "REFERRED"), ("hr", "PASSED_CHAMBER"), ("hres", "PASSED_CHAMBER"), ("hconres", "REFERRED"),
        ))
        assert facts["billsByStage"] == [1, 0, 0, 1, 0]
        assert facts["bills"] == 2 and facts["resolutions"] == 2

    def test_bills_that_could_not_be_read_are_not_counted_as_none(self):
        """A confirmed zero is a figure; a failed read is not one."""
        assert _facts("legislativeEffectiveness", sponsoredBills=[])["bills"] == 0
        facts = _facts("legislativeEffectiveness", sponsoredBills=None, sponsoredBillsUnavailable=True)
        assert "bills" not in (facts or {})

    def test_config_names_the_bill_types_counted_as_bills(self):
        """The page lists its furthest-along bills from the same types the
        stage counts read (served, not typed into the frontend)."""
        assert json.loads(get_config().body)["substantiveBillTypes"] == ["HJRES", "HR", "S", "SJRES"]

    def test_les_bill_stage_from_keywords(self):
        """Direct unit test of the stage-inference fallback used when a
        bill's real `stage` classification is unset (the common case
        today — stage is a brand-new field with no historical backfill
        yet). Committee/chamber milestones map to their real V&W stage;
        calendar placement doesn't (Senate Rule XIV places bills on the
        calendar without committee action, so "Placed on calendar"
        signals nothing about advancement)."""
        s = "s"
        assert _les_bill_stage({"latestAction": "Introduced", "billType": s}) == 1
        assert _les_bill_stage({"latestAction": "Placed on calendar", "billType": s}) == 1
        assert _les_bill_stage({"latestAction": "Ordered to be reported", "billType": s}) == 2
        assert _les_bill_stage({"latestAction": "Passed Senate", "billType": s}) == 4
        assert _les_bill_stage({"latestAction": "Agreed to", "billType": s}) == 4
        # A chamber declining the bill is not passage.
        assert _les_bill_stage({"latestAction": "Motion to proceed to consideration of measure not agreed to in Senate", "billType": s}) == 1
        assert _les_bill_stage({"latestAction": "On motion to suspend the rules and pass the bill Failed by the Yeas and Nays", "billType": s}) == 1
        assert _les_bill_stage({"latestAction": "Anything", "billType": s, "isLaw": True}) == 5
        # Real `stage` classification always wins over the text fallback.
        assert _les_bill_stage({"stage": "IN_COMMITTEE", "latestAction": "Introduced"}) == 2
        assert _les_bill_stage({"stage": "REPORTED", "latestAction": "Introduced"}) == 3
        assert _les_bill_stage({"stage": "ENACTED", "latestAction": "Introduced"}) == 5

    def test_les_bill_stage_covers_every_stage_string(self):
        """Every BillStage the max-over-history classifier can now store
        must map to a rank — including IN_OTHER_CHAMBER / TO_PRESIDENT /
        VETOED, which the 2026-07 max-over-history change made reachable
        for the first time. A typo or reorder in _LES_STAGE_ORDER that
        pushed, say, VETOED below committee would silently miscount every vetoed/cross-chamber bill, and no prior test
        exercised these three. The text fallback is disabled here (a real
        `stage` is always present) so this pins the table, not the keywords."""
        expected = {
            BillStage.INTRODUCED.value: 1,
            BillStage.REFERRED.value: 1,
            BillStage.IN_COMMITTEE.value: 2,
            BillStage.REPORTED.value: 3,
            BillStage.ON_FLOOR.value: 3,
            BillStage.PASSED_CHAMBER.value: 4,
            BillStage.IN_OTHER_CHAMBER.value: 4,
            BillStage.PASSED_BOTH.value: 4,
            BillStage.TO_PRESIDENT.value: 4,
            BillStage.ENACTED.value: 5,
            BillStage.VETOED.value: 4,
        }
        # Guard against a stage being added to the enum without a rank here.
        assert {s.value for s in BillStage} == set(expected)
        for stage_value, rank in expected.items():
            assert _les_bill_stage({"stage": stage_value}) == rank, stage_value


class TestCalculateConfidence:
    """Confidence derives ONLY from data volume — identical rules for
    every member; who they are and what their figures say play no part."""

    def test_empty_data_is_low_everywhere(self):
        conf = calculate_confidence({"party": "D"})
        assert conf.pop(LES_BILLS_STATUS).startswith("fetched:")
        assert set(conf.values()) == {"low"}

    def test_rich_data_is_high_everywhere(self):
        senator = {
            "funding": {
                "totalRaised": 5_000_000,
                "topDonors": [{"name": f"d{i}"} for i in range(12)],
                "industryBreakdown": [{"industry": f"i{i}"} for i in range(7)],
            },
            "votingRecord": {
                "keyVotes": [
                    {"votedWithParty": bool(i % 2)} for i in range(100)
                ],
                "recentVotes": [],
            },
            "sponsoredBills": [{"title": f"b{i}"} for i in range(15)],
        }
        conf = calculate_confidence(senator)
        assert conf.pop(LES_BILLS_STATUS).startswith("fetched:")
        assert set(conf.values()) == {"high"}

    def test_unlabeled_votes_do_not_count(self):
        """Votes without a party label carry no alignment signal."""
        senator = {
            "votingRecord": {
                "keyVotes": [{"votedWithParty": None} for _ in range(100)],
                "recentVotes": [],
            },
        }
        assert calculate_confidence(senator)["constituentAlignment"] == "low"

    def test_vote_grade_follows_the_chambers_measured_reliability(self, monkeypatch):
        from app.pipeline.analyze import member_figures as sc

        grades = {"chambers": {"senate": {"partial": 30, "full": 50}, "house": {"partial": 15, "full": 30}}}
        monkeypatch.setattr(sc.data_refresh, "read", lambda name: grades)

        def member(n, district=None):
            votes = [{"billId": f"b{i}", "votedWithParty": True} for i in range(n)]
            return {"district": district, "votingRecord": {"keyVotes": votes, "recentVotes": []}}

        assert sc.calculate_confidence(member(35))["constituentAlignment"] == "medium"
        assert sc.calculate_confidence(member(35, district=4))["constituentAlignment"] == "high"
        assert sc.calculate_confidence(member(20, district=4))["constituentAlignment"] == "medium"
        assert sc.calculate_confidence(member(14, district=4))["constituentAlignment"] == "low"

    def test_the_bundled_vote_grades_are_ordered_for_both_chambers(self):
        for chamber in ("senate", "house"):
            partial, full = confidence_vote_grades(chamber)
            assert 0 < partial <= full
