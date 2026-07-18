"""novelty 판정(P7) 테스트 — LLM 목킹, 인용 검증·scope note·ICL 로드 확인."""

import json

import pytest

from triage import db, evaluate
from triage.models import NoveltyLabel, NoveltyPayload

ICL_PAPERS = json.dumps([{"title": "T", "abstract": "A"}], ensure_ascii=False)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    monkeypatch.setenv("TRIAGE_DB", str(path))
    conn = db.connect(path)
    with conn:
        conn.execute(
            "INSERT INTO ideas (raw_text, purpose, mechanism, evaluation, application, "
            "english_abstract, purpose_en, mechanism_en, evaluation_en, application_en) "
            "VALUES ('r', 'pu', 'me', 'ev', 'ap', 'Abs.', 'PU', 'ME', 'EV', 'AP')"
        )
        for i in range(10):
            conn.execute(
                "INSERT INTO papers (s2_id, title, abstract) VALUES (?, ?, ?)",
                (f"s{i}", f"T{i}", f"A{i}"),
            )
            conn.execute(
                "INSERT INTO idea_papers (idea_id, paper_id, source, facet_rank) "
                "VALUES (1, ?, 'keyword', ?)",
                (i + 1, i + 1),
            )
        for label in ("novel", "not_novel"):
            conn.execute(
                "INSERT INTO novelty_examples (idea_text, papers_json, label, reasoning) "
                "VALUES ('예시 아이디어', ?, ?, '근거')",
                (ICL_PAPERS, label),
            )
    yield conn
    conn.close()


def make_payload(reasoning="[1]과 purpose가 다름", closest=(1,)):
    return NoveltyPayload(
        verdict=NoveltyLabel.not_novel, reasoning=reasoning, closest_papers=list(closest)
    )


def test_eval_novelty_stores_and_appends_scope_note(conn, monkeypatch):
    captured = {}

    def fake_call(c, pid, prompt, model, **kw):
        captured["pid"], captured["prompt"] = pid, prompt
        return make_payload()

    monkeypatch.setattr(evaluate.llm, "call_llm", fake_call)
    result = evaluate.eval_novelty(conn, 1)

    assert captured["pid"] == "P7"
    # 영어 facet + abstract + ICL 풀세트 + top-10 주입 확인
    assert "PU" in captured["prompt"] and "Abs." in captured["prompt"]
    assert "예시 아이디어" in captured["prompt"] and "label: not_novel" in captured["prompt"]
    assert "[10] T9" in captured["prompt"]
    assert "{icl_examples}" not in captured["prompt"]
    # scope note 자동 append
    assert result.reasoning.endswith("(top-10 논문 기준 판정)")

    row = conn.execute("SELECT * FROM evaluations WHERE axis='novelty'").fetchone()
    assert json.loads(row["payload_json"])["verdict"] == "not_novel"


def test_novelty_citation_violation_retries(conn, monkeypatch):
    results = [make_payload(reasoning="[99] 인용"), make_payload()]
    calls = {"n": 0}

    def fake_call(c, pid, prompt, model, **kw):
        calls["n"] += 1
        return results[calls["n"] - 1]

    monkeypatch.setattr(evaluate.llm, "call_llm", fake_call)
    result = evaluate.eval_novelty(conn, 1)
    assert calls["n"] == 2
    assert "[1]" in result.reasoning


def test_novelty_persistent_violation_raises(conn, monkeypatch):
    monkeypatch.setattr(
        evaluate.llm, "call_llm",
        lambda c, pid, prompt, model, **kw: make_payload(reasoning="인용 없음"),
    )
    with pytest.raises(RuntimeError, match="인용 위반"):
        evaluate.eval_novelty(conn, 1)


def test_novelty_requires_survey_top10(conn, monkeypatch):
    conn.execute("INSERT INTO ideas (raw_text) VALUES ('no survey')")
    with pytest.raises(RuntimeError, match="top-10"):
        evaluate.eval_novelty(conn, 2)


def test_novelty_requires_icl_examples(conn, monkeypatch):
    conn.execute("DELETE FROM novelty_examples")
    monkeypatch.setattr(
        evaluate.llm, "call_llm", lambda *a, **kw: make_payload()
    )
    with pytest.raises(RuntimeError, match="novelty_examples"):
        evaluate.eval_novelty(conn, 1)
