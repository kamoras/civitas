"""A year of US politics (/year/{year}, services/year_review.py)."""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Path
from sqlalchemy.orm import Session

from app.api.response_helpers import JSONResponse, cached_json
from app.database import get_db
from app.services import year_review

router = APIRouter(prefix="/year")

# A year still running, or whose last sittings' records are still arriving,
# changes a few times a day; a finished one only when a late certification
# or correction lands.
_TTL_S = 3600


@router.get("")
def latest(db: Session = Depends(get_db)) -> JSONResponse:
    """The year the Action Center's "The year" tab opens."""
    return cached_json({"year": year_review.latest_year(db)}, max_age=_TTL_S)


@router.get("/{year}")
def year(year: int = Path(ge=date.min.year, le=date.max.year), db: Session = Depends(get_db)) -> JSONResponse:
    review = year_review.year_review(db, year)
    if review is None:
        raise HTTPException(status_code=404, detail="No record of Congress for this year")
    return cached_json(dict(review, years=year_review.review_years(db)), max_age=_TTL_S)
