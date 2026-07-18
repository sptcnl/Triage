"""contribution 파이프라인 테스트 — S2/LLM/임베딩 목킹."""

import json
import re

import pytest

from triage import db, evaluate
from triage.models import (
    CitedStatement,
    ContributionDimensionResult,
    ContributionSynthesis,
    DimComparisonNote,
    DimensionExtraction,
    DimensionItem,
    PairwiseResult,
    Paper,
    PaperScore,
    RelevanceScores,
)

TITLE_SCORES = {"title-A": 5, "title-B": 4, "title-C": 1, "title-D": 4}


@pytest.fixture
def conn(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    monkeypatch.setenv("TRIAGE_DB", str(path))
    conn = db.connect(path)
    conn.execute(
        "INSERT INTO ideas (raw_text, problem, methods, experiments, "
        "purpose, mechanism, evaluation, application, english_abstract) "
        "VALUES ('r', 'p', 'm', 'e', 'pu', 'me', 'ev', 'ap', 'An English abstract.')"
    )
    conn.commit()
    yield conn
    conn.close()


class FakeS2:
    def __init__(self, conn, *args, **kwargs):
        self.conn = conn

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    def _paper(self, letter):
        p = {"s2_id": f"p{letter}", "title": f"title-{letter}", "abstract": f"abs {letter}"}
        return Paper(id=db.upsert_paper(self.conn, **p, year=None, url=None), **p)

    async def paper_search(self, query, limit=20):
        assert all(ord(c) < 128 for c in query), "P6 쿼리는 영어여야 함"
        return [self._paper(x) for x in "ABC"]

    async def recommendations(self, paper_id, limit=20):
        return [self._paper("D")]

    async def references(self, paper_id, limit=50):
        return []


def make_synthesis(paper_ids):
    dim = ContributionDimensionResult(
        name="차원1",
        rationale="근거",
        strengths=[CitedStatement(claim="강점", paper_ids=paper_ids)],
        weaknesses=[CitedStatement(claim="약점", paper_ids=paper_ids)],
        suggestions=["제안"],
    )
    return ContributionSynthesis(dimensions=[dim, dim.model_copy()], summary="요약")


@pytest.fixture
def fake_llm(monkeypatch):
    calls = {"P6a": 0, "P6r": 0, "P6b": 0, "P6c": 0, "p6c_results": [make_synthesis([1])]}

    def fake_call(conn, pid, prompt, model, **kw):
        calls[pid] += 1
        if pid == "P6a":
            return DimensionExtraction(
                dimensions=[
                    DimensionItem(name="차원1", rationale="근거1", search_query_en="query one"),
                    DimensionItem(name="차원2", rationale="근거2", search_query_en="query two"),
                ]
            )
        return calls["p6c_results"][min(calls["P6c"] - 1, len(calls["p6c_results"]) - 1)]

    async def fake_acall(conn, pid, prompt, model, semaphore=None, **kw):
        calls[pid] += 1
        if pid == "P6r":
            found = re.findall(r"\[(\d+)\] (title-\w)", prompt)
            return RelevanceScores(
                papers=[PaperScore(index=int(i), score=TITLE_SCORES[t]) for i, t in found]
            )
        return PairwiseResult(
            comparisons=[
                DimComparisonNote(dimension="차원1", note="겹침/차이"),
                DimComparisonNote(dimension="차원2", note="겹침/차이"),
            ]
        )

    monkeypatch.setattr(evaluate.llm, "call_llm", fake_call)
    monkeypatch.setattr(evaluate.llm, "acall_llm", fake_acall)
    monkeypatch.setattr(evaluate, "S2Client", FakeS2)
    monkeypatch.setattr(
        "triage.embed.filter_top_n",
        lambda text, papers, n=None: [(p, 0.9) for p in papers],
    )
    return calls


def test_eval_contribution_happy_path(conn, fake_llm):
    payload = evaluate.eval_contribution(conn, 1)

    assert fake_llm["P6a"] == 1 and fake_llm["P6c"] == 1
    assert fake_llm["P6r"] == 4  # 차원 2 × (초기 채점 + 재채점)
    assert len(payload.dimensions) == 2
    # score 1인 title-C는 탈락, A/B/D만 (두 차원 동일 → unique 3편)
    assert {p.s2_id for p in payload.papers} == {"pA", "pB", "pD"}
    assert fake_llm["P6b"] == 3  # 논문당 1콜

    row = conn.execute("SELECT * FROM evaluations WHERE axis='contribution'").fetchone()
    assert row is not None
    assert len(json.loads(row["payload_json"])["papers"]) == 3

    links = conn.execute("SELECT source FROM idea_papers WHERE idea_id=1").fetchall()
    assert len(links) == 3 and all(r["source"] == "augment" for r in links)


def test_weaknesses_carry_citations(conn, fake_llm):
    payload = evaluate.eval_contribution(conn, 1)
    for d in payload.dimensions:
        assert d.weaknesses and all(c.paper_ids for c in d.weaknesses)


def test_citation_violation_regenerates_then_drops(conn, fake_llm):
    fake_llm["p6c_results"] = [make_synthesis([99]), make_synthesis([99])]
    payload = evaluate.eval_contribution(conn, 1)
    assert fake_llm["P6c"] == 2  # 재생성 1회
    for d in payload.dimensions:
        assert d.strengths == [] and d.weaknesses == []  # 잔여 위반 드롭
        assert d.suggestions == ["제안"]
