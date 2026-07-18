"""P3 facet 기반 LLM 재순위 — RankGPT 슬라이딩 윈도우 (DESIGN.md §2.2 STEP 2-2).

임베딩 유사도 내림차순 목록을 받아, 목록 끝(관련성 낮은 쪽)에서 시작하는 윈도우를
step씩 앞으로 밀며 윈도우 내부를 LLM으로 재정렬한다. 관련 논문이 뒤에 묻혀 있어도
윈도우가 겹치며 앞으로 끌어올려진다. INC ablation상 이 단계는 생략 불가
(제거 시 accuracy 89.66% -> 13.79%).
"""

from __future__ import annotations

import logging
import sqlite3

from . import config, llm
from .models import Paper, WindowRanking

logger = logging.getLogger("triage.rerank")


def clean_ranking(ranking: list[int], n: int) -> list[int]:
    """LLM 출력 방어: 1..n 범위 밖·중복 제거, 누락 번호는 원래 순서로 뒤에 붙임."""
    seen: set[int] = set()
    cleaned = [i for i in ranking if 1 <= i <= n and not (i in seen or seen.add(i))]
    cleaned += [i for i in range(1, n + 1) if i not in seen]
    return cleaned


def _window_prompt(template: str, idea_row: sqlite3.Row, chunk: list[Paper]) -> str:
    papers_block = "\n\n".join(
        f"[{i + 1}] {p.title}\n{p.abstract}" for i, p in enumerate(chunk)
    )
    prompt = template
    for facet in ("purpose", "mechanism", "evaluation", "application"):
        prompt = prompt.replace("{" + facet + "}", idea_row[facet] or "(미상)")
    return prompt.replace("{papers}", papers_block)


def facet_rerank(
    conn: sqlite3.Connection,
    idea_row: sqlite3.Row,
    papers: list[Paper],
    top_k: int | None = None,
    window: int | None = None,
    step: int | None = None,
) -> list[Paper]:
    """papers(임베딩 유사도 내림차순)를 facet 규칙으로 재순위해 top-k 반환."""
    params = config.load_config()["params"]
    top_k = top_k or params.get("top_k", 10)
    window = window or params.get("rerank_window", 10)
    step = step or params.get("rerank_step", 5)

    template = llm.load_prompt("p3_facet_reranker")
    order = list(papers)

    start = max(len(order) - window, 0)
    while True:
        chunk = order[start : start + window]
        result: WindowRanking = llm.call_llm(
            conn, "P3", _window_prompt(template, idea_row, chunk), WindowRanking
        )
        ranking = clean_ranking(result.ranking, len(chunk))
        order[start : start + window] = [chunk[i - 1] for i in ranking]
        logger.info("재순위 윈도우 [%d:%d] 완료", start, start + len(chunk))
        if start == 0:
            break
        start = max(start - step, 0)

    return order[:top_k]
