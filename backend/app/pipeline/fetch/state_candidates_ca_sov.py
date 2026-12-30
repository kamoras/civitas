"""California's certified Statement of Vote for a general election, read
for the certified-results sync (live_results/certified.py).

The Secretary of State publishes the Statement of Vote only once she has
certified the election, on a page of its own under "prior elections"
named by the election's date. The month is spelled both ways: the 2024
general's page is "general-election-nov-5-2024/statement-vote", the 2026
general's "general-election-november-3-2026/statement-vote" (the first
verified 2026-11-04, the second read 2026-12-28), so both names are tried. Elections Code 15501(b) has her
certify by the 38th day after the election; a page still under neither
name after that is a renamed page, not a late one, and is alerted. The page
links one workbook per office, and the Secretary's signed certificate
("15-sov-certificate.pdf" in 2024, "19-sov-certificate.pdf" in 2026), whose
"this 13 day of December, 2024" is the certification date read here. The
2026 certificate is a scan with that line in the image only, so its count is
returned undated, once its text says it certifies this election ("hereby
certify ... the November 3, 2026, General Election"). A certificate whose
text holds neither, or whose date comes before the election, is not this
election's certificate, and is alerted.

Each workbook is one sheet of county rows under each contest's candidate
names (several lines in one cell, "*" marking the incumbent) and their
party codes, closed by a totals row: "District Totals" under each "1st
Congressional District" heading in the House workbook ("25-us-rep-congress"
in 2024, "43-us-rep" in 2026), "State Totals" in the Senate's. The Senate's
full-term and partial-term contests are two workbooks ("19-uss-ft",
"22-uss-pt"); the partial term is the special
election. Write-ins are not in these sheets, so a contest's total is its
listed candidates' sum.
"""

import io
import logging
import re
from datetime import date, datetime, timedelta
from urllib.parse import urljoin

import httpx
import pdfplumber

from app.election_phase import election_today
from app.pipeline.fetch.http_utils import FETCH_HEADERS
from app.pipeline.fetch.state_candidates_common import normalize_party
from app.pipeline.fetch.state_candidates_tabular import xlsx_sheet_rows
from app.pipeline.rate_limiter import RateLimiter

logger = logging.getLogger(__name__)

_rate_limiter = RateLimiter(rps=1.0)

PAGE_URL = "https://www.sos.ca.gov/elections/prior-elections/statewide-election-results/{slug}/statement-vote"
# Which workbook holds which contest, by the end of its file name.
_WORKBOOKS = {
    "us-rep-congress.xlsx": ("H", False),
    "-us-rep.xlsx": ("H", False),
    "uss-ft.xlsx": ("S", False),
    "uss-pt.xlsx": ("S", True),
}
_CERTIFICATE_RE = re.compile(r'href="([^"]*-sov-certificate\.pdf)"')
_CERTIFIED_ON_RE = re.compile(r"this\s+(\d{1,2})(?:st|nd|rd|th)?\s+day\s+of\s+([A-Za-z]+),?\s+(\d{4})")
_DISTRICT_RE = re.compile(r"^(\d+)(?:st|nd|rd|th)\s+Congressional\s+District$")
_TOTALS = ("District Totals", "State Totals")
# Elections Code 15501(b): the Statement of Vote is certified by this day.
CERTIFY_BY = timedelta(days=38)


def page_slugs(election_day: date) -> tuple[str, ...]:
    """The page's names, from the date, the full month first:
    "general-election-november-3-2026", "general-election-nov-3-2026"."""
    tail = f"{election_day.day}-{election_day.year}"
    months = dict.fromkeys((election_day.strftime("%B").lower(), election_day.strftime("%b").lower()))
    return tuple(f"general-election-{month}-{tail}" for month in months)


def read_certificate(pdf) -> str:
    """The certificate's text. A scanned certificate's text layer can stack
    several copies of each letter, each a little apart and in another size,
    which pdfplumber reads as "CCCeeerrr..."; one copy of each is kept."""
    return " ".join(p.dedupe_chars(extra_attrs=()).extract_text() or "" for p in pdf.pages)


def certifies(certificate_text: str, election_day: date) -> bool:
    """Whether the certificate's text certifies `election_day`'s election:
    "hereby certify" and the election's date, "November 3, 2026"."""
    text = " ".join(certificate_text.split())
    named = rf"{election_day.strftime('%B')}\s+{election_day.day},?\s+{election_day.year}"
    return bool(re.search(r"hereby\s+certify", text, re.I) and re.search(named, text, re.I))


def certified_on(certificate_text: str) -> date | None:
    found = _CERTIFIED_ON_RE.search(" ".join(certificate_text.split()))
    if not found:
        return None
    try:
        return datetime.strptime(f"{found.group(1)} {found.group(2)} {found.group(3)}", "%d %B %Y").date()
    except ValueError:
        return None


def workbook_contests(rows: list[list[str]], office: str, special: bool) -> list | None:
    """The contests in one workbook's rows, or None when a block's names,
    parties and totals don't line up."""
    from app.pipeline.fetch.election_results import ContestCount

    contests = []
    district: int | None = None
    names: list[str] | None = None
    parties: list[str] | None = None
    for row in rows:
        head = (row[0] if row else "").strip()
        cells = [c.strip() for c in row[1:]] if row else []
        if found := _DISTRICT_RE.match(head):
            district, names, parties = int(found.group(1)), None, None
            continue
        if not head and any(cells):
            if names is None:
                names = [" ".join(c.replace("*", "").split()) for c in cells if c]
            elif parties is None:
                parties = [c for c in cells if c]
            continue
        if head in _TOTALS and names is not None:
            figures = [c.replace(",", "") for c in cells if c]
            if parties is None or not (len(names) == len(parties) == len(figures)) \
                    or not all(f.isdigit() for f in figures):
                logger.warning("CA Statement of Vote: a %s block's names and totals don't line up", office)
                return None
            if office == "H" and district is None:
                return None
            candidates = [(n, normalize_party(p, ballot_list=True), int(v)) for n, p, v in zip(names, parties, figures)]
            contests.append(ContestCount(office=office, district=district if office == "H" else None,
                                         candidates=candidates, total_votes=sum(v for _, _, v in candidates),
                                         is_special=special))
            names = parties = None
    return contests


async def _get(client: httpx.AsyncClient, url: str):
    await _rate_limiter.acquire()
    return await client.get(url, headers=FETCH_HEADERS, timeout=90.0, follow_redirects=True)


async def fetch_certified_general(client: httpx.AsyncClient, election_day: date, state: str, source: dict):
    """California's certified federal count for `election_day`'s general,
    or None while no Statement of Vote is published for it."""
    from app.pipeline.fetch.election_results import FeedUnreadable, StateCount

    for slug in page_slugs(election_day):
        page_url = PAGE_URL.format(slug=slug)
        try:
            page = await _get(client, page_url)
        except httpx.HTTPError as exc:
            raise FeedUnreadable(f"{state} Statement of Vote page could not be read") from exc
        if page.status_code != 404:
            break
    if page.status_code == 404:
        if election_today() > election_day + CERTIFY_BY:
            raise FeedUnreadable(f"{state} Statement of Vote page is under neither name it is looked for by, "
                                 "past the day the law has it certified")
        return None
    if page.status_code != 200:
        raise FeedUnreadable(f"{state} Statement of Vote page answered {page.status_code}")
    certificate = _CERTIFICATE_RE.search(page.text)
    if certificate is None:
        return None
    try:
        cert = await _get(client, urljoin(page_url, certificate.group(1)))
        cert.raise_for_status()
        with pdfplumber.open(io.BytesIO(cert.content)) as pdf:
            text = read_certificate(pdf)
    except (httpx.HTTPError, ValueError) as exc:
        raise FeedUnreadable(f"{state} Statement of Vote certificate could not be read") from exc
    on = certified_on(text)
    if on is not None and on <= election_day:
        raise FeedUnreadable(f"{state} Statement of Vote certificate is dated {on}, not after the election")
    if on is None:
        # The 2026 certificate is a scan whose text layer leaves out the
        # signed date line. Its count is stored undated, and dated by its
        # first read (certified.py), once the text certifies this election.
        if not certifies(text, election_day):
            raise FeedUnreadable(f"{state} Statement of Vote certificate neither states a date nor certifies "
                                 "this election in its text")
        logger.warning("%s Statement of Vote certificate states no date in its text", state)
    contests = []
    for href in dict.fromkeys(re.findall(r'href="([^"]*\.xlsx)"', page.text)):
        kind = next((v for k, v in _WORKBOOKS.items() if href.endswith(k)), None)
        if kind is None:
            continue
        try:
            book = await _get(client, urljoin(page_url, href))
            book.raise_for_status()
        except httpx.HTTPError as exc:
            raise FeedUnreadable(f"{state} Statement of Vote workbook {href} could not be read") from exc
        rows = xlsx_sheet_rows(book.content)
        found = workbook_contests(rows, *kind) if rows else None
        if found is None:
            raise FeedUnreadable(f"{state} Statement of Vote workbook {href} could not be read whole")
        contests.extend(found)
    if not contests:
        raise FeedUnreadable(f"{state} Statement of Vote held no federal contest this reader could read")
    return StateCount(source_name=source.get("source_name") or "California Secretary of State", page_url=page_url,
                      official=True, unit_label="counties", contests=contests, certified_on=on)
