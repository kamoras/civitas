"""President service: the stored president rows as the API serves them, and
the figures behind a president's page (president_figures).

President rows, identity fields included, are created and kept current by
run_president_pipeline; nothing is seeded here.
"""

import logging

from sqlalchemy.orm import Session

from app.models import President, PresidentTrade
from app.photos import portrait_credit, president_photo
from app.pipeline.fetch.cspan_historians_survey import edition_url, stored_edition
from app.pipeline.fetch.president_portraits import stored_portraits
from app.pipeline.analyze.president_figures import (
    approval_facts,
    economy_facts,
    historians_facts,
    stored_approval_groups,
    stored_macro,
)
from app.schemas import (
    STOCK_ACT_DISCLOSURE_DEADLINE_DAYS,
    PaginatedStockTradesSchema,
    PresidentSchema,
    StockTradeSchema,
)
from app.services.pagination import paginate_bounds

logger = logging.getLogger(__name__)


def _build_response(p: President, portraits: dict[str, dict] | None = None) -> PresidentSchema:
    portraits = portraits or {}
    return PresidentSchema(
        id=p.id,
        name=p.name,
        party=p.party,
        number=p.number,
        term_start=p.term_start,
        term_end=p.term_end,
        is_current=p.is_current,
        avg_approval=p.avg_approval,
        gdp_growth_avg=p.gdp_growth_avg,
        jobs_created_millions=p.jobs_created_millions,
        eo_count=p.eo_count,
        election_margin=p.election_margin,
        historical_legacy_score=p.historical_legacy_score,
        recent_avg_approval=p.recent_avg_approval,
        photo_url=president_photo(p, portraits),
        photo_credit=portrait_credit(portraits.get(str(p.number))),
    )


def get_president(db: Session, president_id: str) -> PresidentSchema | None:
    p = db.query(President).filter(President.id == president_id).first()
    if not p:
        return None
    return _build_response(p, stored_portraits(db))


def get_president_score_breakdown(db: Session, president_id: str) -> dict | None:
    """The figures behind a president's page, worked out from the stored
    record: {"publicMandate", "effectiveness", "historicalLegacy"}, each with
    its `facts` (president_figures). None when there is no such president."""
    from app.pipeline.president_pipeline import _term_years

    p = db.query(President).filter(President.id == president_id).first()
    if not p:
        return None

    term_years = _term_years(p.term_start, p.term_end)
    breakdown = {
        "publicMandate": {"facts": approval_facts(
            avg_approval=p.avg_approval,
            approval_trend=p.approval_trend,
            election_margin=p.election_margin,
            approval_start=p.approval_start,
            is_current=bool(p.is_current),
            president_id=p.id,
            approval_groups=stored_approval_groups(p),
            polarization=p.term_polarization,
        )},
        "effectiveness": {"facts": economy_facts(
            jobs_created_millions=p.jobs_created_millions,
            gdp_growth_avg=p.gdp_growth_avg,
            term_years=term_years,
            term_start_year=int(p.term_start[:4]) if p.term_start else None,
            gdp_per_person=p.gdp_growth_per_person,
            gdp_peer_median=p.gdp_growth_peer_median,
            gdp_relative=p.gdp_growth_relative,
            macro=stored_macro(p),
            president_id=p.id,
        )},
        "historicalLegacy": {"facts": historians_facts(p.historical_legacy_score)},
    }
    # The last 90 days' approval, and the historians' rating of the same
    # person's other presidency (a sitting president's is unrated until the
    # term ends).
    breakdown["publicMandate"]["facts"]["recentApproval"] = p.recent_avg_approval
    breakdown["historicalLegacy"]["facts"]["otherTerms"] = [
        {"id": o.id, "number": o.number, "points": o.historical_legacy_score}
        for o in db.query(President).filter(President.name == p.name, President.id != p.id).order_by(President.number)
        if o.historical_legacy_score is not None
    ]
    # The historians' own ranking, attributed to them: the place of this
    # presidency's survey points among every rated presidency (competition
    # rank, ties shared).
    rated = _rated_points(db.query(President.historical_legacy_score).all())
    legacy_facts = breakdown["historicalLegacy"]["facts"]
    legacy_facts["historiansRank"] = historians_rank(p.historical_legacy_score, rated)
    legacy_facts["historiansRated"] = len(rated)
    # Which edition the rank is from, so the page can name it: "C-SPAN, 2021".
    edition = stored_edition(db)
    legacy_facts["surveyYear"] = edition
    legacy_facts["surveyUrl"] = edition_url(edition).split("?")[0] if edition else None
    return breakdown


def _rated_points(rows) -> list[int]:
    """Every rated presidency's C-SPAN survey points, from (points,) rows."""
    return [v for (v,) in rows if v is not None]


def historians_rank(points: int | None, rated: list[int]) -> int | None:
    """A presidency's place among every rated presidency by the historians'
    survey points: competition rank (ties share a place), None when the
    survey hasn't rated it (a sitting or just-departed president)."""
    return (1 + sum(1 for v in rated if v > points)) if points is not None else None


def get_all_presidents(db: Session) -> list[PresidentSchema]:
    presidents = db.query(President).order_by(President.number.desc()).all()
    portraits = stored_portraits(db)
    return [_build_response(p, portraits) for p in presidents]


def get_president_list(db: Session) -> list[dict]:
    """Every president, newest first, as the site's list reads them (GET
    /api/presidents): each with the historians' rank among the rated
    presidencies (`historiansRank`, `historiansRated`, and the survey edition
    `historiansEdition`), the figure the profile states. Not part of the public API's president schema."""
    presidents = db.query(President).order_by(President.number.desc()).all()
    rated = _rated_points((p.historical_legacy_score,) for p in presidents)
    edition = stored_edition(db)
    rows = []
    for p in presidents:
        row = _build_response(p).model_dump(by_alias=True)
        row["historiansRank"] = historians_rank(p.historical_legacy_score, rated)
        row["historiansRated"] = len(rated)
        row["historiansEdition"] = edition
        rows.append(row)
    return rows


def current_president(db: Session) -> President | None:
    """The sitting president's row. During a transition the roster can
    briefly carry two is_current rows; the higher number is the later
    presidency, so every caller (the scorecard, the trades and holdings
    ingests) names the same one rather than whichever the query returns."""
    return (
        db.query(President)
        .filter(President.is_current == True)  # noqa: E712
        .order_by(President.number.desc())
        .first()
    )


def get_current_president(db: Session) -> PresidentSchema | None:
    """The currently-serving president, if any."""
    p = current_president(db)
    return _build_response(p, stored_portraits(db)) if p else None


def get_president_trades(
    db: Session,
    president_id: str,
    page: int = 1,
    per_page: int = 15,
) -> PaginatedStockTradesSchema | None:
    """Return paginated OGE Form 278-T transaction disclosures for a president.

    Disclosure completeness isn't comparable across filers (issue #45), so
    the trades are listed and never compared.

    Reuses StockTradeSchema/PaginatedStockTradesSchema rather than defining a
    parallel president-shaped pair: 278-T reports the same fields as the
    congressional PTR and carries the same 45-day statutory deadline, so the
    schema's derived `late` flag is correct here unchanged.

    Returns rows in disclosed-value ranges with no profit/gain field, because
    the form has none to report — see models.py PresidentTrade's docstring.
    """
    president = db.query(President).filter(President.id == president_id).first()
    if president is None:
        return None

    query = db.query(PresidentTrade).filter(PresidentTrade.president_id == president_id)
    total = query.count()
    # Only trades whose timeliness is known (StockTradeSchema).
    late_count = query.filter(
        PresidentTrade.days_to_disclose > STOCK_ACT_DISCLOSURE_DEADLINE_DAYS, PresidentTrade.parse_confidence == "text", PresidentTrade.report_kind == "periodic",
    ).count()
    total_pages, page = paginate_bounds(total, page, per_page)

    trades_db = (
        # Undated rows (a scan's illegible dates) after the dated ones.
        query.order_by(PresidentTrade.transaction_date.desc().nulls_last(), PresidentTrade.id.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
        .all()
    )

    return PaginatedStockTradesSchema(
        trades=[
            StockTradeSchema(
                ticker=t.ticker,
                asset_name=t.asset_name,
                owner=t.owner,
                transaction_type=t.transaction_type,
                transaction_date=t.transaction_date,
                disclosure_date=t.disclosure_date,
                days_to_disclose=t.days_to_disclose,
                amount_low=t.amount_low,
                amount_high=t.amount_high,
                industry=t.industry,
                source_url=t.source_url,
                parse_confidence=t.parse_confidence,
                report_kind=t.report_kind,
                before_term_start=bool(t.transaction_date and t.transaction_date < president.term_start),
            )
            for t in trades_db
        ],
        total=total,
        page=page,
        per_page=per_page,
        total_pages=total_pages,
        late_count=late_count,
    )
