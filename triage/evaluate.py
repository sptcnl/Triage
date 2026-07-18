"""Evaluate — 4축 평가 (DESIGN.md §2.3).

구현: feasibility(P8), soundness(P4 -> 스니펫 검색 -> P4b 필터 -> P5 종합).
미구현: contribution(P6), novelty(P7).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3

import yaml

from . import config, llm
from .models import (
    CitedStatement,
    ContributionPayload,
    ContributionSynthesis,
    DimensionExtraction,
    DimensionItem,
    FeasibilityPayload,
    MethodExtraction,
    MethodItem,
    NoveltyPayload,
    PairwiseResult,
    Paper,
    RelevanceFilter,
    RelevanceScores,
    SoundnessPaperRef,
    SoundnessPayload,
    SoundnessSynthesis,
)
from .s2 import S2Client

logger = logging.getLogger("triage.evaluate")

AXES = ("soundness", "contribution", "novelty", "feasibility")


def latest_evaluations(conn: sqlite3.Connection, idea_id: int) -> dict[str, sqlite3.Row]:
    """축별 최신 평가 1건씩 반환."""
    rows = conn.execute(
        """
        SELECT e.* FROM evaluations e
        JOIN (SELECT axis, MAX(id) mid FROM evaluations WHERE idea_id = ? GROUP BY axis) m
          ON e.id = m.mid
        """,
        (idea_id,),
    ).fetchall()
    return {r["axis"]: r for r in rows}


def eval_feasibility(conn: sqlite3.Connection, idea_id: int) -> FeasibilityPayload:
    """P8 — kill question 선행 생성 + 리소스 프로필 채점, evaluations에 저장."""
    idea = conn.execute("SELECT * FROM ideas WHERE id = ?", (idea_id,)).fetchone()
    if idea is None:
        raise ValueError(f"아이디어 {idea_id} 없음")

    profile = yaml.safe_dump(
        config.load_config()["resource_profile"], allow_unicode=True, sort_keys=False
    )
    prompt = llm.load_prompt("p8_feasibility_scorer").replace("{resource_profile}", profile)
    for field in ("problem", "methods", "experiments", "resources_needed"):
        prompt = prompt.replace("{" + field + "}", idea[field] or "(미상)")

    result = llm.call_llm(conn, "P8", prompt, FeasibilityPayload)
    _store_evaluation(conn, idea_id, "feasibility", result.model_dump_json(), "P8")
    logger.info("feasibility 평가 저장: idea %d -> %d/5", idea_id, result.feasibility)
    return result


def _store_evaluation(
    conn: sqlite3.Connection,
    idea_id: int,
    axis: str,
    payload_json: str,
    prompt_id: str,
    model: str | None = None,
) -> None:
    """평가 저장. model 미지정 시 라우팅 모델, MCP 위임은 'mcp-delegated'를 넘긴다."""
    with conn:
        conn.execute(
            "INSERT INTO evaluations (idea_id, axis, payload_json, model) VALUES (?, ?, ?, ?)",
            (idea_id, axis, payload_json, model or config.model_for_prompt(prompt_id)),
        )


# ------------------------------------------------------------------ soundness


def _fetch_idea(conn: sqlite3.Connection, idea_id: int) -> sqlite3.Row:
    idea = conn.execute("SELECT * FROM ideas WHERE id = ?", (idea_id,)).fetchone()
    if idea is None:
        raise ValueError(f"아이디어 {idea_id} 없음")
    return idea


def ensure_english_abstract(conn: sqlite3.Connection, idea_row: sqlite3.Row) -> str:
    """저장된 english_abstract 재사용, 없으면 P2로 생성·저장 (표현 일관성)."""
    if idea_row["english_abstract"]:
        return idea_row["english_abstract"]
    from . import survey

    return survey.generate_queries(conn, idea_row).english_abstract


async def _collect_method_papers(
    conn: sqlite3.Connection, methods: list[MethodItem]
) -> dict[str, list[Paper]]:
    """방법 요소별 스니펫 검색 (부족하면 키워드 검색으로 보강). name -> papers."""
    found: dict[str, list[Paper]] = {}
    async with S2Client(conn) as s2c:
        for m in methods:
            papers = await s2c.snippet_search(m.description_en, limit=10)
            if len(papers) < 3:  # 스니펫이 빈약하면 키워드 쿼리로 보강
                extra = await s2c.paper_search(m.search_query, limit=10)
                seen = {p.s2_id for p in papers}
                papers += [p for p in extra if p.s2_id not in seen]
            found[m.name] = papers
    return found


def _numbered_papers_block(papers: list[Paper], indices: list[int] | None = None) -> str:
    idx = indices or range(1, len(papers) + 1)
    return "\n\n".join(f"[{i}] {p.title}\n{p.abstract}" for i, p in zip(idx, papers))


def _claim_ok(c: CitedStatement, max_id: int) -> bool:
    return bool(c.paper_ids) and all(1 <= i <= max_id for i in c.paper_ids)


def _claim_sections(result) -> list[tuple[str, object, tuple[str, str]]]:
    """(그룹 이름, 그룹 객체, 인용 claim 필드 2개) — soundness/contribution 공용."""
    if isinstance(result, SoundnessSynthesis):
        return [(m.name, m, ("support", "contradictions")) for m in result.methods]
    return [(d.name, d, ("strengths", "weaknesses")) for d in result.dimensions]


def _citation_violations(result, max_id: int) -> list[str]:
    """목록 밖 인용 또는 무인용 claim 목록 (DESIGN §3 규칙 4)."""
    bad = []
    for name, group, fields in _claim_sections(result):
        for field in fields:
            for c in getattr(group, field):
                if not _claim_ok(c, max_id):
                    bad.append(f"{name}: {c.claim[:60]} (paper_ids={c.paper_ids})")
    return bad


def _drop_violating_claims(result, max_id: int) -> int:
    """위반 claim 제거 (재생성 후에도 남은 위반 처리). 제거 개수 반환."""
    dropped = 0
    for _, group, fields in _claim_sections(result):
        for field in fields:
            claims = getattr(group, field)
            kept = [c for c in claims if _claim_ok(c, max_id)]
            dropped += len(claims) - len(kept)
            setattr(group, field, kept)
    return dropped


def _synthesize_with_citation_guard(
    conn: sqlite3.Connection, prompt_id: str, prompt: str, output_model, max_id: int
):
    """P5/P6c 공용 — 종합 호출 + 인용 검증, 위반 시 1회 재생성 후 잔여 위반 드롭."""
    result = llm.call_llm(conn, prompt_id, prompt, output_model, max_tokens=8192)
    violations = _citation_violations(result, max_id)
    if violations:
        logger.warning("%s 인용 위반 %d건 — 재생성", prompt_id, len(violations))
        retry_prompt = (
            prompt + "\n\n[재생성 지시] 이전 출력에서 다음 claim들이 인용 규칙을 위반했다 "
            "(목록 밖 번호 또는 무인용). 목록 안 번호만 인용해 다시 작성하라:\n- "
            + "\n- ".join(violations)
        )
        result = llm.call_llm(conn, prompt_id, retry_prompt, output_model, max_tokens=8192)
        dropped = _drop_violating_claims(result, max_id)
        if dropped:
            logger.warning("재생성 후에도 위반 %d건 — 드롭", dropped)
    return result


def eval_soundness(conn: sqlite3.Connection, idea_id: int) -> SoundnessPayload:
    """P4 방법 추출 -> 요소별 스니펫 검색 -> P4b 관련성 필터 -> P5 종합 (ScholarEval §2.1)."""
    idea = _fetch_idea(conn, idea_id)
    abstract = ensure_english_abstract(conn, idea)

    # 1. P4 — 방법 요소 추출 (cheap)
    p4 = llm.load_prompt("p4_method_extractor").replace("{english_abstract}", abstract)
    for field in ("problem", "methods", "experiments"):
        p4 = p4.replace("{" + field + "}", idea[field] or "(미상)")
    extraction: MethodExtraction = llm.call_llm(conn, "P4", p4, MethodExtraction)
    logger.info("P4 방법 요소 %d개: %s", len(extraction.methods),
                ", ".join(m.name for m in extraction.methods))

    # 2. 요소별 후보 수집 (스니펫 검색, 초록 기반 — v1 경량화)
    papers_by_method = asyncio.run(_collect_method_papers(conn, extraction.methods))

    # 전역 논문 번호 부여 (여러 요소에서 겹치면 같은 번호)
    global_papers: list[Paper] = []
    index_of: dict[str, int] = {}
    for papers in papers_by_method.values():
        for p in papers:
            if p.s2_id not in index_of:
                global_papers.append(p)
                index_of[p.s2_id] = len(global_papers)

    # 3. P4b — 요소별 관련성 필터 + 3문장 요약 (cheap, no는 폐기)
    p4b_template = llm.load_prompt("p4b_relevance_filter")
    method_blocks: list[str] = []
    relevant_count = 0
    for m in extraction.methods:
        papers = papers_by_method[m.name]
        if not papers:
            method_blocks.append(f"### {m.name}\n(관련 논문 없음)")
            continue
        indices = [index_of[p.s2_id] for p in papers]
        prompt = (
            p4b_template
            .replace("{method_name}", m.name)
            .replace("{method_description}", m.description_en)
            .replace("{papers}", _numbered_papers_block(papers, indices))
        )
        filtered: RelevanceFilter = llm.call_llm(conn, "P4b", prompt, RelevanceFilter)
        kept = {r.index: r.summary for r in filtered.papers if r.relevant and r.index in indices}
        relevant_count += len(kept)
        lines = [f"[{i}] {p.title}\n요약: {kept[index_of[p.s2_id]]}"
                 for i, p in ((index_of[p.s2_id], p) for p in papers)
                 if i in kept]
        method_blocks.append(
            f"### {m.name}\n" + ("\n\n".join(lines) if lines else "(관련 논문 없음)")
        )
    logger.info("P4b 관련성 필터: 논문 %d편 중 관련 %d건", len(global_papers), relevant_count)

    # 4. P5 — 종합 (strong), 인용 코드 검증 + 위반 시 1회 재생성 후 드롭
    p5 = (
        llm.load_prompt("p5_soundness_synth")
        .replace("{english_abstract}", abstract)
        .replace("{method_blocks}", "\n\n".join(method_blocks))
        .replace("{papers}", "\n".join(f"[{i + 1}] {p.title}" for i, p in enumerate(global_papers)))
    )
    result: SoundnessSynthesis = _synthesize_with_citation_guard(
        conn, "P5", p5, SoundnessSynthesis, len(global_papers)
    )

    payload = SoundnessPayload(
        **result.model_dump(),
        papers=[
            SoundnessPaperRef(index=i + 1, s2_id=p.s2_id, title=p.title)
            for i, p in enumerate(global_papers)
        ],
    )

    # 수집 논문을 아이디어에 연결 (survey 결과는 보존 — 충돌 시 무시)
    with conn:
        for p in global_papers:
            conn.execute(
                "INSERT INTO idea_papers (idea_id, paper_id, source) VALUES (?, ?, 'augment') "
                "ON CONFLICT(idea_id, paper_id) DO NOTHING",
                (idea_id, p.id),
            )
    _store_evaluation(conn, idea_id, "soundness", payload.model_dump_json(), "P5")
    logger.info("soundness 평가 저장: idea %d -> %d/5", idea_id, payload.overall_soundness)
    return payload


# ------------------------------------------------------------------ contribution


async def _score_papers(
    conn: sqlite3.Connection,
    dim: DimensionItem,
    abstract: str,
    papers: list[Paper],
    sem: "asyncio.Semaphore",
) -> dict[str, int]:
    """P6r — 차원 대비 논문 관련성 1~5 배치 채점. s2_id -> score."""
    if not papers:
        return {}
    prompt = (
        llm.load_prompt("p6r_relevance_scorer")
        .replace("{english_abstract}", abstract)
        .replace("{dimension_name}", dim.name)
        .replace("{dimension_rationale}", dim.rationale)
        .replace("{papers}", "\n\n".join(
            f"[{i + 1}] {p.title}\n{p.abstract}" for i, p in enumerate(papers)
        ))
    )
    result: RelevanceScores = await llm.acall_llm(
        conn, "P6r", prompt, RelevanceScores, semaphore=sem
    )
    scores = {}
    for s in result.papers:
        if 1 <= s.index <= len(papers):
            scores[papers[s.index - 1].s2_id] = s.score
    return scores


async def _discover_dimension_papers(
    conn: sqlite3.Connection,
    s2c: S2Client,
    dim: DimensionItem,
    abstract: str,
    sem: "asyncio.Semaphore",
) -> list[Paper]:
    """ScholarEval §2.2 Paper Discovery: 검색 -> 채점(≥3 seed) -> 증강 -> 임베딩 필터 -> 재채점."""
    import httpx

    from . import embed

    threshold = config.load_config()["params"].get("relevance_threshold", 3)

    # a. 차원별 쿼리 검색
    candidates = await s2c.paper_search(dim.search_query_en, limit=20)
    if not candidates:
        logger.warning("차원 '%s': 검색 결과 없음", dim.name)
        return []

    # b. 관련성 채점 -> ≥3만 seed (최대 5편 — 증강 API 비용 상한)
    scores = await _score_papers(conn, dim, abstract, candidates, sem)
    relevant = [p for p in candidates if scores.get(p.s2_id, 0) >= threshold]
    seeds = sorted(relevant, key=lambda p: -scores[p.s2_id])[:5]

    # c. seed마다 recommendations + references 증강
    pool = {p.s2_id: p for p in relevant}
    for seed in seeds:
        for fetch in (s2c.recommendations, s2c.references):
            try:
                for p in await fetch(seed.s2_id):
                    pool.setdefault(p.s2_id, p)
            except httpx.HTTPError as e:  # 추천/참조 미지원(404 등) + 재시도 소진 전송 오류
                logger.info("증강 스킵 (%s, %s): %s", dim.name, seed.s2_id, e)

    # d. 임베딩 필터 top 30 (입력은 영어 — DESIGN §3 규칙 6)
    filtered = embed.filter_top_n(
        f"{abstract} {dim.search_query_en}", list(pool.values()), n=30
    )
    top30 = [p for p, _ in filtered]

    # e. 재채점 ≥3 -> 최종 P_D (최대 15편)
    rescores = await _score_papers(conn, dim, abstract, top30, sem)
    final = [p for p in top30 if rescores.get(p.s2_id, 0) >= threshold]
    final.sort(key=lambda p: -rescores[p.s2_id])
    logger.info("차원 '%s': 후보 %d -> seed %d -> 증강 %d -> 최종 %d편",
                dim.name, len(candidates), len(seeds), len(pool), min(len(final), 15))
    return final[:15]


async def _pairwise_compare(
    conn: sqlite3.Connection,
    abstract: str,
    paper: Paper,
    dims: list[DimensionItem],
    sem: "asyncio.Semaphore",
) -> dict[str, str]:
    """P6b — 논문 1편 × 소속 차원들 비교 (논문당 1콜). dimension name -> note."""
    prompt = (
        llm.load_prompt("p6b_pairwise_comparator")
        .replace("{english_abstract}", abstract)
        .replace("{paper}", f"{paper.title}\n{paper.abstract}")
        .replace("{dimensions}", "\n".join(f"- {d.name}: {d.rationale}" for d in dims))
    )
    result: PairwiseResult = await llm.acall_llm(
        conn, "P6b", prompt, PairwiseResult, semaphore=sem
    )
    return {c.dimension: c.note for c in result.comparisons}


def eval_contribution(conn: sqlite3.Connection, idea_id: int) -> ContributionPayload:
    """P6a 차원 추출 -> 차원별 Paper Discovery -> P6b pairwise -> P6c 종합 (ScholarEval §2.2)."""
    idea = _fetch_idea(conn, idea_id)
    abstract = ensure_english_abstract(conn, idea)

    # 1. P6a — 기여 차원 추출 (strong)
    p6a = llm.load_prompt("p6a_dimension_extractor").replace("{english_abstract}", abstract)
    for field in ("problem", "methods", "experiments",
                  "purpose", "mechanism", "evaluation", "application"):
        p6a = p6a.replace("{" + field + "}", idea[field] or "(미상)")
    extraction: DimensionExtraction = llm.call_llm(conn, "P6a", p6a, DimensionExtraction)
    dims = extraction.dimensions
    logger.info("P6a 기여 차원 %d개: %s", len(dims), ", ".join(d.name for d in dims))

    # 2~3. Paper Discovery + Pairwise (비동기 — LLM은 세마포어 4로 병렬)
    async def _discover_and_compare():
        sem = asyncio.Semaphore(4)
        papers_by_dim: dict[str, list[Paper]] = {}
        async with S2Client(conn) as s2c:
            for dim in dims:  # S2는 자체 스로틀이 있어 차원 순차
                papers_by_dim[dim.name] = await _discover_dimension_papers(
                    conn, s2c, dim, abstract, sem
                )
        # 논문당 1콜 pairwise (여러 차원 소속이면 한 번에), asyncio.gather 병렬
        dims_of: dict[str, list[DimensionItem]] = {}
        unique: dict[str, Paper] = {}
        for dim in dims:
            for p in papers_by_dim[dim.name]:
                unique.setdefault(p.s2_id, p)
                dims_of.setdefault(p.s2_id, []).append(dim)
        notes_list = await asyncio.gather(*(
            _pairwise_compare(conn, abstract, p, dims_of[sid], sem)
            for sid, p in unique.items()
        ))
        notes = dict(zip(unique.keys(), notes_list))
        return papers_by_dim, unique, notes

    papers_by_dim, unique_papers, pairwise_notes = asyncio.run(_discover_and_compare())
    if not unique_papers:
        raise RuntimeError("모든 차원에서 비교 논문을 찾지 못했습니다.")

    # 전역 논문 번호 부여
    global_papers = list(unique_papers.values())
    index_of = {p.s2_id: i + 1 for i, p in enumerate(global_papers)}

    # 4. P6c — 종합 (strong) + 인용 검증
    dim_blocks = []
    for dim in dims:
        lines = []
        for p in papers_by_dim[dim.name]:
            note = pairwise_notes.get(p.s2_id, {}).get(dim.name, "")
            lines.append(f"[{index_of[p.s2_id]}] {p.title}\n비교: {note}")
        dim_blocks.append(
            f"### {dim.name}\nrationale: {dim.rationale}\n\n"
            + ("\n\n".join(lines) if lines else "(비교 논문 없음)")
        )
    p6c = (
        llm.load_prompt("p6c_contribution_synth")
        .replace("{english_abstract}", abstract)
        .replace("{dimension_blocks}", "\n\n".join(dim_blocks))
        .replace("{papers}", "\n".join(f"[{i + 1}] {p.title}" for i, p in enumerate(global_papers)))
    )
    result: ContributionSynthesis = _synthesize_with_citation_guard(
        conn, "P6c", p6c, ContributionSynthesis, len(global_papers)
    )

    payload = ContributionPayload(
        **result.model_dump(),
        papers=[
            SoundnessPaperRef(index=i + 1, s2_id=p.s2_id, title=p.title)
            for i, p in enumerate(global_papers)
        ],
    )

    # P_D를 idea_papers에 augment로 누적 (기존 행 보존)
    with conn:
        for p in global_papers:
            conn.execute(
                "INSERT INTO idea_papers (idea_id, paper_id, source) VALUES (?, ?, 'augment') "
                "ON CONFLICT(idea_id, paper_id) DO NOTHING",
                (idea_id, p.id),
            )
    _store_evaluation(conn, idea_id, "contribution", payload.model_dump_json(), "P6c")
    logger.info("contribution 평가 저장: idea %d, 차원 %d개, 논문 %d편",
                idea_id, len(payload.dimensions), len(global_papers))
    return payload


# ------------------------------------------------------------------ novelty


def ensure_english_facets(conn: sqlite3.Connection, idea_row: sqlite3.Row) -> dict[str, str]:
    """저장된 영어 facet 재사용, 없으면 P2로 생성·저장 (P7 입력은 영어 강제)."""
    facet_cols = ("purpose", "mechanism", "evaluation", "application")
    if all(idea_row[f + "_en"] for f in facet_cols):
        return {f: idea_row[f + "_en"] for f in facet_cols}
    from . import survey

    facets = survey.generate_queries(conn, idea_row).facets_en
    return {f: getattr(facets, f) for f in facet_cols}


def _load_icl_examples(conn: sqlite3.Connection, limit: int) -> str:
    """(idea, papers, class, reasoning) 풀세트 포맷 유지 (INC Table 1 — 부분 포함 금지)."""
    rows = conn.execute(
        "SELECT * FROM novelty_examples ORDER BY id LIMIT ?", (limit,)
    ).fetchall()
    if not rows:
        raise RuntimeError(
            "novelty_examples가 비어 있습니다. scripts/seed_icl.py를 먼저 실행하세요."
        )
    blocks = []
    for i, r in enumerate(rows, 1):
        papers = json.loads(r["papers_json"])
        plist = "\n".join(
            f"[{j + 1}] {p['title']} — {p['abstract'][:600]}" for j, p in enumerate(papers)
        )
        blocks.append(
            f"### 예시 {i}\nidea: {r['idea_text']}\npapers:\n{plist}\n"
            f"label: {r['label']}\nreasoning: {r['reasoning']}"
        )
    return "\n\n".join(blocks)


def _novelty_violations(payload: NoveltyPayload, n_papers: int) -> list[str]:
    cited = [int(c) for c in re.findall(r"\[(\d+)\]", payload.reasoning)]
    bad = []
    if not cited:
        bad.append("reasoning에 [번호] 인용이 없음")
    bad += [f"reasoning이 목록 밖 [{c}] 인용" for c in cited if not 1 <= c <= n_papers]
    bad += [
        f"closest_papers에 목록 밖 번호 {i}" for i in payload.closest_papers
        if not 1 <= i <= n_papers
    ]
    return bad


def eval_novelty(conn: sqlite3.Connection, idea_id: int) -> NoveltyPayload:
    """P7 — 4-facet(영어) + survey top-10 + ICL 예시로 이진 판정 (INC §4.2)."""
    idea = _fetch_idea(conn, idea_id)
    top10 = conn.execute(
        """
        SELECT p.* FROM idea_papers ip JOIN papers p ON p.id = ip.paper_id
        WHERE ip.idea_id = ? AND ip.facet_rank IS NOT NULL
        ORDER BY ip.facet_rank LIMIT 10
        """,
        (idea_id,),
    ).fetchall()
    if not top10:
        raise RuntimeError(f"아이디어 {idea_id}의 survey top-10이 없습니다. survey를 먼저 실행하세요.")

    abstract = ensure_english_abstract(conn, idea)
    facets_en = ensure_english_facets(conn, idea)
    icl_n = config.load_config()["params"].get("icl_examples", 8)

    prompt = (
        llm.load_prompt("p7_novelty_judge")
        .replace("{icl_examples}", _load_icl_examples(conn, icl_n))
        .replace("{english_abstract}", abstract)
        .replace("{papers}", "\n\n".join(
            f"[{i + 1}] {r['title']}\n{r['abstract']}" for i, r in enumerate(top10)
        ))
    )
    for f, text in facets_en.items():
        prompt = prompt.replace("{" + f + "}", text)

    result: NoveltyPayload = llm.call_llm(conn, "P7", prompt, NoveltyPayload)
    violations = _novelty_violations(result, len(top10))
    if violations:
        logger.warning("P7 인용 위반 %d건 — 재생성", len(violations))
        retry = (
            prompt + "\n\n[재생성 지시] 이전 출력의 인용이 규칙을 위반했다:\n- "
            + "\n- ".join(violations)
            + "\n반드시 위 top-10 목록의 번호만 인용해 다시 판정하라."
        )
        result = llm.call_llm(conn, "P7", retry, NoveltyPayload)
        violations = _novelty_violations(result, len(top10))
        if violations:
            raise RuntimeError(f"P7 재생성 후에도 인용 위반: {violations}")

    scope_note = "(top-10 논문 기준 판정)"
    if scope_note not in result.reasoning:
        result.reasoning = f"{result.reasoning.rstrip()} {scope_note}"

    _store_evaluation(conn, idea_id, "novelty", result.model_dump_json(), "P7")
    logger.info("novelty 평가 저장: idea %d -> %s", idea_id, result.verdict.value)
    return result


# 축 -> (실행 함수, 요약 포맷터) — CLI/작업 큐 공용
EVAL_RUNNERS = {
    "feasibility": (eval_feasibility, lambda r: f"feasibility {r.feasibility}/5"),
    "soundness": (eval_soundness, lambda r: f"soundness {r.overall_soundness}/5"),
    "contribution": (
        eval_contribution,
        lambda r: f"contribution 차원 {len(r.dimensions)}개, 비교 논문 {len(r.papers)}편",
    ),
    "novelty": (eval_novelty, lambda r: f"novelty: {r.verdict.value}"),
}


def _maybe_mark_evaluated(conn: sqlite3.Connection, idea_id: int) -> None:
    """4축이 모두 평가되면 status를 evaluated로 (draft/surveyed에서만)."""
    axes = {
        r["axis"] for r in conn.execute(
            "SELECT DISTINCT axis FROM evaluations WHERE idea_id = ?", (idea_id,)
        )
    }
    if set(AXES) <= axes:
        with conn:
            conn.execute(
                "UPDATE ideas SET status = 'evaluated' "
                "WHERE id = ? AND status IN ('draft', 'surveyed')",
                (idea_id,),
            )


def run_eval(conn: sqlite3.Connection, idea_id: int, axis: str):
    """축 평가 실행. 반환: (payload, 한 줄 요약). 4축 완비 시 status -> evaluated."""
    if axis not in EVAL_RUNNERS:
        raise NotImplementedError(f"알 수 없는 축: {axis}")
    runner, summarize = EVAL_RUNNERS[axis]
    result = runner(conn, idea_id)
    _maybe_mark_evaluated(conn, idea_id)
    return result, summarize(result)
