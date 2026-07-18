"""Intake — 자유 텍스트 -> 3요소 + 4-facet 구조화 (DESIGN.md §2.1).

CLI add / MCP register_idea(API 경로) / MCP submit_intake(위임 경로)가 공용.
두 경로 모두 같은 스키마(IntakeResult 계열)를 통과하고 insert_idea로 저장된다.
"""

from __future__ import annotations

import json
import logging
import sqlite3

from . import llm
from .models import IntakeResult

logger = logging.getLogger("triage.intake")


def insert_idea(
    conn: sqlite3.Connection,
    raw_text: str,
    result: IntakeResult,
    seed_papers: list[str] | None = None,
    target: str | None = None,
) -> tuple[int, list[str]]:
    """검증된 구조화 결과를 draft로 저장. 반환: (idea_id, 최종 seed 목록).

    seed는 사용자 입력 우선, P1의 suggested_seed_papers를 뒤에 병합 (중복 제거).
    영문 필드(english_abstract, facets_en)는 있으면 함께 저장 — 이후 survey가
    COALESCE로 재사용한다 (표현 일관성, DESIGN §3 규칙 6).
    """
    seeds = list(seed_papers or [])
    seeds += [s for s in result.suggested_seed_papers if s not in seeds]
    facets_en = result.facets_en

    with conn:
        cur = conn.execute(
            """
            INSERT INTO ideas (raw_text, problem, methods, experiments,
                               purpose, mechanism, evaluation, application,
                               resources_needed, seed_papers, target,
                               experiments_inferred, status,
                               english_abstract, purpose_en, mechanism_en,
                               evaluation_en, application_en)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?, ?)
            """,
            (
                raw_text, result.problem, result.methods, result.experiments,
                result.purpose, result.mechanism, result.evaluation, result.application,
                result.resources_needed, json.dumps(seeds, ensure_ascii=False), target,
                int(result.inferred),
                result.english_abstract,
                facets_en.purpose if facets_en else None,
                facets_en.mechanism if facets_en else None,
                facets_en.evaluation if facets_en else None,
                facets_en.application if facets_en else None,
            ),
        )
        idea_id = cur.lastrowid
    logger.info("아이디어 %d 등록 (seed %d개)", idea_id, len(seeds))
    return idea_id, seeds


def add_idea(
    conn: sqlite3.Connection,
    raw_text: str,
    seed_papers: list[str] | None = None,
    target: str | None = None,
) -> tuple[int, IntakeResult, list[str]]:
    """API 경로 — P1을 직접 호출해 구조화 후 저장. 반환: (idea_id, P1 결과, seed)."""
    prompt = llm.load_prompt("p1_idea_structurer").replace("{idea_text}", raw_text)
    result = llm.call_llm(conn, "P1", prompt, IntakeResult)
    idea_id, seeds = insert_idea(conn, raw_text, result, seed_papers, target)
    return idea_id, result, seeds
