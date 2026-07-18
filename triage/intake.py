"""Intake — 자유 텍스트 -> 3요소 + 4-facet 구조화 (DESIGN.md §2.1).

CLI add와 backtest가 공용으로 사용.
"""

from __future__ import annotations

import json
import logging
import sqlite3

from . import llm
from .models import IntakeResult

logger = logging.getLogger("triage.intake")


def add_idea(
    conn: sqlite3.Connection,
    raw_text: str,
    seed_papers: list[str] | None = None,
    target: str | None = None,
) -> tuple[int, IntakeResult, list[str]]:
    """P1으로 구조화해 draft로 저장. 반환: (idea_id, P1 결과, 최종 seed 목록).

    seed는 사용자 입력 우선, P1의 suggested_seed_papers를 뒤에 병합 (중복 제거).
    """
    prompt = llm.load_prompt("p1_idea_structurer").replace("{idea_text}", raw_text)
    result = llm.call_llm(conn, "P1", prompt, IntakeResult)

    seeds = list(seed_papers or [])
    seeds += [s for s in result.suggested_seed_papers if s not in seeds]

    with conn:
        cur = conn.execute(
            """
            INSERT INTO ideas (raw_text, problem, methods, experiments,
                               purpose, mechanism, evaluation, application,
                               resources_needed, seed_papers, target,
                               experiments_inferred, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft')
            """,
            (
                raw_text, result.problem, result.methods, result.experiments,
                result.purpose, result.mechanism, result.evaluation, result.application,
                result.resources_needed, json.dumps(seeds, ensure_ascii=False), target,
                int(result.inferred),
            ),
        )
        idea_id = cur.lastrowid
    logger.info("아이디어 %d 등록 (seed %d개)", idea_id, len(seeds))
    return idea_id, result, seeds
