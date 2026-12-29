"""The academic records the justice appointer estimate reads (justice_loyalty.py).

- The Supreme Court Database (Spaeth, Epstein, Martin et al.,
  scdb.la.psu.edu): every justice's vote in every orally argued case, with
  each case's lead parties and who won. Its newest release is found on the
  data archive page every run and read once.
- The Federal Judicial Center's directory of Article III judges
  (fjc.gov): each justice's nomination, commission and end of service. The
  appointing president is whoever held office on the nomination date, from
  the presidents' own terms, so no president's name is matched.
- Martin-Quinn scores (mqscores.wustl.edu): each justice's position per
  term, shown on the scorecard, not scored.

A fetch that fails returns None, and the caller keeps what it stored last:
an unreachable source is not a justice who cast no votes.
"""

import csv
import io
import logging
import re
import zipfile
from datetime import datetime

import httpx
from sqlalchemy.orm import Session

from app.models import ApiCache
from app.pipeline.analyze.justice_loyalty import Vote
from app.pipeline.cache import api_cache_get, api_cache_set
from app.pipeline.fetch.http_utils import fetch_with_retry
from app.pipeline.rate_limiter import RateLimiter
from app.time_utils import utcnow

logger = logging.getLogger(__name__)

SCDB_ARCHIVE = "https://scdb.la.psu.edu/data/"
FJC_JUDGES = "https://www.fjc.gov/sites/default/files/history/judges.csv"
# mqscores.wustl.edu's Cloudflare challenges a User-Agent carrying an
# address, Civitas's own included (measured 2026-10-25); the shared client
# sends the host's measured exception (contact.HOST_USER_AGENTS).
MQ_JUSTICES = "https://mqscores.wustl.edu/media/{year}/justices.csv"

_CACHE_TIER = "justice_records"
_SCDB_KEY = "scdb-v2-"
_SCDB_TTL_HOURS = 24 * 365
# The terms whose stored case votes the Database supplied (store_scdb_terms).
_SCDB_TERMS_KEY = "scdb-record-terms"
# v2 rows carry the credible interval; a v1 entry (position only) is read
# again rather than served for a week without it.
_MQ_CACHE_KEY = "martin-quinn-v2"
_rate_limiter = RateLimiter(rps=1.0)

_RELEASE_RE = re.compile(r"https://scdb\.la\.psu\.edu/data/(\d{4})-release-(\d{2})/")
_DOWNLOAD_RE = re.compile(r'<a[^>]+href="(https://scdb\.la\.psu\.edu/\?jet_download=[0-9a-f]+)"[^>]*>(.*?)</a>', re.S)
_SCDB_COLUMNS = {"justiceName", "voteId", "dateDecision", "term", "decisionType",
                 "petitioner", "respondent", "partyWinning", "majority",
                 "caseId", "docket", "caseName", "justice", "vote", "opinion",
                 "majOpinWriter", "majVotes", "minVotes"}
# Orally argued cases, the Database's own unit for a term's decisions: an
# opinion of the Court (1), a per curiam after argument (6) or a judgment
# of the Court (7).
_ARGUED_DECISIONS = {"1", "6", "7"}
# Terms of case votes kept for the scorecard's record (the same window the
# Oyez fetch reads, justice_votes.fetch_case_votes).
RECENT_TERMS = 4
# Orally argued, signed decisions: an opinion of the Court (1) or a
# judgment of the Court (7), as Epstein & Posner count them.
_SIGNED_DECISIONS = {"1", "7"}
# The Database's codes for the federal government as a party: 1 (the
# Attorney General), 27 (the United States) and its federal block. Learned
# from Epstein & Posner's hand-coded cases, 1946-2001, and checked on
# 2002-2014 (docs/research/justice-scores.md).
_GOVERNMENT_CODES = (1, 27)
_FEDERAL_BLOCK = range(300, 421)


def _government(code: str) -> bool:
    try:
        n = int(float(code))
    except (TypeError, ValueError):
        return False
    return n in _GOVERNMENT_CODES or n in _FEDERAL_BLOCK


def _iso(date: str) -> str | None:
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(date.strip(), fmt).strftime("%Y-%m-%d")
        except (ValueError, AttributeError):
            continue
    return None


async def _get(client: httpx.AsyncClient, url: str, label: str, **kwargs) -> httpx.Response | None:
    return await fetch_with_retry(
        client, _rate_limiter, "GET", url, retry_on_4xx=False, log_label=label, timeout=120.0, **kwargs,
    )


def scdb_president_votes(rows) -> tuple[list[tuple[Vote, int]], set[str], int]:
    """((vote, term) for every vote in a case with the federal government on
    exactly one side, the justices voting in the newest term, that term)
    from the Database's justice-centered rows."""
    votes: list[tuple[Vote, int]] = []
    newest: dict[int, set[str]] = {}
    for r in rows:
        try:
            term = int(r["term"])
        except (TypeError, ValueError):
            continue
        newest.setdefault(term, set()).add(r["justiceName"])
        if r["decisionType"] not in _SIGNED_DECISIONS or r["partyWinning"] not in ("0", "1") or r["majority"] not in ("1", "2"):
            continue
        pet, resp = _government(r["petitioner"]), _government(r["respondent"])
        date = _iso(r["dateDecision"])
        if pet == resp or date is None:
            continue
        petitioner_won, in_majority = r["partyWinning"] == "1", r["majority"] == "2"
        votes.append((Vote(
            justice=r["justiceName"], date=date, government_petitioner=pet,
            for_government=(petitioner_won == in_majority) if pet else (petitioner_won != in_majority),
        ), term))
    last = max(newest) if newest else 0
    return votes, newest.get(last, set()), last


def _int(value: str) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def scdb_case_votes(rows, first_term: int) -> list[list]:
    """Each justice's vote in each orally argued case from `first_term` on:
    [case id, docket, case name, term, decided, justice name, side,
    opinion, majority votes, minority votes]. side is "majority" or
    "minority"; opinion "majority", "dissent", "concurrence" or "none",
    the shape justice_votes.fetch_case_votes reads from Oyez. A justice not
    participating (no majority code) has no row."""
    out: dict[tuple[str, str], list] = {}
    for r in rows:
        term = _int(r["term"])
        decided = _iso(r["dateDecision"])
        if term < first_term or r["decisionType"] not in _ARGUED_DECISIONS or r["majority"] not in ("1", "2") or not decided:
            continue
        side = "majority" if r["majority"] == "2" else "minority"
        opinion = "none"
        if r["opinion"] in ("2", "3"):  # wrote or joined in writing an opinion
            if side == "minority":
                opinion = "dissent"
            elif r["vote"] in ("3", "4") or r["justice"] != r["majOpinWriter"]:
                opinion = "concurrence"
            else:
                opinion = "majority"
        out[(r["caseId"], r["justiceName"])] = [
            r["caseId"], r["docket"].strip(), r["caseName"], term, decided, r["justiceName"],
            side, opinion, _int(r["majVotes"]), _int(r["minVotes"]),
        ]
    return list(out.values())


def store_scdb_terms(db: Session, terms: set[int]) -> None:
    """Which terms of the stored voting record came from the Database this
    run: none on a run that could not read it, whatever release an earlier
    one measured the appointer estimate from."""
    api_cache_set(db, _CACHE_TIER, _SCDB_TERMS_KEY, {"terms": sorted(terms)}, normal_ttl_hours=_SCDB_TTL_HOURS)


def scdb_terms(db: Session) -> set[int]:
    stored = api_cache_get(db, _CACHE_TIER, _SCDB_TERMS_KEY, max_age_hours=_SCDB_TTL_HOURS)
    return set((stored or {}).get("terms") or [])


def _newest_cached_scdb(db: Session) -> dict | None:
    """The newest release already read, for a run that can't read the list
    of releases: a release never changes once published."""
    keys = [k for (k,) in db.query(ApiCache.cache_key).filter(
        ApiCache.tier == _CACHE_TIER, ApiCache.cache_key.startswith(_SCDB_KEY, autoescape=True))]
    # "scdb-v2-2026-01": the year and the two-digit number sort as text.
    for key in sorted(keys, reverse=True):
        if (cached := api_cache_get(db, _CACHE_TIER, key, max_age_hours=_SCDB_TTL_HOURS)) is not None:
            return cached
    return None


async def fetch_scdb(client: httpx.AsyncClient, db: Session) -> dict | None:
    """The newest release's president-case votes: {"release", "term",
    "current": [justiceName], "votes": [[justice, date, government
    petitioner, for government, term], ...], "cases": scdb_case_votes for
    the last RECENT_TERMS + 1 terms}. When the archive can't be read, the
    newest release already cached. None when there is none, when the
    release page or its download can't be read, or when the file isn't the
    justice-centered data it should be."""
    archive = await _get(client, SCDB_ARCHIVE, "SCDB archive")
    if archive is None:
        cached = _newest_cached_scdb(db)
        logger.warning("SCDB: the archive %s could not be read; %s", SCDB_ARCHIVE,
                       f"using the cached {cached['release']}" if cached else "no release is cached")
        return cached
    releases = sorted({(int(y), int(n)) for y, n in _RELEASE_RE.findall(archive.text)})
    if not releases:
        logger.warning("SCDB: no release found on %s", SCDB_ARCHIVE)
        return None
    year, number = releases[-1]
    label = f"{year} Release {number:02d}"
    cached = api_cache_get(db, _CACHE_TIER, f"{_SCDB_KEY}{year}-{number:02d}", max_age_hours=_SCDB_TTL_HOURS)
    if cached is not None:
        return cached
    page = await _get(client, f"{SCDB_ARCHIVE}{year}-release-{number:02d}/", f"SCDB {label}")
    if page is None:
        return None
    # The page lists the case-centered downloads, then the justice-centered
    # ones under their own heading; the justice-centered CSV organized by
    # citation is the first CSV-by-citation link after that heading.
    section = page.text.rfind("Justice Centered")
    link = next((
        href for href, text in _DOWNLOAD_RE.findall(page.text[section:])
        if "CSV" in text and "Citation" in re.sub(r"<[^>]+>", " ", text)
    ), None) if section >= 0 else None
    if link is None:
        logger.warning("SCDB %s: justice-centered CSV link not found", label)
        return None
    download = await _get(client, link, f"SCDB {label} download")
    if download is None:
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(download.content)) as z:
            name = next(n for n in z.namelist() if n.endswith(".csv") and "justiceCentered" in n)
            reader = csv.DictReader(io.StringIO(z.read(name).decode("latin-1")))
            if not _SCDB_COLUMNS <= set(reader.fieldnames or ()):
                logger.warning("SCDB %s: unexpected columns %s", label, reader.fieldnames)
                return None
            rows = list(reader)
            votes, current, term = scdb_president_votes(rows)
            # One term more than the window: the cached release outlives a
            # calendar year, and the caller picks the window by the clock.
            cases = scdb_case_votes(rows, term - RECENT_TERMS)
    except (zipfile.BadZipFile, StopIteration, KeyError):
        logger.warning("SCDB %s: the download is not the justice-centered data", label, exc_info=True)
        return None
    result = {
        "release": label, "term": term, "current": sorted(current),
        "votes": [[v.justice, v.date, v.government_petitioner, v.for_government, t] for v, t in votes],
        "cases": cases,
    }
    api_cache_set(db, _CACHE_TIER, f"{_SCDB_KEY}{year}-{number:02d}", result, normal_ttl_hours=_SCDB_TTL_HOURS)
    return result


def _display_name(r: dict) -> str:
    """"John G. Roberts, Jr." from the directory's name fields."""
    middle = (r.get("Middle Name") or "").strip()
    parts = [(r.get("First Name") or "").strip(), f"{middle[0]}." if middle else "", (r.get("Last Name") or "").strip()]
    name = " ".join(p for p in parts if p)
    suffix = (r.get("Suffix") or "").strip()
    return f"{name}, {suffix}" if suffix else name


def fjc_appointments(rows) -> list[dict]:
    """Every Supreme Court appointment in the FJC directory: {"last",
    "first", "nominated", "from", "until", "nid", "name", "seat"}, dates
    ISO, `until` None while serving; `name` as the directory spells it
    (first, middle initial, last, suffix) and `seat` its appointment title.
    A justice appointed twice (an associate later made chief) has two."""
    out = []
    for r in rows:
        for i in range(1, 7):
            if r.get(f"Court Type ({i})") != "Supreme Court":
                continue
            nominated = _iso(r.get(f"Nomination Date ({i})") or "") or _iso(r.get(f"Recess Appointment Date ({i})") or "")
            start = _iso(r.get(f"Commission Date ({i})") or "") or _iso(r.get(f"Recess Appointment Date ({i})") or "")
            if nominated is None or start is None:
                continue
            out.append({
                "last": re.sub(r"[^a-z]", "", (r.get("Last Name") or "").lower()),
                "first": (r.get("First Name") or "")[:1].upper(),
                "nominated": nominated, "from": start,
                "until": _iso(r.get(f"Termination Date ({i})") or ""),
                "nid": r.get("nid") or "",
                "name": _display_name(r),
                "seat": (r.get(f"Appointment Title ({i})") or "").strip() or "Justice",
            })
    return out


# The cached appointments' shape: bumped when fjc_appointments adds a field,
# so a week-old cache without it is read again.
_FJC_CACHE_KEY = "fjc-supreme-court-v2"


async def fetch_fjc(client: httpx.AsyncClient, db: Session) -> list[dict] | None:
    cached = api_cache_get(db, _CACHE_TIER, _FJC_CACHE_KEY, max_age_hours=24 * 7)
    if cached is not None:
        return cached
    resp = await _get(client, FJC_JUDGES, "FJC judges")
    if resp is None:
        return None
    appointments = fjc_appointments(csv.DictReader(io.StringIO(resp.content.decode("utf-8-sig"))))
    if len(appointments) < 100:  # 116 appointments in 2026; far fewer is a changed file
        logger.warning("FJC judges: only %d Supreme Court appointments read", len(appointments))
        return None
    api_cache_set(db, _CACHE_TIER, _FJC_CACHE_KEY, appointments, normal_ttl_hours=24 * 7)
    return appointments


async def fetch_martin_quinn(client: httpx.AsyncClient, db: Session) -> dict[str, list[list]] | None:
    """{justiceName: [[term, position, low, high], ...]} from the newest
    yearly file: the posterior mean and its 95% credible interval
    (post_025, post_975), or [term, position] where the file gives no
    interval. Each year's is published after the term it adds, so the
    newest can be a few years back."""
    cached = api_cache_get(db, _CACHE_TIER, _MQ_CACHE_KEY, max_age_hours=24 * 7)
    if cached is not None:
        return cached
    for year in range(utcnow().year, utcnow().year - 4, -1):
        # A year not yet published is a 404, the normal answer, not an error.
        resp = await _get(client, MQ_JUSTICES.format(year=year), f"Martin-Quinn {year}", no_retry_statuses=(404,))
        if resp is None or "justiceName" not in resp.text[:200]:
            continue
        out: dict[str, list[list]] = {}
        for r in csv.DictReader(io.StringIO(resp.text)):
            try:
                point = [int(r["term"]), round(float(r["post_mn"]), 3)]
            except (KeyError, ValueError):
                continue
            try:
                point += [round(float(r["post_025"]), 3), round(float(r["post_975"]), 3)]
            except (KeyError, TypeError, ValueError):
                pass  # the position stands without its interval
            out.setdefault(r["justiceName"], []).append(point)
        api_cache_set(db, _CACHE_TIER, _MQ_CACHE_KEY, out, normal_ttl_hours=24 * 7)
        return out
    return None
