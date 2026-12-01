"""The API process's SQLite connections keep a small page cache (database.API_SQLITE_CACHE_MB)."""
import sqlite3

import pytest

from app import database
from app.config import settings


@pytest.mark.parametrize(("role", "cache_mb"), [
    ("api", database.API_SQLITE_CACHE_MB),
    ("worker", database.SQLITE_CACHE_MB),
    ("all", database.SQLITE_CACHE_MB),
])
def test_cache_size_follows_process_role(monkeypatch, role, cache_mb):
    monkeypatch.setattr(settings, "PROCESS_ROLE", role)
    conn = sqlite3.connect(":memory:")
    database._set_sqlite_pragmas(conn, None)
    assert conn.execute("PRAGMA cache_size").fetchone()[0] == -cache_mb * 1000
