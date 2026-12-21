"""Site search (app/site_search.py, app/site_search_index.py, app/api/search.py):
identifier parsing, ranking and direct navigation on known items, the index
built from the database, the read path's lightness and its privacy."""

import json
import logging
from dataclasses import replace
import subprocess
import sys
from pathlib import Path

import pytest

from app import site_search, site_search_index
from app.api import search as search_api
from app.main import DropQueryString
from app.models import ActionIssue, Agency, Race, Representative, Senator, SponsoredBill
from app.site_search import answer, identifier_keys, rank
from app.site_search_index import (
    CONTEXT_MAX,
    Entity,
    _clip,
    collect_entities,
    district_code,
    normalize,
    refresh_index,
    stored_fingerprint,
    write_index,
)
from app.time_utils import utcnow

BACKEND = Path(__file__).resolve().parent.parent


# ── Identifiers ──────────────────────────────────────────────────

@pytest.mark.parametrize("q", ["HR 1", "H.R.1", "hr1", "h.r. 1", "H.R. 1"])
def test_bill_numbers_in_every_spelling(q):
    assert "bill:hr.1" in identifier_keys(q)


@pytest.mark.parametrize("q,key", [
    ("S. 2398", "bill:s.2398"),
    ("hjres 12", "bill:hjres.12"),
    ("TX-23", "district:tx-23"),
    ("tx23", "district:tx-23"),
    ("tx 23", "district:tx-23"),
    ("Texas 23rd", "district:tx-23"),
    ("Texas 23", "district:tx-23"),
    ("texas district 23", "district:tx-23"),
    ("AK-AL", "district:ak-al"),
    ("PN123", "pn:pn123"),
    ("pn 123-4", "pn:pn123-4"),
    ("senate roll call 252", "rc:senate:252"),
    ("roll call 99", "rc:99"),
    ("2026-08172", "frdoc:2026-08172"),
    ("FR Doc. 2026-08172", "frdoc:2026-08172"),
    ("89 FR 52508", "fr:89-52508"),
    ("EO 14110", "eo:14110"),
    ("executive order 14110", "eo:14110"),
    ("Proclamation 10914", "proc:10914"),
    ("RIN 1615-AD22", "rin:1615-ad22"),
    ("texas", "state:tx"),
    ("TX", "state:tx"),
])
def test_identifier_keys(q, key):
    assert key in identifier_keys(q)


@pytest.mark.parametrize("q", ["warren", "election map", "", "   ", "hr", "XX-12", "zz 3"])
def test_words_are_not_identifiers(q):
    keys = identifier_keys(q)
    assert not any(k.startswith(("bill:", "district:", "pn:", "rc:")) for k in keys)


def test_district_codes():
    assert district_code("TX", 23) == "TX-23"
    assert district_code("TX", 5) == "TX-5"
    assert district_code("AK", 0) == "AK-AL"


# ── Ranking and direct navigation on known items ─────────────────

def _fixture_entities() -> list[Entity]:
    return [
        Entity("page", "Seat map", "/elections/map?chamber=senate&view=usual", "Elections", 0.8,
               ["election map", "map"]),
        Entity("page", "Calendar", "/elections/calendar", "Elections", 0.8, ["election calendar"]),
        Entity("page", "Archive", "/action?tab=timeline", "Action Center", 0.8, []),
        Entity("page", "Archive", "/elections/archive", "Elections", 0.8, []),
        Entity("member", "Elizabeth Warren", "/politicians/elizabeth-warren", "Senator · D-MA", 1.0),
        Entity("member", "Warren Davidson", "/politicians/warren-davidson", "Representative · R-OH-8", 1.0),
        Entity("member", "Alexandria Ocasio-Cortez", "/politicians/alexandria-ocasio-cortez",
               "Representative · D-NY-14", 1.0),
        Entity("member", "John Smith", "/politicians/john-smith", "Representative · R-TX-1", 1.0),
        Entity("member", "John Smith", "/politicians/john-smith-ny", "Former representative · D-NY-2", 0.4),
        Entity("district", "TX-23", "/politicians/tony-rep", "Texas · represented by Tony Rep (R)", 0.9,
               ["TX 23", "Texas 23rd"], ["district:TX-23"]),
        Entity("race", "TX-23 House race, 2026", "/elections/states/TX#race-2026-HOUSE-TX-23",
               "Texas · on the 2026 ballot", 0.75, ["TX-23 2026", "TX-23 race", "Texas 23rd 2026"],
               ["race:TX-23"]),
        Entity("bill", "H.R. 1", "/congress/bills/HR.1", "One Big Beautiful Bill Act", 0.9,
               ["One Big Beautiful Bill Act"], ["bill:HR.1"]),
        Entity("bill", "H.R. 1 (118th Congress)", "/congress/bills/HR.1?congress=118", "Lower Energy Costs Act",
               0.2, ["Lower Energy Costs Act"], ["bill:HR.1:118"]),
        Entity("agency", "Environmental Protection Agency", "/agencies/environmental-protection-agency",
               "Federal agency", 0.8, ["EPA"], ["abbr:epa"]),
        Entity("agency", "Energy Department", "/agencies/energy-department", "Federal agency", 0.8, ["DOE"]),
        Entity("state", "Texas", "/elections/states/TX", "Texas's ballot", 0.9, ["TX"], ["state:TX"]),
        Entity("document", "EO 14110: Safe AI", "/explore/7", "Executive Order · 2023-10-30", 0.5,
               keys=["eo:14110", "frdoc:2023-24283"], words=False),
    ]


@pytest.fixture
def index(tmp_path):
    path = str(tmp_path / "site_search.db")
    write_index(_fixture_entities(), path, "fp")
    return path


@pytest.mark.parametrize("q,url", [
    ("elizabeth warren", "/politicians/elizabeth-warren"),            # a member's full name
    ("EPA", "/agencies/environmental-protection-agency"),             # an agency by acronym
    ("HR 1", "/congress/bills/HR.1"),                                 # a bill by number: this Congress's
    ("h.r.1", "/congress/bills/HR.1"),
    ("TX-23", "/politicians/tony-rep"),                               # a district code: its member
    ("texas 23rd", "/politicians/tony-rep"),
    ("election map", "/elections/map?chamber=senate&view=usual"),     # a page by another name
    ("calendar", "/elections/calendar"),
    ("2023-24283", "/explore/7"),                                     # an FR document number
    ("EO 14110", "/explore/7"),
    ("texas", "/elections/states/TX"),
    ("TX-23 2026", "/elections/states/TX#race-2026-HOUSE-TX-23"),     # a district and a year: its race
    ("ocasio cortez", "/politicians/alexandria-ocasio-cortez"),
])
def test_known_items_go_straight_to_their_page(index, q, url):
    a = answer(q, index)
    assert a.direct is not None and a.direct.url == url


@pytest.mark.parametrize("q,url", [
    ("hr 1 votes", "/congress/bills/HR.1#votes"),
    ("H.R. 1 vote", "/congress/bills/HR.1#votes"),
    ("hr1 history", "/congress/bills/HR.1#history"),
    ("elizabeth warren donors", "/politicians/elizabeth-warren#funding-independence"),
    ("donors elizabeth warren", "/politicians/elizabeth-warren#funding-independence"),
    ("elizabeth warren holdings", "/politicians/elizabeth-warren#holdings"),
    ("TX-23 donors", "/politicians/tony-rep#funding-independence"),
])
def test_section_words_land_on_the_section(index, q, url):
    a = answer(q, index)
    assert a.direct is not None and a.direct.url == url


@pytest.mark.parametrize("q", [
    "warren",          # two members
    "john smith",      # two members of one name
    "archive",         # two pages of one name
    "warren donors",   # the section is clear, the member isn't
])
def test_ambiguous_queries_list_rather_than_jump(index, q):
    a = answer(q, index)
    assert a.direct is None
    assert len(a.ranked) >= 2


def test_a_bill_number_not_in_the_index_still_opens_its_page(index):
    # Every bill has a page (it reads Congress.gov); the number names it.
    a = answer("H.R. 7008", index)
    assert a.direct is not None and a.direct.url == "/congress/bills/HR.7008"


def test_surname_ranks_the_member_first(index):
    assert rank("davidson", index)[0].url == "/politicians/warren-davidson"


def test_a_typo_still_finds_the_name(index):
    assert rank("elizbeth warren", index)[0].url == "/politicians/elizabeth-warren"
    assert rank("enviromental protection", index)[0].url == "/agencies/environmental-protection-agency"


def test_prefix_finds_names_as_they_are_typed(index):
    assert "/politicians/alexandria-ocasio-cortez" in [h.url for h in rank("alexan", index)[:8]]
    assert rank("environ", index)[0].url == "/agencies/environmental-protection-agency"


def test_nothing_on_file_offers_the_nearest_names(index):
    out = site_search.results("calnedar", path=index)
    if not out["items"]:
        assert out["near"], "an empty result names the closest spellings"
    out = site_search.results("qqqqzzzz", path=index)
    assert out["items"] == [] and out["direct"] is None


def test_results_count_each_kind(index):
    out = site_search.results("warren", path=index)
    kinds = {k["kind"]: k for k in out["kinds"]}
    assert kinds["member"]["count"] == 2
    assert {i["url"] for i in out["items"] if i["kind"] == "member"} == {
        "/politicians/elizabeth-warren", "/politicians/warren-davidson"}


def _doc(i, title="A rule", key=None):
    return {"id": i, "key": key or f"fr-2026-{i:05d}", "title": title, "docType": "Proposed Rule",
            "agencyName": "Food and Drug Administration", "date": "2026-10-01", "commentUrl": "",
            "commentsCloseOn": ""}


def test_results_rank_matches_and_documents_together(index):
    """One list: the hybrid ranker's documents fused by rank with the
    matches, a page both hold once, each item labelled with its kind."""
    asked = []

    def documents(words):
        asked.append(words)
        return {"results": [_doc(7, "EO 14110: Safe AI"), _doc(8, "Warren county grant")],
                "semanticUnavailable": False}

    out = site_search.results("warren", path=index, documents=documents)
    assert asked == ["warren"]
    urls = [i["url"] for i in out["items"]]
    assert "/explore/fr-2026-00008" in urls and "/politicians/elizabeth-warren" in urls
    assert len(urls) == len(set(urls))
    assert {k["kind"] for k in out["kinds"]} >= {"member", "document"}
    doc = next(i for i in out["items"] if i["kind"] == "document")
    assert doc["group"] == "Documents" and "Proposed Rule" in doc["context"]


def test_a_document_carries_its_own_words_for_the_results_more():
    """The hybrid ranker's excerpt, verbatim (matches marked), for the box's
    "More"; a document without one carries an empty string, never a made-up line."""
    with_snip = {**_doc(7), "snippet": "the \x02warren\x03 county grant"}
    out = site_search.fuse([], [with_snip, _doc(8)], site_search.Fusion(k=1.0, document_weight=1.0))
    assert [i["snippet"] for i in out] == ["the \x02warren\x03 county grant", ""]


def test_a_document_in_both_lists_is_listed_once_and_ranked_higher():
    hits = [site_search.Hit("member", "M", "", "/politicians/m", 0.5, ("m",), match=0.9),
            site_search.Hit("document", "Rule", "", "/explore/7", 0.4, ("rule",), match=0.5)]
    f = site_search.Fusion(k=1.0, document_weight=1.0)
    out = site_search.fuse(hits, [_doc(7, "Rule")], f)
    assert [i["url"] for i in out] == ["/explore/fr-2026-00007", "/politicians/m"]


def test_a_weak_match_yields_to_documents_when_fitted_so():
    hits = [site_search.Hit("member", "M", "", "/politicians/m", 0.5, ("m",), match=0.35)]
    f = site_search.Fusion(k=1.0, document_weight=1.0, strong_match=0.6, weak_weight=0.5)
    assert site_search.fuse(hits, [_doc(7)], f)[0]["kind"] == "document"
    f = site_search.Fusion(k=1.0, document_weight=0.5, strong_match=0.0, weak_weight=1.0)
    assert site_search.fuse(hits, [_doc(7)], f)[0]["kind"] == "member"


def test_a_topic_word_never_jumps_to_a_speech_of_that_title(index, db_session):
    """A Record speech titled "Medicare" took a search for "medicare" past
    every Medicare bill to the speech (2026-12). A title match jumps only to a
    document with a comment period, the kind a reader looks up by title."""
    from app.models import ExploreDocument
    from app.pipeline.lexical_index import ensure_lexical_index

    assert ensure_lexical_index(db_session.get_bind()), "FTS5 unavailable"
    common = {"summary": "", "body": "", "date": "2026-07-29"}
    speech = ExploreDocument(doc_type="Senate Floor Speech", source="Congressional Record", title="Medicare",
                             chamber="Senate", **common)
    rule = ExploreDocument(doc_type="Proposed Rule", source="Federal Register", title="Hospice wage index",
                           chamber="Regulatory", comment_url="https://www.regulations.gov/x",
                           comments_close_on="2099-01-01", **common)
    db_session.add_all([speech, rule])
    db_session.commit()

    a = answer("medicare", index, db_session)
    assert a.direct is None
    assert f"/explore/{speech.id}" in [h.url for h in a.ranked]  # still listed
    assert answer("hospice wage index", index, db_session).direct.url == f"/explore/{rule.id}"


def test_a_direct_jump_never_runs_the_document_search(index):
    def documents(_words):
        raise AssertionError("encoded a query that names one page")

    assert site_search.results("EPA", path=index, documents=documents)["direct"]


def test_documents_that_could_not_be_searched_say_so(index):
    out = site_search.results("warren", path=index, documents=lambda _w: None)
    assert out["documentsUnavailable"] is True
    assert {i["kind"] for i in out["items"]} == {"member"}


def test_close_calls_are_offered(index):
    out = site_search.results("john smith", path=index)
    assert out["direct"] is None
    assert {a["url"] for a in out["alternatives"]} == {"/politicians/john-smith", "/politicians/john-smith-ny"}
    # A broad query is a list, not a close call.
    assert site_search.results("agency", path=index)["alternatives"] == []


def test_a_missing_index_says_so(tmp_path):
    with pytest.raises(site_search.SearchUnavailable):
        rank("warren", str(tmp_path / "absent.db"))


# ── The index, built from the database ───────────────────────────

def _seed(db):
    db.add_all([
        Senator(id="elizabeth-warren", name="Elizabeth Warren", state="MA", party="D", is_current=True,
                bioguide_id="W000817"),
        Representative(id="tony-rep", name="Tony Rep", state="TX", district=23, party="R", is_current=True),
        Representative(id="gone-rep", name="Gone Rep", state="OH", district=2, party="R", is_current=False),
        Agency(slug="environmental-protection-agency", fr_id=145, name="Environmental Protection Agency",
               short_name="EPA", synced_at=utcnow()),
        Race(id="2026-HOUSE-TX-23", cycle_year=2026, office="H", state="TX", district=23),
        ActionIssue(date="2026-10-01", rank=1, title="Senate passes stopgap spending bill", is_current=True),
        SponsoredBill(senator_id="elizabeth-warren", bill_id="S.1234", title="Stop Price Gouging Act",
                      congress=119),
    ])
    db.commit()


def test_index_built_from_the_database(db_session, tmp_path):
    _seed(db_session)
    path = str(tmp_path / "site_search.db")
    assert refresh_index(db_session, path) > 0
    assert answer("elizabeth warren", path).direct.url == "/politicians/elizabeth-warren"
    assert answer("EPA", path).direct.url == "/agencies/environmental-protection-agency"
    assert answer("TX-23", path).direct.url == "/politicians/tony-rep"
    assert answer("TX-23 2026", path).direct.url == "/elections/states/TX#race-2026-HOUSE-TX-23"
    assert answer("S 1234", path).direct.url == "/congress/bills/S.1234"
    assert answer("stopgap spending", path).ranked[0].kind == "issue"
    assert answer("election map", path).direct.url.startswith("/elections/map")
    former = [h for h in rank("gone rep", path) if h.url == "/politicians/gone-rep"][0]
    assert former.context.startswith("Former")


def test_index_rebuilds_only_when_its_sources_move(db_session, tmp_path):
    _seed(db_session)
    path = str(tmp_path / "site_search.db")
    assert refresh_index(db_session, path) is not None
    assert refresh_index(db_session, path) is None  # nothing moved
    db_session.add(Senator(id="new-sen", name="New Senator", state="VT", party="I", is_current=True))
    db_session.commit()
    assert refresh_index(db_session, path) is not None
    assert stored_fingerprint(path) is not None


def test_every_site_page_is_indexed(db_session):
    pages = json.loads((BACKEND / "app/data/site_pages.json").read_text())["pages"]
    indexed = {(e.label, e.url) for e in collect_entities(db_session) if e.kind == "page"}
    assert {(p["label"], p["href"]) for p in pages} <= indexed


def test_long_context_lines_are_cut_at_a_word():
    title = "To amend the Internal Revenue Code of 1986 " * 20
    out = _clip(title)
    assert len(out) <= CONTEXT_MAX + 1 and out.endswith("…") and not out[:-1].endswith(" ")
    assert _clip("Short title") == "Short title"


def test_normalize_folds_accents_and_punctuation():
    assert normalize("Núñez, Jr.") == "nunez jr"
    assert normalize("H.R. 1") == "h r 1"
    assert normalize("AT&T") == "at and t"


# ── Read path: no model, no LLM ──────────────────────────────────

def test_read_path_loads_no_model():
    """The autocomplete's module never imports an embedding model or a
    model runtime (AGENTS.md, read path): only the results page's route
    (api/search.py) reaches Explore's hybrid ranker."""
    code = (
        "import sys\n"
        "import app.site_search\n"
        "bad = [m for m in ('sentence_transformers', 'torch', 'transformers') if m in sys.modules]\n"
        "assert not bad, bad\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True,
                          env={"PYTHONPATH": str(BACKEND), "PATH": "/usr/bin:/bin"}, timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]


# ── API ──────────────────────────────────────────────────────────

def test_api_answers_privately_cached(monkeypatch, index, db_session):
    monkeypatch.setattr(site_search, "SITE_SEARCH_DB", index)
    res = search_api.suggest(q="EPA", db=db_session)
    body = json.loads(res.body)
    assert res.headers["cache-control"] == "private, max-age=300"
    assert body["direct"] == "/agencies/environmental-protection-agency"
    assert body["items"][0]["group"] == "Agencies"
    res = search_api.search(q="warren", db=db_session)
    assert json.loads(res.body)["items"][0]["kind"] == "member"
    assert "private" in res.headers["cache-control"]


def test_suggestions_never_encode_but_results_use_the_hybrid_ranker(monkeypatch, index, db_session):
    """The autocomplete stays model-free; the results page's documents come
    from Explore's hybrid ranker (semantic channel included), so it can't
    be swapped for a title match without this failing."""
    monkeypatch.setattr(site_search, "SITE_SEARCH_DB", index)
    calls = []

    def fake_hybrid(db, q, *, limit):
        calls.append(q)
        return {"results": [_doc(9, "Warren rule")], "indexReady": True, "semanticUnavailable": False}

    monkeypatch.setattr(search_api, "hybrid_search", fake_hybrid)
    search_api.suggest(q="warren", db=db_session)
    assert calls == []
    body = json.loads(search_api.search(q="warren", db=db_session).body)
    assert calls == ["warren"]
    assert "/explore/fr-2026-00009" in [i["url"] for i in body["items"]]


def test_api_before_the_index_exists(monkeypatch, tmp_path, db_session):
    monkeypatch.setattr(site_search, "SITE_SEARCH_DB", str(tmp_path / "absent.db"))
    res = search_api.suggest(q="warren", db=db_session)
    assert json.loads(res.body)["unavailable"] is True
    assert res.headers["cache-control"] == "no-store"


# ── Privacy: queries are never logged ────────────────────────────

def test_access_log_drops_query_strings():

    record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                               ("1.2.3.4:5", "GET", "/api/search/suggest?q=elizabeth+warren", "1.1", 200), None)
    assert DropQueryString().filter(record)
    assert "warren" not in record.getMessage()
    assert "/api/search/suggest" in record.getMessage()


def test_calibration_file_is_in_range():
    data = json.loads(site_search.CALIBRATION_PATH.read_text())
    p = site_search.params()
    assert p.direct_floor == data["params"]["direct_floor"]
    assert data["held_out"]["all"]["wrong_direct_rate"] <= 2 * data["wrong_direct_target"]


def test_the_default_index_path_follows_the_data_volume_redirect(db_session):
    """The scheduler calls refresh_index with no path. A default argument
    bound SITE_SEARCH_DB at import, before the tests' redirect, so a test
    that started the scheduler read the real /data volume."""
    assert site_search_index.refresh_index(db_session, force=True) is not None
    assert site_search_index.stored_fingerprint() is not None


def test_the_candidate_pool_is_the_fitted_one(index):
    """pool and enough come from the calibration (scripts/calibrate_site_search.py
    fits them: the smallest that lose no known item's answer), not module
    constants: a pool of one reads one candidate from each index."""
    fitted = site_search.params()
    assert fitted.pool >= 1 and fitted.enough >= 1
    data = json.loads(site_search.CALIBRATION_PATH.read_text())
    assert {"pool", "enough"} <= set(data["params"]) and "list_floor is not fitted" in data["_source"]
    narrow = replace(fitted, pool=1, enough=1)
    _, wide_hits = site_search.gather("john", index, None, fitted)
    _, narrow_hits = site_search.gather("john", index, None, narrow)
    assert len(narrow_hits) < len(wide_hits)


# ── The calibration harness (scripts/calibrate_site_search.py) ───

def _harness():
    import importlib.util
    spec = importlib.util.spec_from_file_location("calibrate_site_search", BACKEND / "scripts" / "calibrate_site_search.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_jump_to_the_probes_own_page_is_right_when_a_bare_titled_document_shares_its_name(tmp_path):
    """#1248: Record speeches titled "Illinois" and "ICE" made the state's and
    the agency's names ambiguous, every jump to their own pages counted as
    wrong, no threshold met the zero-wrong-jumps rule and the refit turned
    direct navigation off. A jump is wrong only when it lands elsewhere."""
    h = _harness()
    path = str(tmp_path / "site_search.db")
    # Found by key only, as every Explore document is: never listed for the
    # word, but its title is in the index's names.
    write_index(_fixture_entities() + [Entity("document", "Texas", "/explore/9", "Congressional Record", 0.5,
                                              words=False)], path, "fp")
    probes = [p for p in h.probes(path, None) if p["type"] == "name" and p["q"] == "Texas"]
    assert probes and probes[0]["ambiguous"]  # the speech shares the name
    p = site_search.params()
    gathered = [(probe, *site_search.gather(probe["q"], path, None, p)) for probe in probes]
    floor, margin = h.fit_direct(gathered, p)
    # Counted as wrong, the jump left no pair passing, and the fit fell back
    # to its no-jump corner (1.0, 0.4).
    assert (floor, margin) != (1.0, 0.4)
    a = answer("Texas", path, None, replace(p, direct_floor=floor, direct_margin=margin))
    assert a.direct is not None and a.direct.url == "/elections/states/TX"
    assert h.wrong_jumps(probes, path, None, replace(p, direct_floor=floor, direct_margin=margin)) == []


def test_a_query_two_probes_share_still_never_jumps(index):
    """Two members called John Smith: each has a probe by the surname, so a
    jump on "smith" is right for one and wrong for the other, and no
    threshold that jumps on it passes."""
    h = _harness()
    probes = [p for p in h.probes(index, None) if p["q"] == "smith"]
    assert {p["url"] for p in probes} == {"/politicians/john-smith", "/politicians/john-smith-ny"}
    p = site_search.params()
    gathered = [(probe, *site_search.gather(probe["q"], index, None, p)) for probe in probes]
    floor, margin = h.fit_direct(gathered, p)
    assert answer("smith", index, None, replace(p, direct_floor=floor, direct_margin=margin)).direct is None


def test_the_harness_compares_the_refit_with_the_copy_in_use(index):
    """The comparison the refresh's acceptance rule reads: per probe, the
    reciprocal rank plus 1 for a right jump; a refit that turns jumping off
    loses on every type that jumped."""
    h = _harness()
    probes = [p for p in h.probes(index, None) if p["k"] == 1]
    current = site_search.params()
    never = replace(current, direct_floor=2.0)
    c = h.compare(probes, index, None, never, current)
    assert c["delta"] < -c["se"]
    assert any(v["delta"] < 0 for v in c["subgroups"].values())
    same = h.compare(probes, index, None, current, current)
    assert same["delta"] == 0 and same["se"] == 0


def test_site_search_reads_the_refreshed_calibration():
    from app import data_refresh
    from app.atomic_write import runtime_data_path
    bundled = site_search.params()
    path = Path(runtime_data_path("site_search_calibration.json"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"params": {"direct_floor": 0.99}}))
    try:
        assert site_search.params().direct_floor == 0.99
    finally:
        path.unlink()
        data_refresh._read_cache.pop("site_search_calibration.json", None)
    assert site_search.params() == bundled


def test_a_members_whole_name_goes_to_the_member_not_a_section(tmp_path):
    """"bill" is Legislative Effectiveness's section word, and "Bill
    Huizenga" jumped to that section of his page (2026-10-23): a query
    that is a page's whole name means the page."""
    path = str(tmp_path / "site_search.db")
    write_index(_fixture_entities() + [Entity("member", "Bill Huizenga", "/politicians/bill-huizenga",
                                              "Representative · R-MI-4", 1.0)], path, "fp")
    a = answer("Bill Huizenga", path)
    assert a.direct is not None and a.direct.url == "/politicians/bill-huizenga"
    # Section words beside a name still land on the section.
    donors = answer("Bill Huizenga donors", path)
    assert donors.direct is not None and donors.direct.url.startswith("/politicians/bill-huizenga#")
