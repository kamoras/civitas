"""The White House's statements that the President signed or vetoed a bill.

Each signing is announced under Briefings & Statements as "Congressional
Bill(s) <citations> Signed into Law", whose body opens "On <weekday>,
<Month day, year>, the President signed into law:", and each veto as
"Congressional Bill <citation> Vetoed", whose body is the veto message
(read 2026-12-21: H.R. 1550 and two others posted 2026-11-23 23:39 UTC,
the evening of the signing; H.R. 185's veto 2026-12-17 04:58 UTC).

A large batch is announced with a count instead: "President Trump Signed
103 Congressional Bills Into Law and Issued 3 Vetoes", "President Trump
Signed 65 Congressional Bills Into Law" (both 2026-12-30). Its body is a
list, one measure a paragraph led by its citation, under "The President
signed into law:" and then "President Trump issued vetoes for the following
legislation:", each veto with a link to its veto message. The measures are
read from that list, and the statement is skipped unless the list holds as
many as the title counts.
Congress.gov records "Signed by President." a day or more later and the law
number later still (bill_refresh.py), so this is the first public record of
either.

What is read is the announcement's format, never its prose: the action
from the title's closing words, the measures from the title's citations
(GPO style, the same forms omb_statements reads) or the body's list, the
signing date from the body's opening formula where it has one, and the publication time from the page's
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
# "... Signed 103 Congressional Bills Into Law and Issued 3 Vetoes",
# "... Signed 65 Congressional Bills Into Law", "... Issued 2 Vetoes".
_BATCH_RE = re.compile(
    r"\b(?:Signed (?P<signed>\d+) (?:Congressional )?(?:Bills?|Measures?) Into Law)?"
    r"(?:\s*(?:,|and)?\s*Issued (?P<vetoed>\d+) Vetoe?s?)?\s*$",
    re.IGNORECASE,
)
# A list section's heading: "The President signed into law:", "President
# Trump issued vetoes for the following legislation:".
_SIGNED_HEAD_RE = re.compile(r"\bsigned into law\b.*:\s*$", re.IGNORECASE)
_VETOED_HEAD_RE = re.compile(r"\bvetoe?(?:s|d)?\b.*:\s*$", re.IGNORECASE)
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
        if url in seen:
            continue
        entry = entry_for(url, title)
        if entry is None:
            continue
        seen.add(url)
        out.append(entry)
    return out if statements else None


def entry_for(url: str, title: str) -> dict | None:
    """A statement's listing entry from its address and title: {"url",
    "title", "action": "signed" | "vetoed" | "batch", "bills"}, with
    "counts" for a batch; None for a title that is no signing or veto."""
    batch = _BATCH_RE.search(title)
    if batch and (batch.group("signed") or batch.group("vetoed")):
        return {"url": url, "title": title, "bills": [], "action": "batch",
                "counts": {"signed": int(batch.group("signed") or 0),
                           "vetoed": int(batch.group("vetoed") or 0)}}
    action = _ACTION_RE.search(title)
    bills = _bills(title) if action else []
    if not bills:
        return None
    return {"url": url, "title": title, "bills": bills,
            "action": "signed" if action.group(1).lower().startswith("signed") else "vetoed"}


def _lists(root) -> dict:
    """The body's lists: {"signed": [bill ids], "vetoed": [bill ids],
    "veto_messages": {bill id: the veto message's URL}}. Each measure is a
    paragraph led by its citation, under its section's heading; a citation
    anywhere else (inside a description, or in the "Related" links outside
    the article's <main>) is not a measure the statement lists."""
    main = root.xpath("//main")
    scope = main[0] if main else root
    out: dict = {"signed": [], "vetoed": [], "veto_messages": {}}
    section = None
    for p in scope.iter("p"):
        text = " ".join(p.text_content().split())
        lead = _CITATION_RE.match(text)
        if lead is None:
            if _SIGNED_HEAD_RE.search(text):
                section = "signed"
            elif _VETOED_HEAD_RE.search(text):
                section = "vetoed"
            continue
        if section is None:
            continue
        bill_id = bill_id_from_number(f"{lead.group(1)} {lead.group(2)}")
        if not bill_id or bill_id in out[section]:
            continue
        out[section].append(bill_id)
        if section == "vetoed":
            pdf = next((h for h in p.xpath(".//a/@href") if h.lower().endswith(".pdf")), None)
            if pdf:
                out["veto_messages"][bill_id] = urljoin(LISTING_URL, pdf.strip())
    return out


def parse_statement(page_html: str, action: str = "signed") -> dict | None:
    """{"published": aware UTC datetime, "date": the signing or veto date,
    "signed", "vetoed", "veto_messages": the body's lists (_lists)} from a
    statement page, or None when it has no publication time. The signing
    date is the body's own ("On Monday, November 23, 2026, the President
    signed into law:"); a veto message states none before its close, nor
    does a batch's "The President signed into law:", so their date is the
    day it was published, in Eastern time."""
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
    signed = action in ("signed", "batch") and _SIGNED_ON_RE.search(" ".join(root.text_content().split()))
    if signed:
        try:
            day = datetime.strptime(signed.group(1), "%B %d, %Y").date()
        except ValueError:
            pass
    return {"published": published, "date": day, **_lists(root)}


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
    return statement_from(entry, parsed)


async def fetch_statement_at(client: httpx.AsyncClient, url: str) -> dict | None:
    """fetch_statement for a statement named by its address alone, the
    listing entry read from the page's own headline: for posting one the
    listing no longer holds (scripts/post_missed_white_house_statements.py).
    None when the page can't be read or its headline is no signing or veto."""
    page = await fetch_text_with_retry(
        client, _rate_limiter, url, "White House statement", timeout=_TIMEOUT_S, retries=_RETRIES,
    )
    if page is None:
        return None
    entry = entry_for(url, headline(page) or "")
    if entry is None:
        logger.warning("White House page %s is no signing or veto statement: skipped", url)
        return None
    parsed = parse_statement(page, entry["action"])
    if parsed is None:
        logger.warning("White House statement %s has no publication time: skipped", url)
        return None
    return statement_from(entry, parsed)


def headline(page_html: str) -> str | None:
    """A statement page's headline, its first <h1>, the title the listing
    links it by."""
    try:
        root = lxml_html.fromstring(page_html)
    except (ValueError, lxml_html.etree.ParserError):
        return None
    h1 = root.xpath("//h1")
    return " ".join(h1[0].text_content().split()) if h1 else None


def statement_from(entry: dict, parsed: dict) -> dict | None:
    """A listing entry and its parsed page -> {**entry, "published" (naive
    UTC), "date", "signed", "vetoed", "veto_messages"}, or None for a batch
    whose list doesn't hold what its title counts. A one-statement-per-bill
    page names its measures in its title; a veto message has no list."""
    action = entry["action"]
    if action == "batch":
        signed, vetoed = parsed["signed"], parsed["vetoed"]
        counts = entry["counts"]
        if (len(signed), len(vetoed)) != (counts["signed"], counts["vetoed"]):
            logger.warning("White House statement %s lists %d signed and %d vetoed, its title %d and %d: skipped",
                           entry["url"], len(signed), len(vetoed), counts["signed"], counts["vetoed"])
            return None
    elif action == "signed":
        signed, vetoed = entry["bills"], []
    else:
        signed, vetoed = [], entry["bills"]
    # Naive UTC, the clock utcnow() keeps.
    return {**entry, "published": parsed["published"].replace(tzinfo=None), "date": parsed["date"],
            "signed": signed, "vetoed": vetoed,
            "veto_messages": {b: u for b, u in parsed.get("veto_messages", {}).items() if b in vetoed}}
