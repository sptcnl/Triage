"""Survey — retrieve-then-rerank 오케스트레이션 (DESIGN.md §2.2).

STEP 1 (후보 수집, S2 API 필요): P2 쿼리 → 키워드 검색 + 스니펫 검색 + seed 확장.
STEP 2 (재순위, 오프라인 가능): SPECTER-2 임베딩 필터(N=40) → P3 facet 재순위(top-10).

fixture 모드(--fixture)는 STEP 1을 JSON 파일로 대체한다 — S2 키 승인 전 검증용.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
from pathlib import Path

import httpx

from . import config, embed, llm, rerank
from .models import Paper, QueryGenResult
from .s2 import S2Client

logger = logging.getLogger("triage.survey")

_SEED_S2_HEX = re.compile(r"^[0-9a-f]{40}$")
_SEED_ARXIV = re.compile(r"^\d{4}\.\d{4,5}(v\d+)?$")  # 현대 arXiv ID (YYMM.NNNNN)
_SEED_PREFIXES = ("arxiv:", "doi:", "corpusid:", "mag:", "acl:", "pmid:", "pmcid:", "url:")


def normalize_seed_id(seed: str) -> str:
    """seed 식별자를 S2 API가 받는 형식으로 정규화.

    - 40자 hex -> S2 paperId, 그대로 사용 (arXiv: 접두 금지 — 404 원인)
    - YYMM.NNNNN -> arXiv ID, 'arXiv:' 접두 부여
    - 알려진 접두(arXiv:/DOI:/CorpusId: 등) -> 그대로
    - 그 외 -> ValueError
    """
    seed = seed.strip()
    if _SEED_S2_HEX.match(seed):
        return seed
    if _SEED_ARXIV.match(seed):
        return f"arXiv:{seed}"
    if seed.lower().startswith(_SEED_PREFIXES):
        return seed
    raise ValueError(
        f"인식할 수 없는 seed ID 형식: {seed!r} "
        "(허용: 40자 hex S2 paperId, YYMM.NNNNN arXiv ID, "
        "arXiv:/DOI:/CorpusId: 등 접두 형식)"
    )


def idea_text_for_embedding(idea_row: sqlite3.Row) -> str:
    """임베딩/스니펫 검색용 아이디어 텍스트 — 구조화 3요소 우선, 없으면 원문."""
    parts = [idea_row[k] for k in ("problem", "methods", "experiments") if idea_row[k]]
    return " ".join(parts) if parts else idea_row["raw_text"]


def generate_queries(conn: sqlite3.Connection, idea_row: sqlite3.Row) -> QueryGenResult:
    """P2 — 키워드형 3 + 가상 제목형 2 + 영어 초록.

    english_abstract는 ideas에 저장해 재사용한다 (재생성 비용 절약 + 이후 단계와
    표현 일관성, DESIGN §3 규칙 6). 이미 저장돼 있으면 저장본이 우선.
    """
    prompt = llm.load_prompt("p2_query_generator")
    for field in ("problem", "methods", "experiments", "purpose", "mechanism",
                  "evaluation", "application"):
        prompt = prompt.replace("{" + field + "}", idea_row[field] or "(미상)")
    result = llm.call_llm(conn, "P2", prompt, QueryGenResult)

    if idea_row["english_abstract"]:
        result.english_abstract = idea_row["english_abstract"]  # 표현 일관성 — 저장본 우선
    if idea_row["purpose_en"]:
        for f in ("purpose", "mechanism", "evaluation", "application"):
            setattr(result.facets_en, f, idea_row[f + "_en"])
    with conn:
        conn.execute(
            """
            UPDATE ideas SET
                english_abstract = COALESCE(english_abstract, ?),
                purpose_en = COALESCE(purpose_en, ?),
                mechanism_en = COALESCE(mechanism_en, ?),
                evaluation_en = COALESCE(evaluation_en, ?),
                application_en = COALESCE(application_en, ?)
            WHERE id = ?
            """,
            (result.english_abstract, result.facets_en.purpose, result.facets_en.mechanism,
             result.facets_en.evaluation, result.facets_en.application, idea_row["id"]),
        )
    return result


def load_fixture_papers(conn: sqlite3.Connection, path: Path) -> list[Paper]:
    """fixture JSON([{s2_id,title,abstract,year,url}, ...])을 papers에 upsert."""
    from . import db

    papers = []
    for item in json.loads(path.read_text(encoding="utf-8")):
        if not item.get("abstract"):
            continue
        row_id = db.upsert_paper(
            conn, item["s2_id"], item["title"], item["abstract"],
            item.get("year"), item.get("url"),
        )
        papers.append(Paper(id=row_id, **item))
    logger.info("fixture 논문 %d편 로드: %s", len(papers), path)
    return papers


async def collect_candidates(
    conn: sqlite3.Connection, idea_row: sqlite3.Row
) -> tuple[dict[str, tuple[Paper, str]], str]:
    """STEP 1 — 3소스 병렬 수집. 반환: (s2_id -> (Paper, source), 영어 초록).

    같은 논문이 여러 소스에서 나오면 keyword > snippet > seed 순으로 먼저 잡힌 소스 유지.
    스니펫 검색·임베딩에는 P2의 english_abstract를 쓴다 — 한국어 원문을 쓰면
    S2가 한국어 문서에 편향되고 SPECTER-2 유사도가 무너진다.
    """
    found: dict[str, tuple[Paper, str]] = {}

    def take(papers: list[Paper], source: str) -> None:
        for p in papers:
            found.setdefault(p.s2_id, (p, source))

    queries = generate_queries(conn, idea_row)
    async with S2Client(conn) as s2c:
        # 1. 키워드/제목 검색 (P2 쿼리 5개)
        for q in queries.queries:
            take(await s2c.paper_search(q.query), "keyword")
        # 2. 스니펫 검색 — 영어 초록 통째로 (키워드가 안 겹치는 관련 논문 포착)
        take(await s2c.snippet_search(queries.english_abstract), "snippet")
        # 3. seed 확장 — recommendations + 인용 논문
        # seed 1건의 HTTP 오류(404 등)는 해당 seed만 스킵 (전체 survey를 죽이지 않음)
        seeds = json.loads(idea_row["seed_papers"] or "[]")
        for seed in seeds:
            seed_id = normalize_seed_id(seed)
            for fetch in (s2c.recommendations, s2c.references):
                try:
                    take(await fetch(seed_id), "seed")
                except httpx.HTTPError as e:
                    logger.warning("seed %s 스킵 (%s): %s", seed_id, fetch.__name__, e)

    logger.info("후보 수집 완료: %d편", len(found))
    return found, queries.english_abstract


def run_survey(
    conn: sqlite3.Connection, idea_id: int, fixture: Path | None = None
) -> list[tuple[Paper, float, int | None]]:
    """survey 전체 실행. 반환: 임베딩 top-N의 (Paper, embed_sim, facet_rank|None)."""
    idea_row = conn.execute("SELECT * FROM ideas WHERE id = ?", (idea_id,)).fetchone()
    if idea_row is None:
        raise ValueError(f"아이디어 {idea_id} 없음")

    # STEP 1 — 후보 수집 (fixture 모드는 파일로 대체)
    if fixture is not None:
        candidates = {p.s2_id: (p, "fixture") for p in load_fixture_papers(conn, fixture)}
        embed_text = idea_text_for_embedding(idea_row)
    else:
        candidates, embed_text = asyncio.run(collect_candidates(conn, idea_row))
    if not candidates:
        raise RuntimeError("후보 논문이 없습니다.")

    # STEP 2 — 임베딩 필터(N) → facet 재순위(top-k)
    all_papers = [p for p, _ in candidates.values()]
    filtered = embed.filter_top_n(embed_text, all_papers)
    top = rerank.facet_rerank(conn, idea_row, [p for p, _ in filtered])
    rank_of = {p.s2_id: i + 1 for i, p in enumerate(top)}

    # 저장: 이전 survey 결과를 지우고 임베딩 필터 통과분 전체 (top-k는 facet_rank 부여)
    with conn:
        conn.execute("DELETE FROM idea_papers WHERE idea_id = ?", (idea_id,))
        for paper, sim in filtered:
            conn.execute(
                """
                INSERT INTO idea_papers (idea_id, paper_id, source, embed_sim, facet_rank)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(idea_id, paper_id) DO UPDATE SET
                    source = excluded.source, embed_sim = excluded.embed_sim,
                    facet_rank = excluded.facet_rank
                """,
                (idea_id, paper.id, candidates[paper.s2_id][1], sim,
                 rank_of.get(paper.s2_id)),
            )
        conn.execute("UPDATE ideas SET status = 'surveyed' WHERE id = ?", (idea_id,))

    logger.info("survey 완료: idea %d, top-%d 확정", idea_id, len(top))
    return [(p, s, rank_of.get(p.s2_id)) for p, s in filtered]
