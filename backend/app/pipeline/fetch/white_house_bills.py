"""The White House's statements that the President signed or vetoed a bill.

Each signing is announced under Briefings & Statements as "Congressional
Bill(s) <citations> Signed into Law", whose body opens "On <weekday>,
<Month day, year>, the President signed into law:", and each veto as
"Congressional Bill <citation> Vetoed", whose body is the veto message
(read 2026-12-21: H.R. 1550 and two others posted 2026-11-23 23:39 UTC,
the evening of the signing; H.R. 185's veto 2026-12-17 04:58 UTC).
Congress.gov records "Signed by President." a day or more later and the law
number later still (bill_refresh.py), so this is the first public record of
either.

What is read is the announcement's format, never its prose: the action
from the title's closing words, the measures from the title's citations
(GPO style, the same forms omb_statements reads), the signing date from the
body's opening formula, and the publication time from the page's
article:published_time. A page the format doesn't fit is skipped and
logged, never guessed at, and a listing with no statement links at all is
an unreadable page (None), not a quiet week.

Only the listing's first page is read: it holds the latest ten statements,
and a run every quarter hour can't fall ten behind.
"""

import logging
import re
from datetime import datetime, timezone
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import httpx
from lxml import html as lxml_html

from app.pipeline.fetch.floor_logs import bill_id_from_number
from app.pipeline.fetch.http_utils import fetch_text_with_retry
from app.pipeline.fetch.omb_statements import _CITATION_RE
from app.pipeline.rate_limiter import RateLimiter

logger = logging.getLogger(__name__)

LISTING_URL = "https://www.whitehouse.gov/briefings-statements/"

_rate_limiter = RateLimiter(1.0)
_TIMEOUT_S = 30.0
_RETRIES = 2

_EASTERN = ZoneInfo("America/New_York")
# A statement's own address: /briefings-statements/<year>/<month>/<slug>/.
_STATEMENT_PATH_RE = re.compile(r"/briefings-statements/\d{4}/\d{2}/[^/]+/?$")
_ACTION_RE = re.compile(r"\b(Signed into Law|Vetoed)\s*$", re.IGNORECASE)
_SIGNED_ON_RE = re.compile(
    r"\bOn (?:[A-Z][a-z]+day, )?([A-Z][a-z]+ \d{1,2}, \d{4}), the President signed into law\b",
)


def _bills(title: str) -> list[str]:
    out = []
    for m in _CITATION_RE.finditer(title):
        bill_id = bill_id_from_number(f"{m.group(1)} {m.group(2)}")
        if bill_id and bill_id not in out:
            out.append(bill_id)
    return out


def parse_listing(page_html: str, base_url: str = LISTING_URL) -> list[dict] | None:
    """[{"url", "title", "action": "signed" | "vetoed", "bills"}] for each
    signing or veto statement the listing links, in page order; None when
    it links no statement at all (the layout changed)."""
    try:
        root = lxml_html.fromstring(page_html)
    except (ValueError, lxml_html.etree.ParserError):
        return None
    statements, out, seen = 0, [], set()
    for a in root.iter("a"):
        url = urljoin(base_url, (a.get("href") or "").strip())
        if not _STATEMENT_PATH_RE.search(httpx.URL(url).path):
            continue
        statements += 1
        title = " ".join(a.text_content().split())
        action = _ACTION_RE.search(title)
        if url in seen or not action:
            continue
        bills = _bills(title)
        if not bills:
            continue
        seen.add(url)
        out.append({"url": url, "title": title, "bills": bills,
                    "action": "signed" if action.group(1).lower().startswith("signed") else "vetoed"})
    return out if statements else None


def parse_statement(page_html: str, action: str = "signed") -> dict | None:
    """{"published": aware UTC datetime, "date": the signing or veto date}
    from a statement page, or None when it has no publication time. The
    signing date is the body's own ("On Monday, November 23, 2026, the
    President signed into law:"); a veto message states none before its
    close, so its date is the day it was published, in Eastern time."""
    try:
        root = lxml_html.fromstring(page_html)
    except (ValueError, lxml_html.etree.ParserError):
        return None
    meta = root.xpath("//meta[@property='article:published_time']/@content")
    try:
        published = datetime.fromisoformat(meta[0].strip()) if meta else None
    except ValueError:
        published = None
    if published is None or published.tzinfo is None:
        return None
    published = published.astimezone(timezone.utc)
    day = published.astimezone(_EASTERN).date()
    # Only a signing's body states its date. A veto page's "Related" links
    # (other statements, read 2026-12-21) are no date of the veto's.
    signed = action == "signed" and _SIGNED_ON_RE.search(" ".join(root.text_content().split()))
    if signed:
        try:
            day = datetime.strptime(signed.group(1), "%B %d, %Y").date()
        except ValueError:
            pass
    return {"published": published, "date": day}


async def fetch_listing(client: httpx.AsyncClient) -> list[dict] | None:
    page = await fetch_text_with_retry(
        client, _rate_limiter, LISTING_URL, "White House statements", timeout=_TIMEOUT_S, retries=_RETRIES,
    )
    if page is None:
        return None
    entries = parse_listing(page)
    if entries is None:
        logger.warning("White House statements listing read but links no statement: page layout changed?")
    return entries


async def fetch_statement(client: httpx.AsyncClient, entry: dict) -> dict | None:
    """The entry with its "published" (naive UTC) and "date", or None when the page
    can't be read or doesn't carry a publication time."""
    page = await fetch_text_with_retry(
        client, _rate_limiter, entry["url"], "White House statement", timeout=_TIMEOUT_S, retries=_RETRIES,
    )
    if page is None:
        return None
    parsed = parse_statement(page, entry["action"])
    if parsed is None:
        logger.warning("White House statement %s has no publication time: skipped", entry["url"])
        return None
    # Naive UTC, the clock utcnow() keeps.
    return {**entry, "published": parsed["published"].replace(tzinfo=None), "date": parsed["date"]}
