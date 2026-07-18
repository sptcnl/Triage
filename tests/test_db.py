"""DB 스키마 생성·제약 테스트."""

import sqlite3

import pytest

from triage import db

EXPECTED_TABLES = {
    "ideas",
    "papers",
    "idea_papers",
    "evaluations",
    "decisions",
    "experiments",
    "novelty_examples",
    "llm_calls",
}


@pytest.fixture
def conn(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    yield conn
    conn.close()


def test_schema_creates_all_tables(conn):
    tables = {
        r["name"]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        if not r["name"].startswith("sqlite_")
    }
    assert EXPECTED_TABLES <= tables


def test_migration_is_idempotent(tmp_path):
    path = tmp_path / "test.db"
    db.connect(path).close()
    conn = db.connect(path)  # 두 번째 연결에서 재적용 시도가 없어야 함
    assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
    conn.close()


def test_idea_default_status_is_draft(conn):
    cur = conn.execute("INSERT INTO ideas (raw_text) VALUES ('테스트 아이디어')")
    row = conn.execute("SELECT status FROM ideas WHERE id = ?", (cur.lastrowid,)).fetchone()
    assert row["status"] == "draft"


@pytest.mark.parametrize(
    "status", ["draft", "surveyed", "evaluated", "go", "pivot", "killed", "done"]
)
def test_all_valid_statuses_accepted(conn, status):
    conn.execute("INSERT INTO ideas (raw_text, status) VALUES ('x', ?)", (status,))


def test_invalid_status_rejected_by_check_constraint(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO ideas (raw_text, status) VALUES ('x', 'in_progress')")


def test_invalid_evaluation_axis_rejected(conn):
    conn.execute("INSERT INTO ideas (raw_text) VALUES ('x')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO evaluations (idea_id, axis, payload_json, model) "
            "VALUES (1, 'vibes', '{}', 'm')"
        )


def test_invalid_paper_source_rejected(conn):
    conn.execute("INSERT INTO ideas (raw_text) VALUES ('x')")
    conn.execute("INSERT INTO papers (s2_id, title) VALUES ('s2:1', 'T')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO idea_papers (idea_id, paper_id, source) VALUES (1, 1, 'google')"
        )


def test_llm_calls_logging_roundtrip(conn):
    conn.execute(
        "INSERT INTO llm_calls (prompt_id, model, input_hash, output) "
        "VALUES ('P7', 'claude-sonnet-5', 'abc123', '{\"label\": \"novel\"}')"
    )
    row = conn.execute("SELECT * FROM llm_calls").fetchone()
    assert row["prompt_id"] == "P7"
    assert row["ok"] == 1
