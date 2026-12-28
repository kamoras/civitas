"""One row per serving member of a chamber: who they are, their campaign
money and where they sit by cosponsorship. The public API's member lists and
CSVs are these rows, filtered and paged (api/public.py)."""

import json

from sqlalchemy.orm import Session

from app.models import IndustryDonation, RepIndustryDonation, Representative, Senator
from app.pipeline.analyze.member_figures import NON_INDUSTRY_CODES
from app.pipeline.analyze.sponsorship_analysis import describe_senator_position, party_ideology_bounds
from app.score_display import thin_dimensions
from app.services._scorecard_common import pac_share_pct, record_quality
from app.services.senator_service import _compute_initials


def _top_industries(db: Session, model, member_id) -> dict[str, str]:
    """Each member's largest industry, as words. An industry only: small
    donors, unattributed individuals and unclassified money are none."""
    rows = (
        db.query(member_id, model.name)
        .filter(model.industry.notin_(NON_INDUSTRY_CODES))
        .order_by(member_id, model.total.desc())
        .all()
    )
    out: dict[str, str] = {}
    for mid, name in rows:
        out.setdefault(mid, name)
    return out


def member_rows(db: Session, chamber: str) -> list[dict]:
    """The chamber's serving members in state order (then House district,
    then name), as schemas.MemberRowSchema spells them. A departed member's
    row stays through the retirement grace period (member_lifecycle) and is
    left out here."""
    house = chamber == "house"
    model = Representative if house else Senator
    members = db.query(model).filter(model.is_current == True).all()  # noqa: E712
    members.sort(key=lambda m: (m.state, m.district if house else 0, m.name))
    top_industry = (
        _top_industries(db, RepIndustryDonation, RepIndustryDonation.representative_id) if house
        else _top_industries(db, IndustryDonation, IndustryDonation.senator_id)
    )
    # Ideology in words is relative to the member's own party, over the
    # whole chamber (party_ideology_bounds).
    bounds = party_ideology_bounds([(m.ideology_score, m.party) for m in members])
    return [
        {
            "id": m.id,
            "name": m.name,
            "state": m.state,
            **({"district": m.district} if house else {}),
            "party": m.party,
            "yearsInOffice": m.years_in_office,
            "initials": _compute_initials(m.name) or m.initials,
            "representationScore": record_quality(m),
            "totalRaised": m.total_raised,
            "totalContributions": m.total_contributions,
            "totalFromPacs": m.total_from_pacs,
            "pacSharePct": pac_share_pct(m),
            "smallDonorPercentage": m.small_donor_percentage,
            "topIndustry": top_industry.get(m.id),
            "ideologyScore": m.ideology_score,
            "ideologyLabel": (
                describe_senator_position(
                    m.ideology_score, m.leadership_score, m.party,
                    years_in_office=m.years_in_office,
                    ideology_bounds=bounds.get(m.party),
                )
                if m.ideology_score is not None and m.leadership_score is not None
                else None
            ),
            "leadershipScore": m.leadership_score,
            "thinData": thin_dimensions(json.loads(m.score_confidence or "{}")),
        }
        for m in members
    ]
