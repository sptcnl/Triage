"""P3 재순위 로직 테스트 — LLM은 목킹, 슬라이딩 윈도우 병합을 검증."""

import re

import pytest

from triage import db, rerank
from triage.models import Paper, WindowRanking


def test_clean_ranking_filters_out_of_range_and_duplicates():
    assert rerank.clean_ranking([3, 1, 3, 99, 2], 4) == [3, 1, 2, 4]


def test_clean_ranking_appends_missing_in_original_order():
    assert rerank.clean_ranking([], 3) == [1, 2, 3]
    assert rerank.clean_ranking([2], 3) == [2, 1, 3]


@pytest.fixture
def idea_row(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    conn.execute(
        "INSERT INTO ideas (raw_text, purpose, mechanism, evaluation, application) "
        "VALUES ('x', 'pu', 'me', 'ev', 'ap')"
    )
    row = conn.execute("SELECT * FROM ideas WHERE id = 1").fetchone()
    yield conn, row
    conn.close()


def test_sliding_window_bubbles_relevant_paper_from_bottom(idea_row, monkeypatch):
    """임베딩 순위 최하위에 묻힌 최고 관련 논문이 윈도우를 타고 top-1까지 올라와야 한다."""
    conn, row = idea_row
    n = 12
    # 진짜 관련성: paper-11(마지막)이 최고, 나머지는 초기 순서가 곧 관련성 순서
    relevance = {f"paper-{i}": n - i for i in range(n)}
    relevance["paper-11"] = 100
    papers = [
        Paper(id=i, s2_id=f"s{i}", title=f"paper-{i}", abstract="a") for i in range(n)
    ]

    def fake_call(conn_, prompt_id, prompt, output_model, **kw):
        assert prompt_id == "P3"
        titles = re.findall(r"\[\d+\] (paper-\d+)", prompt)
        order = sorted(range(len(titles)), key=lambda i: -relevance[titles[i]])
        return WindowRanking(ranking=[i + 1 for i in order], reasoning="mock")

    monkeypatch.setattr(rerank.llm, "call_llm", fake_call)
    top = rerank.facet_rerank(conn, row, papers, top_k=10, window=10, step=5)

    assert top[0].title == "paper-11"  # 최하위에서 top-1로
    assert [p.title for p in top[1:4]] == ["paper-0", "paper-1", "paper-2"]
    assert len(top) == 10
