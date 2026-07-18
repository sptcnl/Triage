"""soundness 파이프라인 테스트 — S2/LLM 목킹, 인용 강제 검증."""

import json

import pytest

from triage import db, evaluate
from triage.models import (
    CitedStatement,
    MethodExtraction,
    MethodItem,
    Paper,
    PaperRelevance,
    RelevanceFilter,
    MethodSoundness,
    SoundnessSynthesis,
)

FAKE_PAPERS = [
    {"s2_id": "pA", "title": "DSen2-CR", "abstract": "SAR-optical fusion cloud removal."},
    {"s2_id": "pB", "title": "GLF-CR", "abstract": "Global-local fusion for cloud removal."},
]


@pytest.fixture
def conn(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    monkeypatch.setenv("TRIAGE_DB", str(path))
    conn = db.connect(path)
    conn.execute(
        "INSERT INTO ideas (raw_text, problem, methods, experiments, english_abstract) "
        "VALUES ('r', 'p', 'm', 'e', 'An English abstract.')"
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

    async def snippet_search(self, text, limit=10):
        assert all(ord(c) < 128 for c in text), "S2 입력은 영어여야 함"
        return [
            Paper(id=db.upsert_paper(self.conn, **p, year=None, url=None), **p)
            for p in FAKE_PAPERS
        ]

    async def paper_search(self, query, limit=10):
        return []


def make_synthesis(paper_ids):
    return SoundnessSynthesis(
        methods=[
            MethodSoundness(
                name="m1",
                support=[CitedStatement(claim="works", paper_ids=paper_ids)],
                contradictions=[],
                suggestions=["tip"],
            )
        ],
        overall_soundness=4,
        summary="ok",
    )


@pytest.fixture
def fake_llm(monkeypatch):
    calls = {"P4": 0, "P4b": 0, "P5": 0, "p5_results": [make_synthesis([1])]}

    def fake_call(conn, pid, prompt, model, **kw):
        calls[pid] += 1
        if pid == "P4":
            return MethodExtraction(
                methods=[
                    MethodItem(name="m1", description_en="LoRA fine-tuning", search_query="lora"),
                    MethodItem(name="m2", description_en="SAR conditioning", search_query="sar"),
                ]
            )
        if pid == "P4b":
            return RelevanceFilter(
                papers=[
                    PaperRelevance(index=1, relevant=True, summary="3문장 요약"),
                    PaperRelevance(index=2, relevant=False),
                ]
            )
        return calls["p5_results"][min(calls["P5"] - 1, len(calls["p5_results"]) - 1)]

    monkeypatch.setattr(evaluate.llm, "call_llm", fake_call)
    monkeypatch.setattr(evaluate, "S2Client", FakeS2)
    return calls


def test_eval_soundness_happy_path(conn, fake_llm):
    payload = evaluate.eval_soundness(conn, 1)

    assert fake_llm["P4"] == 1 and fake_llm["P4b"] == 2 and fake_llm["P5"] == 1
    assert payload.overall_soundness == 4
    assert [p.s2_id for p in payload.papers] == ["pA", "pB"]  # 전역 번호 dedupe

    row = conn.execute("SELECT * FROM evaluations WHERE axis='soundness'").fetchone()
    assert row is not None
    stored = json.loads(row["payload_json"])
    assert stored["papers"][0]["index"] == 1

    links = conn.execute(
        "SELECT source FROM idea_papers WHERE idea_id=1"
    ).fetchall()
    assert {r["source"] for r in links} == {"augment"}


def test_citation_violation_triggers_regeneration(conn, fake_llm):
    fake_llm["p5_results"] = [make_synthesis([99]), make_synthesis([2])]  # 위반 -> 정상
    payload = evaluate.eval_soundness(conn, 1)
    assert fake_llm["P5"] == 2  # 재생성 1회
    assert payload.methods[0].support[0].paper_ids == [2]


def test_persistent_violation_drops_claim(conn, fake_llm):
    fake_llm["p5_results"] = [make_synthesis([99]), make_synthesis([99])]  # 재생성도 위반
    payload = evaluate.eval_soundness(conn, 1)
    assert payload.methods[0].support == []  # 드롭됨
    assert payload.methods[0].suggestions == ["tip"]  # 나머지는 보존


def test_uncited_claim_is_violation():
    result = make_synthesis([])
    assert evaluate._citation_violations(result, 5)


def test_ensure_english_abstract_reuses_stored(conn, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("저장본이 있으면 P2를 호출하면 안 됨")

    monkeypatch.setattr("triage.survey.generate_queries", boom)
    idea = conn.execute("SELECT * FROM ideas WHERE id=1").fetchone()
    assert evaluate.ensure_english_abstract(conn, idea) == "An English abstract."


def test_run_eval_unknown_axis_raises(conn):
    with pytest.raises(NotImplementedError):
        evaluate.run_eval(conn, 1, "vibes")
