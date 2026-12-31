"""The year's one post: US politics in the year just ending, as figures.

Every year, with nobody writing, dating or approving it: the words are the
year page's own (services/year_review.py, a template around counts of stored
records), the link is that page, and its card is the page's own picture. No
model writes any of it.

When (post_year, hourly from the scheduler):
  - from December 15 (POST_FROM), when a year's look back is usually read,
    until the year is out. The words say through which day they count, and the
    page goes on counting after it, so nothing is waited for: a later day
    would only miss a different last bill;
  - inside a posting window (app/data/bluesky_post_windows.json);
  - once the page shows the very figures the post gives
    (congress_bluesky.page_shows), so the card agrees with the words. The
    site answers a first read with its last copy and renders a new one
    behind it, so a page that is behind is read again a few seconds later
    (_page_ready). On 2026-12-30 it was read once an hour while new laws came
    in every hour, and each read saw the hour before. A page that can't be
    read waits for the next hour, with an ops alert from the second day;
  - once a year, whatever posted it: any earlier post linking the page
    counts, so the announcement that carried the first one is not repeated.

The busy-day rule of feature posts (app/whats_new.py) doesn't hold it: it is
one post a year.
"""

import logging
import time
from datetime import date

from sqlalchemy.orm import Session

from app import broadcast
from app.models import BroadcastPost
from app.ops_alerts import send_ops_alert
from app.pipeline.analyze.congress_bluesky import page_shows
from app.pipeline.congress_activity import eastern_today
from app.services.year_review import year_review
from app.time_utils import utcnow

logger = logging.getLogger(__name__)

KIND = "year"
# The month and day of each year's post, Eastern.
POST_FROM = (12, 15)
# Seconds before each further read of a page that is behind the record.
_READ_AGAIN_AFTER = (5, 20)


def post_text(review: dict) -> str:
    return f"{review['title']}. {review['status']} {review['sentence']}"


def _page_ready(url: str, words: str) -> bool:
    """Whether the page shows `words`, read again while it renders."""
    if page_shows(url, words):
        return True
    for pause in _READ_AGAIN_AFTER:
        time.sleep(pause)
        if page_shows(url, words):
            return True
    return False


def post_year(db: Session) -> str:
    """Publish the year's post if it is due (module docstring). Returns what
    it did, for the log."""
    today = eastern_today()
    year, first = today.year, date(today.year, *POST_FROM)
    if today < first:
        return "not due"
    if not broadcast.in_window(utcnow()):
        return "outside the posting window"
    url = f"{broadcast.SITE_URL}/year/{year}"
    if db.query(BroadcastPost.id).filter(BroadcastPost.url == url).first():
        return "already posted"
    review = year_review(db, year)
    if review is None:
        return f"no record of {year}"
    if not _page_ready(url, f"{review['status']} {review['sentence']}"):
        if today > first:
            send_ops_alert(
                f"The post for {year} is waiting for its page",
                f"{url} can't be read, or doesn't show the stored figures yet. The post is tried again every hour "
                "until the year is over Eastern, when it is dropped.",
                dedupe_key=f"year-post:{year}",
            )
        return f"held: {url} doesn't show the year's figures yet"
    broadcast.publish(db, kind=KIND, subject=f"{KIND}:{year}", title=review["title"], text=post_text(review), url=url)
    return f"posted {year}"
