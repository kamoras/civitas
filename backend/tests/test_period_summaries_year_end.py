"""Period summaries across New Year: December is complete only once
January has begun, and the week spanning it has days in both years."""

import json
import re
from datetime import date, timedelta

from app.models import MonthSummary, TimelineEntry, WeekSummary, YearSummary
from app.pipeline.analyze import action_center as ac


def _entries(db, dates):
    for d in dates:
        db.add(TimelineEntry(date=d, title=f"Story {d}", summary="", policy_areas=json.dumps(["Economy"])))
    db.commit()


def test_december_is_summarized_in_january(db_session, monkeypatch):
    labels = []

    def fake(label, entries, cache_key, db):
        labels.append((label, len(entries)))
        return {"summary": "", "topAreas": []}

    monkeypatch.setattr(ac, "_generate_period_summary", fake)
    _entries(db_session, ["2025-12-10", "2025-12-29", "2025-12-31", "2026-01-02", "2026-01-03"])
    ac.generate_period_summaries("2026-01-06", db_session)

    december = db_session.query(MonthSummary).filter_by(year=2025, month=12).one()
    assert december.entry_count == 3
    assert ("December 2025", 3) in labels
    # January is still under way.
    assert db_session.query(MonthSummary).filter_by(year=2026, month=1).count() == 0

    # 2025-12-29 .. 2026-01-04 is ISO week 1 of 2026, written from all its days.
    week = db_session.query(WeekSummary).filter_by(year=2026, week_num=1).one()
    assert (week.start_date, week.end_date, week.entry_count) == ("2025-12-29", "2026-01-04", 4)

    # A second pass writes nothing new.
    labels.clear()
    ac.generate_period_summaries("2026-01-06", db_session)
    assert labels == []


def test_a_years_summary_reads_the_whole_year(db_session, monkeypatch):
    """It read the first 30 entries: 2026's would have ended in May."""
    prompts = {}

    def fake_llm(*, user_prompt, cache_key, **_):
        prompts[tuple(cache_key.values())] = user_prompt
        return {"summary": "", "topAreas": ["Sampled"]}

    monkeypatch.setattr(ac, "call_llm", fake_llm)
    first = date(2026, 4, 27)
    days = [(first + timedelta(days=i)).isoformat() for i in range((date(2026, 12, 31) - first).days + 1)]
    _entries(db_session, days)
    ac.generate_period_summaries("2027-01-01", db_session)

    def read(*key):
        return re.findall(r"^- \[(\S+)\]", prompts[key], re.MULTILINE)

    year = read("year", 2026)
    assert (year[0], year[-1], len(year)) == ("2026-04-27", "2026-12-31", 31)
    assert len(set(year)) == 31
    assert {d[:7] for d in year} == {f"2026-{m:02d}" for m in range(4, 13)}
    # A month is read whole, its 31st day included.
    assert read("month", 2026, 10) == [d for d in days if d.startswith("2026-10")]

    # The areas are counted over every entry, not taken from the sample.
    assert json.loads(db_session.query(YearSummary).one().top_policy_areas) == ["Economy"]
