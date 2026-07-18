"""SQLite 초기화 + 마이그레이션.

스키마는 docs/DESIGN.md §5 그대로. 마이그레이션은 PRAGMA user_version 기반:
MIGRATIONS[i]는 user_version == i 인 DB에 적용되어 user_version을 i+1로 올린다.
스키마 변경은 기존 항목 수정이 아니라 MIGRATIONS 끝에 새 스크립트 추가로만 한다.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

DEFAULT_DB_PATH = Path("triage.db")

# status/axis/source/verdict 허용값은 전부 CHECK 제약으로 강제 (DESIGN.md §5)
MIGRATIONS: list[str] = [
    # v0 -> v1: 초기 스키마
    """
    CREATE TABLE ideas (
        id               INTEGER PRIMARY KEY AUTOINCREMENT,
        raw_text         TEXT NOT NULL,
        problem          TEXT,
        methods          TEXT,
        experiments      TEXT,
        purpose          TEXT,
        mechanism        TEXT,
        evaluation       TEXT,
        application      TEXT,
        resources_needed TEXT,
        seed_papers      TEXT,  -- JSON array of arXiv IDs
        target           TEXT,
        status           TEXT NOT NULL DEFAULT 'draft'
                         CHECK (status IN ('draft','surveyed','evaluated','go','pivot','killed','done')),
        created_at       TEXT NOT NULL DEFAULT (datetime('now'))
    );

    CREATE TABLE papers (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        s2_id    TEXT UNIQUE NOT NULL,
        title    TEXT NOT NULL,
        abstract TEXT,
        year     INTEGER,
        url      TEXT
    );

    CREATE TABLE idea_papers (
        idea_id    INTEGER NOT NULL REFERENCES ideas(id),
        paper_id   INTEGER NOT NULL REFERENCES papers(id),
        source     TEXT NOT NULL CHECK (source IN ('keyword','snippet','seed','augment')),
        embed_sim  REAL,
        facet_rank INTEGER,  -- NULL이면 top-k 밖
        PRIMARY KEY (idea_id, paper_id)
    );

    CREATE TABLE evaluations (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        idea_id      INTEGER NOT NULL REFERENCES ideas(id),
        axis         TEXT NOT NULL CHECK (axis IN ('soundness','contribution','novelty','feasibility')),
        payload_json TEXT NOT NULL,
        model        TEXT NOT NULL,
        created_at   TEXT NOT NULL DEFAULT (datetime('now'))
    );

    CREATE TABLE decisions (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        idea_id    INTEGER NOT NULL REFERENCES ideas(id),
        verdict    TEXT NOT NULL CHECK (verdict IN ('go','pivot','kill')),
        reason     TEXT NOT NULL,
        decided_at TEXT NOT NULL DEFAULT (datetime('now'))
    );

    CREATE TABLE experiments (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        idea_id       INTEGER NOT NULL REFERENCES ideas(id),
        scaffold_path TEXT,
        result_text   TEXT,
        verdict       TEXT CHECK (verdict IN ('proceed','pivot','kill')),
        created_at    TEXT NOT NULL DEFAULT (datetime('now'))
    );

    CREATE TABLE novelty_examples (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        idea_text   TEXT NOT NULL,
        papers_json TEXT NOT NULL,
        label       TEXT NOT NULL CHECK (label IN ('novel','not_novel')),
        reasoning   TEXT NOT NULL
    );

    -- 모든 LLM 호출 로깅 (디버깅/비용 추적, DESIGN.md 규칙)
    CREATE TABLE llm_calls (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        prompt_id  TEXT NOT NULL,   -- P1~P8
        model      TEXT NOT NULL,
        input_hash TEXT NOT NULL,   -- sha256(입력 프롬프트 + 스키마)
        output     TEXT,            -- 원문 응답 (파싱 실패분도 남긴다)
        ok         INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    """,
    # v1 -> v2: experiments가 원문이 아니라 LLM 제안인지 표시 (P1 inferred 플래그)
    """
    ALTER TABLE ideas ADD COLUMN experiments_inferred INTEGER NOT NULL DEFAULT 0;
    """,
    # v2 -> v3: source에 'fixture' 허용 (오프라인 검증용 — SQLite는 CHECK 수정 불가라 재생성)
    """
    ALTER TABLE idea_papers RENAME TO idea_papers_old;
    CREATE TABLE idea_papers (
        idea_id    INTEGER NOT NULL REFERENCES ideas(id),
        paper_id   INTEGER NOT NULL REFERENCES papers(id),
        source     TEXT NOT NULL CHECK (source IN ('keyword','snippet','seed','augment','fixture')),
        embed_sim  REAL,
        facet_rank INTEGER,
        PRIMARY KEY (idea_id, paper_id)
    );
    INSERT INTO idea_papers SELECT * FROM idea_papers_old;
    DROP TABLE idea_papers_old;
    """,
    # v3 -> v4: 비동기 작업 큐 (APScheduler 워커/분리 프로세스가 소비)
    """
    CREATE TABLE jobs (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        idea_id     INTEGER REFERENCES ideas(id),
        kind        TEXT NOT NULL,   -- survey | eval | test
        params      TEXT,            -- JSON (eval axis, fixture 경로 등)
        status      TEXT NOT NULL DEFAULT 'queued'
                    CHECK (status IN ('queued','running','done','failed')),
        error       TEXT,
        created_at  TEXT NOT NULL DEFAULT (datetime('now')),
        finished_at TEXT
    );
    """,
    # v4 -> v5: 영어 초록 저장 (P2 생성물 재사용 — 재생성 비용 절약 + 표현 일관성, DESIGN §3 규칙 6)
    """
    ALTER TABLE ideas ADD COLUMN english_abstract TEXT;
    """,
    # v5 -> v6: 영어 facet 저장 — P7 novelty 판정 입력은 ICL 예시와 형식을 맞춰 영어 사용
    """
    ALTER TABLE ideas ADD COLUMN purpose_en TEXT;
    ALTER TABLE ideas ADD COLUMN mechanism_en TEXT;
    ALTER TABLE ideas ADD COLUMN evaluation_en TEXT;
    ALTER TABLE ideas ADD COLUMN application_en TEXT;
    """,
]


def connect(db_path: str | Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """연결을 열고 필요한 마이그레이션을 전부 적용해서 반환한다."""
    # timeout: 다중 프로세스(큐/백테스트) 동시 쓰기 대비.
    # check_same_thread=False: FastAPI 스레드풀에서 의존성 생성/정리가 다른 스레드일 수 있음
    # (요청당 연결 1개, 동시 공유 없음 — 순차 사용이라 안전).
    conn = sqlite3.connect(str(db_path), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    for i in range(version, len(MIGRATIONS)):
        with conn:
            conn.executescript(MIGRATIONS[i])
            conn.execute(f"PRAGMA user_version = {i + 1}")


def title_of(row: sqlite3.Row) -> str:
    """아이디어 행의 표시용 제목 — problem(없으면 raw_text) 첫 문장 100자 truncate.

    API 요약·MCP 요약이 공용으로 사용 (표현 일관성).
    """
    import re

    text = (row["problem"] or row["raw_text"]).replace("\n", " ").strip()
    first = re.split(r"(?<=[.다])\s", text, maxsplit=1)[0]
    return first[:100] + ("…" if len(first) > 100 else "")


def upsert_paper(
    conn: sqlite3.Connection,
    s2_id: str,
    title: str,
    abstract: str | None,
    year: int | None,
    url: str | None,
) -> int:
    """papers에 upsert하고 row id를 반환한다 (s2_id 유니크 기준)."""
    with conn:
        row = conn.execute(
            """
            INSERT INTO papers (s2_id, title, abstract, year, url)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(s2_id) DO UPDATE SET
                title = excluded.title, abstract = excluded.abstract,
                year = excluded.year, url = excluded.url
            RETURNING id
            """,
            (s2_id, title, abstract, year, url),
        ).fetchone()
    return row["id"]


def init_db(db_path: str | Path = DEFAULT_DB_PATH) -> Path:
    """DB 파일을 만들고 스키마를 최신으로 맞춘다."""
    path = Path(db_path)
    connect(path).close()
    return path
