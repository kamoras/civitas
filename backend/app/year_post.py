"""The year's one post: US politics in the year just ending, as figures.

Every year, with nobody writing, dating or approving it: the words are the
year page's own (services/year_review.py, a template around counts of stored
records), the link is that page, and its card is the page's own picture. No
model writes any of it.

When (post_year, hourly from the scheduler):
  - from December 16 in UTC, which is the evening of December 15 Eastern,
    until the year is out Eastern: mid-December is when a year's look back is
    read, and any day leaves out what comes after it, so the post says through
    which day it counts and the page goes on counting;
  - inside a posting window (app/data/bluesky_post_windows.json);
  - once the page shows the very figures the post gives
    (congress_bluesky.page_shows), and never when it can't be read: the next
    hour tries again, and from the next day an ops alert says it is
    waiting;
  - once a year, whatever posted it: any earlier post linking the page
    counts, so the announcement that carried the first one is not repeated.

The busy-day rule of feature posts (app/whats_new.py) doesn't hold it: it is
one post a year, and a day later it would be about last year.
"""

import logging
import time
from datetime import date

from sqlalchemy.orm import Session

from app import broadcast
from app.models import BroadcastPost
from app.ops_alerts import send_ops_alert
from app.pipeline.analyze import congress_bluesky
from app.pipeline.congress_activity import eastern_today
from app.services.year_review import year_review
from app.time_utils import utcnow

logger = logging.getLogger(__name__)

KIND = "year"
# The day of December whose evening, Eastern, the post is due.
POST_DAY = 15


def post_text(review: dict) -> str:
    return f"{review['title']}. {review['status']} {review['sentence']}"


# Seconds before each further read of a page that is behind the record.
_READ_AGAIN_AFTER = (5, 20)


def page_shows(url: str, words: str) -> bool:
    """congress_bluesky.page_shows, read again while the page renders. The
    site answers a read with its last copy and renders a new one behind it.
    On 2026-12-30 the page was read once an hour while new laws came in every
    hour, so a single read could keep seeing the hour before."""
    if congress_bluesky.page_shows(url, words):
        return True
    for pause in _READ_AGAIN_AFTER:
        time.sleep(pause)
        if congress_bluesky.page_shows(url, words):
            return True
    return False


def post_year(db: Session) -> str:
    """Publish the year's post if it is due (module docstring). Returns what
    it did, for the log."""
    now, today = utcnow(), eastern_today()
    year = today.year
    if now.date() <= date(year, 12, POST_DAY):
        return "not due"
    if not broadcast.in_window(now):
        return "outside the posting window"
    url = f"{broadcast.SITE_URL}/year/{year}"
    if db.query(BroadcastPost.id).filter(BroadcastPost.url == url).first():
        return "already posted"
    review = year_review(db, year)
    if review is None:
        return f"no record of {year}"
    if not page_shows(url, f"{review['status']} {review['sentence']}"):
        if today > date(year, 12, POST_DAY):
            send_ops_alert(
                f"The post for {year} is waiting for its page",
                f"{url} can't be read, or doesn't show the stored figures yet. The post is tried again every hour "
                "until the year is over Eastern, when it is dropped.",
                dedupe_key=f"year-post:{year}",
            )
        return f"held: {url} doesn't show the year's figures yet"
    broadcast.publish(db, kind=KIND, subject=f"{KIND}:{year}", title=review["title"], text=post_text(review), url=url)
    return f"posted {year}"
