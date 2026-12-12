"""Every path through normalize_finance.build_top_donors, in the fast suite.

The embedding classifiers are stood in for by rules on the names (what each
would decide is their own tests' business), as is committee_industry (the
FEC and SEC records' industry, else the name's reading). What is left is
build_top_donors' own logic: which rows count, how the bulk file, the
sampled receipts and the employer totals combine, and the list it returns.
"""

import pytest

from app.pipeline.transform import normalize_finance as nf

SKIPPED_NAMES = {"ACTBLUE", "WINRED"}
NOT_EMPLOYERS = {"RETIRED", "SELF-EMPLOYED"}


@pytest.fixture(autouse=True)
def rules(monkeypatch):
    monkeypatch.setattr(nf, "classify_employer_skips_batch", lambda names: {n for n in names if n in NOT_EMPLOYERS})
    monkeypatch.setattr(nf, "classify_transfer_memos_batch", lambda memos: {m for m in memos if "TRANSFER" in m})
    monkeypatch.setattr(nf, "skip_entities_batch", lambda names: {n for n in names if n in SKIPPED_NAMES})
    monkeypatch.setattr(nf, "is_skip_entity", lambda name: name in SKIPPED_NAMES)
    monkeypatch.setattr(nf, "classify_donor_type_semantic",
                        lambda name, candidate_name="": "PAC" if "PAC" in name.upper() else None)
    monkeypatch.setattr(nf, "classify_with_learning",
                        lambda name, db=None: ("FINANCE" if "BANK" in name.upper() else "TECH", 0.9))
    monkeypatch.setattr(nf, "committee_industry", lambda meta, read_name: (meta or {}).get("industry") or read_name())


def _shown(donors):
    return [(d["name"], d["total"], d["type"], d["industry"], d["isCommittee"], d["committeeType"], d["connectedOrg"])
            for d in donors]


def test_the_bulk_file_and_the_employer_totals():
    """Every committee that gave, from the bulk file, with the sampled
    receipts adding only the candidate's own money, and the employees' side
    from the employer totals (the sampled individual receipts unread)."""
    detail = {
        "pacs": {"C1": 5000, "C2": 3000, "C3": 9000, "C4": 100, "C5": 700},
        "committees": {
            "C1": {"name": "FIRST BANK PAC", "type": "Q", "connectedOrg": "FIRST BANK"},
            "C2": {"name": "STATE PARTY", "type": "Y", "industry": "POLITICAL"},
            "C3": {"name": "VICTORY FUND", "designation": "J"},  # joint fundraiser: never a donor
            "C4": {"name": "ACTBLUE"},  # a skip entity
            "C5": {"name": "SKIPPED PAC"},  # the AI classification says skip
        },
        "employers": [
            {"employer": "FIRST BANK", "total": 2000},  # joins the bank's committee
            {"employer": "NULL", "total": 900},  # the missing-value text
            {"employer": "OWNER", "total": 300},  # written as an occupation as often
            {"employer": "RETIRED", "total": 5000},  # not an employer
            {"employer": "ACME CORP", "total": 1200},
            {"employer": "SKIPPED PAC", "total": 50},  # the AI classification says skip
        ],
        "occupations": [{"occupation": "OWNER", "total": 400}],
    }
    pac_receipts = [
        {"contributor_name": "SMITH, JANE", "line_number": "11D", "contribution_receipt_amount": 1500},
        {"contributor_name": "OTHER PAC", "line_number": "11C", "contribution_receipt_amount": 800},  # the bulk file has it
        {"contributor_name": "SOME BANK", "line_number": "15", "contribution_receipt_amount": 50},  # interest, not a gift
    ]
    individual = [{"contributor_employer": "IGNORED CO", "contribution_receipt_amount": 5000}]
    donors = nf.build_top_donors(
        pac_receipts, individual, "SMITH, JANE",
        ai_classifications={"SKIPPED PAC": {"skip": True}}, detail=detail,
    )
    assert _shown(donors) == [
        ("First Bank", 7000, "PAC", "FINANCE", True, "Q", "FIRST BANK"),
        ("State Party", 3000, "Party/Ideological", "POLITICAL", True, "Y", None),
        ("Smith, Jane", 1500, "Self-Funded", "OTHER", False, None, None),
        ("ACME Corp", 1200, "Org/Employees", "TECH", False, None, None),
    ]


def test_the_sampled_receipts_alone():
    """No bulk file and no employer totals: the sampled committee receipts
    and the individual receipts grouped by employer. A committee's type is
    its registration's, and a type nothing settles is undetermined."""
    meta = {
        "C9": {"type": "N", "connectedOrg": "WIDGET INC", "industry": "MANUFACTURING"},
        "CJ": {"designation": "J"},
        "CP": {"type": "Y"},  # a party committee, whatever its name reads as
    }
    pac_receipts = [
        {"contributor_name": "WIDGET PAC", "entity_type": "PAC", "contributor_id": "C9",
         "line_number": "11C", "contribution_receipt_amount": 4000},
        {"contributor_name": "WIDGET PAC", "entity_type": "PAC", "contributor_id": "C9",
         "line_number": "11C", "contribution_receipt_amount": 1000},
        {"contributor_name": "", "committee": {"name": "NAMED BY COMMITTEE PAC"},
         "contribution_receipt_amount": 600},  # named only through its committee
        {"contributor_name": "Unknown", "contribution_receipt_amount": 999},
        {"contributor_name": "JOINT VICTORY", "entity_type": "PAC", "contributor_id": "CJ",
         "contribution_receipt_amount": 8000},  # joint fundraiser
        {"contributor_name": "MOVED PAC", "memo_text": "Transfer from account",
         "contribution_receipt_amount": 3000},  # a transfer memo
        {"contributor_name": "WINRED", "contribution_receipt_amount": 7000},  # a skip entity
        {"contributor_name": "LOAN BANK", "line_number": "13A", "contribution_receipt_amount": 9000},  # a loan
        {"contributor_name": "SMITH, JANE", "contribution_receipt_amount": 2500},  # the candidate, by name
        {"contributor_name": "STATE VICTORY PAC", "entity_type": "PTY", "contributor_id": "CP",
         "contribution_receipt_amount": 450},
        {"contributor_name": "MYSTERY HOLDINGS", "contribution_receipt_amount": 400},  # no tier can tell
        {"contributor_name": "UNREGISTERED GROUP", "entity_type": "PAC", "contributor_id": "CX",
         "contribution_receipt_amount": 350},  # a committee with no registration on file
    ]
    individual = [
        {"contributor_employer": "Google Inc", "contribution_receipt_amount": 2800},
        {"contributor_employer": "GOOGLE INC.", "contribution_receipt_amount": 1000},  # a misspelling merged in
        {"contributor_employer": "RETIRED", "contribution_receipt_amount": 4000},
        {"contributor_employer": "NULL", "contribution_receipt_amount": 900},
        {"contributor_employer": "Big Bank", "line_number": "15", "contribution_receipt_amount": 10},
        {"contributor_employer": "Big Bank", "contribution_receipt_amount": 700},
        {"contributor_employer": "", "contribution_receipt_amount": 300},
    ]
    donors = nf.build_top_donors(
        pac_receipts, individual, "SMITH, JANE", committee_meta_map=meta,
        ai_classifications={"BIG BANK": {"type": "PAC", "industry": "FINANCE"}},
    )
    assert _shown(donors) == [
        ("Widget PAC", 5000, "PAC", "MANUFACTURING", True, "N", "WIDGET INC"),
        ("Google Inc", 3800, "Org/Employees", "TECH", False, None, None),
        ("Smith, Jane", 2500, "Self-Funded", "TECH", False, None, None),
        ("Big Bank", 700, "Org/Employees", "FINANCE", False, None, None),
        ("Named By Committee PAC", 600, "PAC", "TECH", False, None, None),
        ("State Victory PAC", 450, "Party/Ideological", "TECH", True, "Y", None),
        ("Mystery Holdings", 400, "Undetermined", "TECH", False, None, None),
        ("Unregistered Group", 350, "Undetermined", "TECH", True, None, None),
    ]
