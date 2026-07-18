"""survey fixture 모드 테스트 — 임베딩/LLM은 목킹, 저장·상태 전이를 검증."""

import json
from pathlib import Path

import pytest

from triage import db, survey

FIXTURE = Path(__file__).parent / "fixtures" / "sar_papers.json"


@pytest.fixture
def conn(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    conn.execute(
        "INSERT INTO ideas (raw_text, problem, methods, experiments, "
        "purpose, mechanism, evaluation, application) "
        "VALUES ('raw', 'pr', 'me', 'ex', 'pu', 'mech', 'ev', 'ap')"
    )
    yield conn
    conn.close()


def test_run_survey_fixture_mode_stores_and_transitions(conn, monkeypatch):
    monkeypatch.setattr(
        survey.embed, "filter_top_n",
        lambda text, papers, n=None: [(p, 0.9 - i * 0.01) for i, p in enumerate(papers[:12])],
    )
    monkeypatch.setattr(
        survey.rerank, "facet_rerank",
        lambda conn_, row, papers, **kw: list(reversed(papers))[:10],
    )

    results = survey.run_survey(conn, 1, fixture=FIXTURE)

    assert conn.execute("SELECT status FROM ideas WHERE id=1").fetchone()["status"] == "surveyed"
    rows = conn.execute("SELECT * FROM idea_papers WHERE idea_id=1").fetchall()
    assert len(rows) == 12  # 임베딩 필터 통과분 전체 저장
    assert all(r["source"] == "fixture" for r in rows)
    ranked = [r for r in rows if r["facet_rank"] is not None]
    assert len(ranked) == 10  # top-k만 facet_rank 부여
    assert len(results) == 12


def test_run_survey_missing_idea_raises(conn):
    with pytest.raises(ValueError):
        survey.run_survey(conn, 999, fixture=FIXTURE)


def test_idea_text_prefers_structured_fields(conn):
    row = conn.execute("SELECT * FROM ideas WHERE id=1").fetchone()
    assert survey.idea_text_for_embedding(row) == "pr me ex"


def test_normalize_seed_id_s2_hex_passthrough():
    hex_id = "fbab3cf36d6c4c319cb5f8fc1de2c3b3dd791405"
    assert survey.normalize_seed_id(hex_id) == hex_id  # arXiv: 접두 금지 (404 원인)


def test_normalize_seed_id_modern_arxiv_gets_prefix():
    assert survey.normalize_seed_id("2408.12345") == "arXiv:2408.12345"
    assert survey.normalize_seed_id("2005.11401v2") == "arXiv:2005.11401v2"


def test_normalize_seed_id_known_prefix_passthrough():
    assert survey.normalize_seed_id("arXiv:2408.12345") == "arXiv:2408.12345"
    assert survey.normalize_seed_id("CorpusId:215416146") == "CorpusId:215416146"
    assert survey.normalize_seed_id("DOI:10.1038/nrn3241") == "DOI:10.1038/nrn3241"


def test_normalize_seed_id_invalid_raises():
    with pytest.raises(ValueError, match="인식할 수 없는 seed ID"):
        survey.normalize_seed_id("cs/0112017")  # 구식 arXiv 형식은 미지원 — 명확한 에러


def test_fixture_file_has_15_real_papers():
    papers = json.loads(FIXTURE.read_text("utf-8"))
    assert len(papers) == 15
    assert all(p["s2_id"].startswith("arXiv:") and p["abstract"] for p in papers)
