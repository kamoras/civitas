"""Normalize FEC financial data into the Senator funding shape.

Donor type and industry classification are handled by the AI classifier
pipeline (donor_classifier_ai.py) using FEC metadata, sentence-transformer
embeddings, and a kNN learning store. This module focuses purely on
normalizing the financial data structure — it does NOT re-derive donor
types from hardcoded patterns.

When the AI classifier has a result, it's used directly. For entities
not in the AI results (edge cases), it falls back to the embedding-based
industry classifier.
"""

import logging
import re
from difflib import SequenceMatcher

from app.name_casing import clean_name as _clean_donor_name
from app.pipeline.fetch.fec import (
    committee_id_of,
    committee_industry,
    is_joint_fundraiser,
    is_political_committee,
    financials_election_year,
    select_recent_elections,
)
from app.pipeline.transform.candidate_names import is_candidate_self_donor
from app.pipeline.transform.industry_classifier import classify_with_learning, primed_industry_lookups
from app.pipeline.transform.occupation_industry import industry_of_occupation
from app.pipeline.analyze.donor_classifier_ai import (
    classify_donor_type_semantic,
    classify_employer_skips_batch,
    classify_transfer_memos_batch,
    is_skip_entity,
    skip_entities_batch,
)
from app.pipeline.analyze.nn_classifier import UNDETERMINED_DONOR_TYPE

logger = logging.getLogger(__name__)


def _is_contribution_row(receipt: dict) -> bool:
    """True when a Schedule A row is an actual third-party contribution.

    Schedule A on candidate filings (Form 3) itemizes every receipt, not
    just donations. Only line 11 is contributions (11AI individuals, 11B
    party committees, 11C other committees, 11D the candidate). The rest
    is structurally not donor money and was polluting top-donor lists
    fleet-wide (2026-07 audit): line 12 transfers from joint-fundraising
    committees ($768M cached), 13A/13B loans ($219M — banks that lent to
    campaigns listed as "donors"), 14 offsets to operating expenditures
    ($33M — media-buy refunds, e.g. a vendor as a senator's top donor),
    15 other receipts ($73M — bank interest), and 17A conduit totals
    (WinRed aggregates whose underlying gifts are already itemized on
    11AI). Rows without a line_number are kept — the memo-text and
    donor-type classifiers still screen those.
    """
    line = receipt.get("line_number")
    if line is None or line == "":
        return True
    return str(line).startswith("11")


# The FEC's itemized totals write a missing employer as the text "NULL" —
# a data-format convention for an absent value, like "SELF-EMPLOYED" is
# one for a status, not something to classify. Read as a name, it was a
# top donor on 354 of the members' live scorecards (2026-10-03, usually
# rank 1, median $25,400), typed Org/Employees: "Null" listed above every
# real organization that gave. Its four letters also pass the employer
# skip classifier's three-character floor.
MISSING_VALUE_TEXT = frozenset({"NULL"})


def _employer_values_not_organizations(
    employers: list[dict], occupations: list[dict] | None,
) -> set[str]:
    """Employer-field values (upper-cased) that name no organization: the
    missing-value text, and any value the same committee's donors wrote
    as their OCCUPATION at least as often, by dollars, as their employer
    ("OWNER", "PRESIDENT", "ATTORNEY", "HOUSEWIFE": a job, entered in the
    wrong box). That is the FEC's own two fields testifying, not a word
    list: a real organization is an employer far more than an occupation.
    The embedding classifier can't make this call: measured on the
    17,812 live donor names (2026-10-03), the best occupation-vs-
    organization prototype pair reached AUC 0.94, and catching half of 42
    occupation values would have dropped 279 real organizations."""
    as_employer: dict[str, float] = {}
    for r in employers:
        name = (r.get("employer") or "").upper().strip()
        if name:
            as_employer[name] = as_employer.get(name, 0.0) + (r.get("total") or 0)
    as_occupation: dict[str, float] = {}
    for r in occupations or []:
        name = (r.get("occupation") or "").upper().strip()
        if name:
            as_occupation[name] = as_occupation.get(name, 0.0) + (r.get("total") or 0)
    return {
        name for name, dollars in as_employer.items()
        if name in MISSING_VALUE_TEXT or as_occupation.get(name, 0.0) >= dollars > 0
    }


def _is_candidate_line(receipt: dict) -> bool:
    """Line 11D — contributions from the candidate themselves."""
    return str(receipt.get("line_number") or "") == "11D"


def summarize_election_totals(recent_cycles: list[dict]) -> dict:
    """Dollar totals for one election window (select_recent_elections'
    rows), shared by the pipeline and scripts/rescore.py so the two can't
    compute funding differently.

    `total_raised` is FEC's `receipts` — the headline figure, shown as
    "raised". It also contains money that isn't a contribution to this
    candidate: transfers in from joint fundraising committees and other
    authorized committees, bank loans, refunds and offsets. Shares (PAC %,
    small-donor %) are computed over `total_contributions` instead: FEC's
    `contributions` (individuals + PACs + party committees + the
    candidate's own contributions) plus loans the candidate made to their
    own campaign — money from contributors or from the candidate. Using
    receipts understated PAC dependency for exactly the members who raise
    most heavily through joint fundraising committees (typically party
    leaders): the transfer dollars sat in the denominator while their PAC
    content was invisible. JFC transfers are excluded from both sides —
    FEC totals don't break them down by source, so the shares describe
    money the campaign received directly. Falls back to receipts when a
    cached row predates the `contributions` field.

    Every sum floors at 0: FEC's per-cycle totals can be genuinely negative
    (a just-opened next-cycle committee with more refunds than receipts —
    2026-07 audit), and "negative dollars raised" is never meaningful.
    """
    def total(field: str) -> float:
        return max(0.0, sum(c.get(field, 0) or 0 for c in recent_cycles))

    total_raised = total("receipts")
    contributions = total("contributions") + total("loans_made_by_candidate")
    return {
        "total_raised": total_raised,
        "total_contributions": contributions if contributions > 0 else total_raised,
        "total_from_pacs": total("other_political_committee_contributions"),
        "total_from_committees": total("other_political_committee_contributions")
        + total("political_party_committee_contributions"),
        "small_individual": total("individual_unitemized_contributions"),
        # The candidate's own money in the base: loans made by the candidate
        # and the candidate's own contributions.
        "candidate_funds": total("loans_made_by_candidate") + total("candidate_contribution"),
        "large_individual": total("individual_itemized_contributions"),
    }


def normalize_finance(
    candidate: dict | None,
    financials: list[dict],
    individual_receipts: list[dict],
    pac_receipts: list[dict],
    ai_classifications: dict[str, dict] | None = None,
    db_session=None,
    committee_meta_map: dict[str, dict] | None = None,
    detail: dict | None = None,
) -> dict:
    """Normalize FEC financial data into the Senator funding shape.

    Args:
        candidate: FEC candidate record.
        financials: FEC financial totals (by cycle).
        individual_receipts: Individual contribution receipts (Schedule A, is_individual=true).
        pac_receipts: PAC/committee contribution receipts (Schedule A, is_individual=false).
        ai_classifications: Optional AI classifications for donors (type + industry).
        committee_meta_map: Optional contributor_id -> the FEC committee
            master's {"type", "designation", "connectedOrg"} (see
            fec.resolve_committee_meta). The type is reported on the donor
            (not scored). A committee the FEC registers as a
            party, candidate, joint-fundraising or leadership committee is
            political money (industry POLITICAL) whatever its name reads
            like, and a PAC's connected organization names who sponsors it.
        detail: the complete contribution detail (fetch_contribution_detail):
            {"pacs": {committee_id: dollars} from the FEC's bulk file,
            "committees": the committee master for those ids, "occupations"
            and "employers": the FEC's itemized totals}. Each part that is
            None (its source couldn't be read) falls back to the sampled
            receipts above, which cover a sliver of a large campaign.

    Returns:
        Normalized funding object matching Senator.funding type.
    """
    # Sum across the candidate's most recent election only (their current
    # mandate's campaign) — see select_recent_elections for rationale and
    # why raw [:2] double-counted.
    # office bounds how stale a "completed election" may be — see
    # select_recent_elections. The FEC candidate record carries it.
    recent_cycles = select_recent_elections(
        financials, office=(candidate or {}).get("office"))
    totals = summarize_election_totals(recent_cycles)
    total_raised = totals["total_raised"]
    contribution_base = totals["total_contributions"]
    total_from_pacs = totals["total_from_pacs"]
    small_individual = totals["small_individual"]
    large_individual = totals["large_individual"]
    # None, not 0, when the filings report no unitemized money at all: the
    # campaign itemizes every gift, so its small donors are among the
    # itemized and the share can't be read from the totals (2026-10-08: 26
    # House members raising over $500K, and one senator in every cycle,
    # read 0%). The scores leave the part out rather than count it as 0.
    if contribution_base <= 0:
        small_donor_percentage = 0
    elif small_individual <= 0:
        small_donor_percentage = None
    else:
        # Two decimals, not a whole percent: a share under 0.5% rounded
        # here was stored as 0 and shown as "0%" of the money, a false
        # claim the display rule (score_display.shown_share) exists to stop.
        small_donor_percentage = round((small_individual / contribution_base) * 100, 2)

    # Build top donors: PACs first, then employer-grouped individuals
    candidate_name = (candidate or {}).get("name", "")
    detail = detail or {}
    committees = detail.get("committees") or {}
    # One batch encode for the names the industry classifier would otherwise
    # encode one at a time, in both passes below.
    with primed_industry_lookups(
        [committee_donor_name(committees.get(cid), cid) for cid in detail.get("pacs") or {}]
        + [(r.get("employer") or "").upper().strip() for r in detail.get("employers") or []],
        db_session,
    ):
        top_donors = build_top_donors(
            pac_receipts,
            individual_receipts,
            candidate_name,
            ai_classifications=ai_classifications,
            db_session=db_session,
            committee_meta_map=committee_meta_map,
            detail=detail,
        )

        # Build industry breakdown: individuals get explicit buckets, PACs get industry-classified
        industry_breakdown = _build_industry_breakdown(
            pac_receipts=pac_receipts,
            individual_receipts=individual_receipts,
            small_individual_total=small_individual,
            large_individual_total=large_individual,
            contribution_base=contribution_base,
            ai_classifications=ai_classifications,
            db_session=db_session,
            candidate_name=candidate_name,
            committee_meta_map=committee_meta_map,
            detail=detail,
            committee_total=totals["total_from_committees"],
            candidate_funds=totals["candidate_funds"],
        )

    computed_pac_total = sum(
        d["total"] for d in top_donors
        if d.get("type") in ("PAC", "SuperPAC", "Party/Ideological")
    )

    # The FEC's cycle totals (other_political_committee_contributions,
    # Schedule A) are the authoritative PAC figure. The classifier-derived
    # sum systematically undercounts when committee donors are typed as
    # Org/Employees — the 2026-06 audit found $34.8K recorded vs millions
    # actual for senior senators, which then scored as funding independence.
    # Use the classifier sum only when the FEC total is missing.
    if total_from_pacs > 0:
        final_pac_total = min(total_from_pacs, contribution_base)
    else:
        final_pac_total = min(computed_pac_total, contribution_base)

    return {
        "totalRaised": round(total_raised),
        "totalContributions": round(contribution_base),
        # The election the window holds, for the page to name.
        "electionYear": financials_election_year(recent_cycles[0]) if recent_cycles else None,
        "totalFromPACs": round(final_pac_total),
        "smallDonorPercentage": small_donor_percentage,
        "topDonors": top_donors,
        "industryBreakdown": industry_breakdown,
    }


def committee_donor_name(meta: dict | None, committee_id: str) -> str:
    """How a giving committee is listed and classified: its sponsor when it
    is an organization's fund (the industry is the sponsor's, and the
    lobbying registry lists the sponsor), otherwise its own name."""
    meta = meta or {}
    return meta.get("connectedOrg") or meta.get("name") or committee_id


# The donor types a committee can have.
_COMMITTEE_TYPES = ("PAC", "SuperPAC", "Party/Ideological")


def committee_donor_type(meta: dict | None) -> str:
    """A giving committee's donor type from its FEC registration (tier 1): a
    party, candidate, joint-fundraising or leadership committee is
    political, any other committee a PAC. Every giver in the bulk file is a
    committee, so no name is read to decide it."""
    return "Party/Ideological" if is_political_committee(meta) else "PAC"


def build_top_donors(
    pac_receipts: list[dict],
    individual_receipts: list[dict],
    candidate_name: str,
    ai_classifications: dict[str, dict] | None = None,
    db_session=None,
    committee_meta_map: dict[str, dict] | None = None,
    detail: dict | None = None,
) -> list[dict]:
    """Build top donors list prioritizing PAC/corporate money.

    Donor type and industry come from the AI classifier (embedding-based).
    When no AI classification exists, falls back to the embedding-based
    industry classifier and semantic donor-type classifier.

    committee_meta_map: contributor_id -> the FEC committee master's
    {"type", "designation", "connectedOrg"} (see fec.resolve_committee_meta)
    for each PAC that appears in pac_receipts. The type ("Q"=Qualified/
    multicandidate, "N"=Nonqualified, ...) is reported on the donor, and
    type and designation decide the political-committee rule.

    detail (normalize_finance): when its "pacs" are known, every committee
    that gave is listed from the FEC's bulk file and the sampled PAC
    receipts supply only the candidate's own contributions; when its
    "employers" are known, the employee side comes from the FEC's employer
    totals instead of the 100 largest receipts.
    """
    ai_classifications = ai_classifications or {}
    detail = detail or {}
    bulk_file = detail.get("pacs") is not None
    donor_map: dict[str, dict] = {}
    if bulk_file:
        _add_bulk_committees(donor_map, detail, ai_classifications, db_session)
    _add_committee_receipts(
        donor_map, pac_receipts, candidate_name, ai_classifications, db_session,
        committee_meta_map or {}, bulk_file,
    )
    if detail.get("employers") is not None:
        _add_employer_totals(donor_map, detail, ai_classifications, db_session)
    else:
        _add_employee_receipts(donor_map, individual_receipts, ai_classifications, db_session)
    merge_misspelled_employers(donor_map)
    return _top_list(donor_map, candidate_name)


def _add_bulk_committees(donor_map: dict[str, dict], detail: dict, ai_classifications: dict, db_session) -> None:
    """1a. Every committee that gave, from the FEC's bulk file (detail's
    "pacs" and "committees"): joint fundraisers and skipped entities left
    out, each typed and filed under an industry by its own registration."""
    pacs = detail["pacs"]
    committees = detail.get("committees") or {}
    pac_skips = skip_entities_batch([committee_donor_name(committees.get(cid), cid).upper().strip() for cid in pacs])
    for cid, amount in pacs.items():
        meta = committees.get(cid)
        if is_joint_fundraiser(meta):
            continue
        name = committee_donor_name(meta, cid)
        key = name.upper().strip()
        ai_class = ai_classifications.get(key) or {}
        if ai_class.get("skip") or key in pac_skips:
            continue
        industry = committee_industry(
            meta, lambda: ai_class.get("industry") or classify_with_learning(name, db_session)[0],
        )
        existing = donor_map.setdefault(key, {
            "name": name, "total": 0, "type": committee_donor_type(meta), "industry": industry,
        })
        existing["total"] += amount
        existing["isCommittee"] = True
        if meta and meta.get("type") is not None:
            existing["committeeType"] = meta["type"]
        if meta and meta.get("connectedOrg"):
            existing["connectedOrg"] = meta["connectedOrg"]


def _receipt_classification(
    name: str, name_upper: str, candidate_name: str, ai_classifications: dict, db_session,
) -> tuple[str, str, bool]:
    """(donor type, industry, skip) for a receipt's contributor: the AI
    classification, else the skip check and the embedding-based fallback.
    A type neither settles is undetermined, never a default."""
    ai_class = ai_classifications.get(name_upper)
    if ai_class:
        if ai_class.get("skip"):
            return "SKIP", "OTHER", True
        return (
            ai_class.get("type") or UNDETERMINED_DONOR_TYPE,
            ai_class.get("industry", "OTHER"),
            False,
        )
    if is_skip_entity(name_upper):
        return "SKIP", "OTHER", True
    dtype = classify_donor_type_semantic(
        name, candidate_name=candidate_name
    ) or UNDETERMINED_DONOR_TYPE
    industry, _ = classify_with_learning(name, db_session)
    return dtype, industry, False


def _add_committee_receipts(
    donor_map: dict[str, dict], pac_receipts: list[dict], candidate_name: str, ai_classifications: dict,
    db_session, committee_meta_map: dict[str, dict], bulk_file: bool,
) -> None:
    """1b. PAC/committee receipts: the sampled rows, or with the bulk file in
    hand only the candidate's own contributions it doesn't carry."""
    # Embedding-based transfer-memo detection, batched over the distinct
    # memo texts (semantic similarity against learned prototypes, not a
    # keyword list).
    transfer_memo_set = classify_transfer_memos_batch(list({
        (r.get("memo_text") or "").upper().strip()
        for r in pac_receipts
        if (r.get("memo_text") or "").strip()
    }))
    for r in pac_receipts:
        if not _is_contribution_row(r):
            continue
        if bulk_file and not _is_candidate_line(r):
            continue
        if is_joint_fundraiser(committee_meta_map.get(committee_id_of(r) or "")):
            continue

        name = r.get("contributor_name") or ""
        if not name:
            committee = r.get("committee") or {}
            name = committee.get("name", "")
        if not name or name == "Unknown":
            continue

        name_upper = name.upper().strip()

        memo_upper = (r.get("memo_text") or "").upper().strip()
        if memo_upper and memo_upper in transfer_memo_set:
            continue

        if _is_candidate_line(r):
            # Line 11D is the candidate's own money by FEC definition —
            # no name heuristic needed.
            donor_type, industry, skip = "Self-Funded", "OTHER", False
        else:
            donor_type, industry, skip = _receipt_classification(
                name, name_upper, candidate_name, ai_classifications, db_session,
            )
        if skip:
            continue

        existing = donor_map.get(name_upper, {
            "name": name, "total": 0, "type": donor_type, "industry": industry,
        })
        existing["total"] += r.get("contribution_receipt_amount", 0) or 0
        # The contributor is itself a committee (fec.committee_id_of: any of
        # the FEC's committee entity types, not only "COM").
        cid = committee_id_of(r)
        if cid:
            # A committee's own name is not how the lobbying registry lists
            # anyone (fetch/lda.py), so a search under it proves nothing.
            existing["isCommittee"] = True
            meta = committee_meta_map.get(cid)
            # Reported for every committee contributor; no score reads it
            # since v6.22 removed the PAC-cap utilization signal.
            if meta and meta.get("type") is not None:
                existing["committeeType"] = meta["type"]
            if meta and meta.get("connectedOrg"):
                existing["connectedOrg"] = meta["connectedOrg"]
            # Tier 1 (FEC and SEC records) outranks the name classifier:
            # the NRSC's name embeds near nothing political enough, and it
            # was headlining a senator's "gun industry" donor-vote match.
            if existing.get("type") not in ("Self-Funded", "CandidateAffiliated", "SKIP"):
                existing["industry"] = committee_industry(meta, lambda: existing.get("industry") or "OTHER")
                # Its type too: the registration says what kind of committee
                # it is. Without one, a committee is still no organization's
                # employees, so only a committee type read from its name
                # stands.
                if meta:
                    existing["type"] = committee_donor_type(meta)
                elif existing.get("type") not in _COMMITTEE_TYPES:
                    existing["type"] = UNDETERMINED_DONOR_TYPE
        donor_map[name_upper] = existing


def _add_employer_totals(donor_map: dict[str, dict], detail: dict, ai_classifications: dict, db_session) -> None:
    """2a. Employees, from the FEC's employer totals (detail's "employers"):
    values that name no organization, and skipped ones, left out."""
    employers = detail["employers"]
    names = [r["employer"] for r in employers if r.get("employer")]
    skips = (
        classify_employer_skips_batch(names)
        | skip_entities_batch([n.upper().strip() for n in names])
        | _employer_values_not_organizations(employers, detail.get("occupations"))
    )
    for r in employers:
        employer = (r.get("employer") or "").upper().strip()
        if not employer or employer in skips:
            continue
        ai_class = ai_classifications.get(employer) or {}
        if ai_class.get("skip"):
            continue
        industry = ai_class.get("industry") or classify_with_learning(employer, db_session)[0]
        # Money grouped by the donor's stated employer is its employees'
        # by construction, whatever a name classifier makes of the name:
        # 1,352 Senate rows (universities, law firms, Apple) read
        # Party/Ideological (2026-10-08).
        existing = donor_map.setdefault(employer, {
            "name": employer, "total": 0, "type": "Org/Employees", "industry": industry,
        })
        existing["total"] += r.get("total") or 0


def _add_employee_receipts(
    donor_map: dict[str, dict], individual_receipts: list[dict], ai_classifications: dict, db_session,
) -> None:
    """2b. Individual contributions grouped by employer: the sampled rows,
    when the employer totals couldn't be read."""
    # Embedding-based employer skips, batched over the distinct employers
    # (semantic similarity against learned prototypes, not a word list).
    # Only here: with the employer totals in hand these rows aren't read.
    skip_employer_set = classify_employer_skips_batch(list({
        (r.get("contributor_employer") or "").upper().strip()
        for r in individual_receipts
        if (r.get("contributor_employer") or "").strip()
    }))
    for r in individual_receipts:
        if not _is_contribution_row(r):
            continue
        employer = (r.get("contributor_employer") or "").upper().strip()
        if not employer or employer in skip_employer_set or employer in MISSING_VALUE_TEXT:
            continue

        ai_class = ai_classifications.get(employer)
        donor_type = "Org/Employees"  # employees' money, as in 2a
        if ai_class:
            industry = ai_class.get("industry", "OTHER")
        else:
            industry, _ = classify_with_learning(r.get("contributor_employer", ""), db_session)

        existing = donor_map.get(employer, {
            "name": r.get("contributor_employer", ""),
            "total": 0, "type": donor_type, "industry": industry,
        })
        existing["total"] += r.get("contribution_receipt_amount", 0) or 0
        if existing["type"] != "PAC":
            existing["type"] = donor_type
        donor_map[employer] = existing


def _top_list(donor_map: dict[str, dict], candidate_name: str) -> list[dict]:
    """The hundred largest donors, the candidate's own money typed as such
    and the candidate's affiliated committees left out."""
    # The candidate's own money (self-loans recorded as "Lastname,
    # Firstname") is frequently mistyped Org/Employees by the semantic
    # classifier — the 2026-07 audit found 19 senators listed as their own
    # top donor ($19M for one). Deterministically reclassify so downstream
    # consumers (FI concentration, donor-vote matches) can exclude it.
    for d in donor_map.values():
        if d["type"] not in ("Self-Funded", "CandidateAffiliated") and \
                is_candidate_self_donor(d["name"], candidate_name):
            d["type"] = "Self-Funded"

    sorted_donors = sorted(donor_map.values(), key=lambda d: d["total"], reverse=True)
    return [
        {
            "name": _clean_donor_name(d["name"]),
            "total": round(d["total"]),
            "type": d["type"],
            "industry": d.get("industry", "OTHER"),
            "committeeType": d.get("committeeType"),
            "connectedOrg": d.get("connectedOrg"),
            "isCommittee": bool(d.get("isCommittee")),
        }
        for d in sorted_donors
        if d["total"] > 0 and len(d["name"].strip()) >= 3
        # Candidate-affiliated committees (the candidate's own campaign,
        # joint fundraising, and victory committees) are transfers, not
        # donors. Listing them made routine JFC users look captured by
        # their own committees in the concentration score and the UI.
        and d.get("type") != "CandidateAffiliated"
    ][:100]


# One employer written two ways (donors type it): the same once punctuation
# is set aside ("ACME, INC." / "ACME INC"), or one word apart with that word
# misspelled ("ASSCOIATES"). The word test: both spellings at least
# _EMPLOYER_TYPO_MIN_LEN letters, no digit (a store or plan number tells
# two things apart), Ratcliff/Obershelp ratio at least
# EMPLOYER_TYPO_MIN_RATIO. Calibrated 2026-10-09 on the FEC employer totals
# cached for 654 committees (70,744 names): 829 names were another's
# spelling but for punctuation; of 95,409 pairs one word apart, 168 sampled
# across the similarity bands from 0.70 up were judged by hand (112 the same
# employer). At 5 letters and 0.80 the merge is right on an estimated 94.1%
# of the pairs it joins (95.5% on the sample alone, before three known wrong
# joins were added) and finds 78.7% of the one-word misspellings (0.85:
# 96.5% and 69%; 0.75 at 4 letters: 85% and 89%). The wrong joins are
# near-namesakes: "Avalon Ventures" / "Avalon BioVentures", and two pairs of
# universities whose names differ by a compass word ("Northeastern" /
# "Northwestern"). Refusing a join when both words are in the bill-title
# vocabulary was measured and not used: of the 198 joins the rule makes in
# the cache it stops 9, two of them rightly, three of them real misspellings
# ("Country" / "County", "Technologies" / "Technology"). So was a guard on
# how often each spelling appears across the 654 committees' lists (a
# misspelling should be rare beside its correct form): nearly every
# spelling, right or wrong, is in one list, so true pairs have a ratio of
# 1.0; capping it at a third kept precision at 95.6% and cut recall to 42%,
# and by dollars a tenth gave 98.2% and 31.5%.
EMPLOYER_TYPO_MIN_RATIO = 0.80
_EMPLOYER_TYPO_MIN_LEN = 5
_NOT_NAME_CHARS_RE = re.compile(r"[^A-Z0-9&]+")


def _employer_key(name: str) -> str:
    return " ".join(_NOT_NAME_CHARS_RE.sub(" ", name.upper()).split())


def _one_word_typo(a: str, b: str) -> bool:
    wa, wb = a.split(), b.split()
    if len(wa) != len(wb):
        return False
    diff = [(x, y) for x, y in zip(wa, wb) if x != y]
    if len(diff) != 1:
        return False
    x, y = diff[0]
    return (min(len(x), len(y)) >= _EMPLOYER_TYPO_MIN_LEN and not any(c.isdigit() for c in x + y)
            and SequenceMatcher(None, x, y).ratio() >= EMPLOYER_TYPO_MIN_RATIO)


def merge_misspelled_employers(donor_map: dict[str, dict]) -> None:
    """Fold an employer written two ways into one donor, in place, keeping
    the spelling with more money. Only money grouped by employer
    (Org/Employees, not a committee) is merged."""
    keys = sorted(
        (k for k, d in donor_map.items() if d.get("type") == "Org/Employees" and not d.get("isCommittee")),
        key=lambda k: -(donor_map[k].get("total") or 0),
    )
    kept: list[tuple[str, str]] = []  # (donor_map key, folded spelling), most money first
    for key in keys:
        folded = _employer_key(key)
        into = next((k for k, f in kept if f == folded or _one_word_typo(f, folded)), None)
        if into is None:
            kept.append((key, folded))
        else:
            donor_map[into]["total"] += donor_map.pop(key).get("total") or 0


def _build_industry_breakdown(
    pac_receipts: list[dict],
    individual_receipts: list[dict],
    small_individual_total: float,
    large_individual_total: float,
    contribution_base: float,
    ai_classifications: dict[str, dict] | None = None,
    db_session=None,
    candidate_name: str = "",
    committee_meta_map: dict[str, dict] | None = None,
    detail: dict | None = None,
    committee_total: float | None = None,
    candidate_funds: float = 0.0,
) -> list[dict]:
    """Build a funding breakdown showing all sources by industry.

    PAC money: every committee that gave (detail["pacs"], the FEC's bulk
    file), political by the FEC's registration or else the sponsor's
    industry. Itemized individual money: by the donor's stated occupation
    (detail["occupations"], transform/occupation_industry); an occupation
    the data gives no industry (a generic role, retired, not employed) stays
    in LARGE_INDIVIDUAL. Each part falls back to the sampled receipts when
    its source couldn't be read. Until 2026-10 only the samples existed, and
    under 1% of a large campaign's money was ever industry-classified.

    `committee_total` is the committee money the campaign itself reported
    receiving (FEC totals: other political plus party committees). The
    bulk file is what the giving committees reported, and runs over it
    where the money reached the campaign through a joint fundraising
    committee, which the campaign reports as a transfer (one House leader:
    $2.0M given against $187K received). The committee part is scaled down
    to it when it runs over, as the occupation part is to the itemized
    total, so the breakdown never sums past the contributions.
    """
    industry_totals: dict[str, dict] = {}
    ai_classifications = ai_classifications or {}
    counted_donors: set[str] = set()
    detail = detail or {}
    pacs = detail.get("pacs")
    occupations = detail.get("occupations")

    def _add(industry: str, amount: float, into: dict | None = None) -> None:
        totals = industry_totals if into is None else into
        existing = totals.setdefault(industry, {"industry": industry, "name": industry, "total": 0})
        existing["total"] += amount

    committee_part: dict[str, dict] = {}

    if small_individual_total > 0:
        industry_totals["SMALL_DONORS"] = {
            "industry": "SMALL_DONORS", "name": "SMALL_DONORS",
            "total": small_individual_total,
        }

    # Pre-compute employer skip set for this breakdown (same approach as build_top_donors)
    unique_employers_bd = list({
        (r.get("contributor_employer") or "").upper().strip()
        for r in individual_receipts
        if (r.get("contributor_employer") or "").strip()
    })
    skip_employer_bd = classify_employer_skips_batch(unique_employers_bd)

    def _get_industry(name: str, name_upper: str) -> str:
        ai_class = ai_classifications.get(name_upper)
        if ai_class:
            return ai_class.get("industry", "OTHER")
        industry, _ = classify_with_learning(name, db_session)
        return industry

    def _should_skip_for_breakdown(name_upper: str) -> bool:
        ai_class = ai_classifications.get(name_upper)
        if ai_class and (
            ai_class.get("skip")
            or ai_class.get("type") in ("CandidateAffiliated", "Self-Funded")
        ):
            return True
        if is_skip_entity(name_upper):
            return True
        # The candidate's own money is not industry money — the semantic
        # classifier misses "Lastname, Firstname" self-loans.
        if candidate_name and is_candidate_self_donor(name_upper, candidate_name):
            return True
        return False

    if pacs is not None:
        committees = detail.get("committees") or {}
        for cid, amount in pacs.items():
            meta = committees.get(cid)
            if is_joint_fundraiser(meta):
                continue
            name = committee_donor_name(meta, cid)
            key = name.upper().strip()
            if _should_skip_for_breakdown(key):
                continue
            _add(committee_industry(meta, lambda: _get_industry(name, key)), amount, committee_part)
            counted_donors.add(key)

    for r in pac_receipts if pacs is None else []:
        if not _is_contribution_row(r) or _is_candidate_line(r):
            continue
        org = r.get("contributor_name") or r.get("contributor_organization_name") or ""
        if not org:
            continue
        org_upper = org.upper().strip()

        if _should_skip_for_breakdown(org_upper):
            continue

        amount = r.get("contribution_receipt_amount", 0) or 0
        meta = (
            (committee_meta_map or {}).get(r.get("contributor_id") or "")
            if committee_id_of(r) else None
        )
        if is_joint_fundraiser(meta):
            continue
        # Same tier-1 rule as build_top_donors: the FEC's registration, not
        # the name, decides that a party/candidate/leadership committee's
        # money is political rather than an industry's.
        industry = committee_industry(meta, lambda: _get_industry(org, org_upper))
        _add(industry, amount, committee_part)
        counted_donors.add(org_upper)

    given = sum(ind["total"] for ind in committee_part.values())
    committee_scale = (
        min(1.0, committee_total / given) if committee_total is not None and given > 0 else 1.0
    )
    for industry, ind in committee_part.items():
        _add(industry, ind["total"] * committee_scale)

    classified_individual_total = 0.0
    if occupations is not None:
        stated = sum(r.get("total") or 0 for r in occupations)
        # The occupation totals are the FEC's own sum of the same itemized
        # contributions large_individual_total counts; scaled down only if
        # they ever run over it, so no dollar is counted twice.
        scale = min(1.0, large_individual_total / stated) if stated > 0 else 0.0
        for r in occupations:
            industry = industry_of_occupation(r.get("occupation"))
            if industry:
                amount = (r.get("total") or 0) * scale
                _add(industry, amount)
                classified_individual_total += amount

    employer_totals: dict[str, float] = {}
    for r in individual_receipts if occupations is None else []:
        if not _is_contribution_row(r):
            continue
        employer = (r.get("contributor_employer") or "").upper().strip()
        if not employer or employer in skip_employer_bd or employer in MISSING_VALUE_TEXT:
            continue
        if _should_skip_for_breakdown(employer):
            continue
        employer_totals[employer] = employer_totals.get(employer, 0) + (
            r.get("contribution_receipt_amount", 0) or 0
        )

    for employer, amount in employer_totals.items():
        industry = _get_industry(employer, employer)

        existing = industry_totals.get(industry, {"industry": industry, "name": industry, "total": 0})
        existing["total"] += amount
        industry_totals[industry] = existing
        counted_donors.add(employer)
        classified_individual_total += amount

    unclassified_large = large_individual_total - classified_individual_total
    if unclassified_large > 1000:
        industry_totals["LARGE_INDIVIDUAL"] = {
            "industry": "LARGE_INDIVIDUAL", "name": "LARGE_INDIVIDUAL",
            "total": unclassified_large,
        }

    # The candidate's own money is its own row, not "other sources": one
    # campaign's $5.45M of loans from its candidate read as 85% unclassified
    # (2026-10-08). Never an industry (NON_INDUSTRY_CODES), and the
    # top-donor measure takes it out of outside money.
    if candidate_funds > 0:
        industry_totals["CANDIDATE_FUNDS"] = {
            "industry": "CANDIDATE_FUNDS", "name": "CANDIDATE_FUNDS", "total": candidate_funds,
        }

    # Add an UNCLASSIFIED bucket for money not captured by any classification
    raw_total = sum(ind["total"] for ind in industry_totals.values())
    unclassified = contribution_base - raw_total
    if unclassified > contribution_base * 0.01:
        industry_totals["UNCLASSIFIED"] = {
            "industry": "UNCLASSIFIED", "name": "UNCLASSIFIED",
            "total": unclassified,
        }
        raw_total = contribution_base

    denom = raw_total if raw_total > 0 else 1
    breakdown = []
    for ind in industry_totals.values():
        total = round(ind["total"])
        percentage = round((ind["total"] / denom) * 100) if denom > 0 else 0
        if total > 0:
            breakdown.append({
                "industry": ind["industry"],
                "name": ind["industry"].replace("_", " "),
                "total": total,
                "percentage": percentage,
            })

    breakdown.sort(key=lambda x: x["total"], reverse=True)
    # The candidate's row is kept however small: scoring reads it.
    kept = breakdown[:20]
    own = [b for b in breakdown[20:] if b["industry"] == "CANDIDATE_FUNDS"]
    return kept + own
