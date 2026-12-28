"""A member's time in a chamber, read from Congress.gov's term list.

Congress.gov lists one term per Congress served, with its start year and,
once it is over, its end year; it gives no dates within a year. So service
is stated as years ("since 2026"), and a gap between two terms (out of the
chamber, then back) is never counted as time served: counting from the
first term alone gave a senator who left in January 2025 and returned in
December 2026 credit for the two years between.

Imports nothing from the app; the pipeline (normalize_members) and the
profile API both read it.
"""

SENATE, HOUSE = "Senate", "House of Representatives"


def _items(record: dict | None) -> list[dict]:
    """A record's terms: the member list nests them under "item"."""
    terms = (record or {}).get("terms") or []
    if isinstance(terms, dict):
        terms = terms.get("item") or []
    return [t for t in terms if isinstance(t, dict)]


def chamber_terms(chamber: str, detail: dict | None, listed: dict | None = None) -> list[dict]:
    """The `chamber` terms of a member's detail record, oldest first, plus
    any in the member-list record (`listed`) that starts later than all of
    them: the detail record can be a few days older. The list's other terms
    are left out where the detail has its own, since the list can fold
    several Congresses into one term and hide a gap."""
    def of(record):
        return [t for t in _items(record) if t.get("chamber") == chamber and t.get("startYear")]

    terms = of(detail)
    newest = max((t["startYear"] for t in terms), default=0)
    terms += [t for t in of(listed) if t["startYear"] > newest]
    return sorted(terms, key=lambda t: t["startYear"])


def service_spans(terms: list[dict], year: int) -> list[tuple[int, int | None]]:
    """[(first year, last year or None while it goes on)], oldest first,
    with back-to-back terms joined. A term with no end year runs to the
    next one, or on; an end year still ahead of `year` is a term under way."""
    spans: list[tuple[int, int | None]] = []
    for t in terms:
        start, end = t["startYear"], t.get("endYear")
        if end is not None and end > year:
            end = None
        if spans and (spans[-1][1] is None or start <= spans[-1][1]):
            first, last = spans[-1]
            if end is None or last is None or end > last:
                spans[-1] = (first, end)
        else:
            spans.append((start, end))
    return spans


def years_served(spans: list[tuple[int, int | None]], year: int) -> int:
    return sum((year if end is None else end) - start for start, end in spans)


def service_line(spans: list[tuple[int, int | None]], chamber: str) -> str | None:
    """"in the Senate since 2026, and 2007 to 2025" for a serving member, or
    None when the record doesn't show them serving now (a record read
    before Congress.gov added the new term)."""
    if not spans or spans[-1][1] is not None:
        return None
    place = "the Senate" if chamber == SENATE else "the House"
    before = ", ".join(f"{a} to {b}" if a != b else f"{a}" for a, b in spans[:-1])
    return f"in {place} since {spans[-1][0]}" + (f", and {before}" if before else "")
