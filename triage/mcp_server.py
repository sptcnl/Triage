"""Triage MCP 서버 — 대화형 모델이 심사 서류철을 열람·확정하는 표준 창구.

FastMCP + stdio. 실행: uv run triage-mcp
비즈니스 로직은 기존 모듈(db, gate, intake, evaluate)을 그대로 호출한다 —
이 파일은 도구 시그니처·직렬화·에러 힌트만 담당.

규칙:
- DB 연결은 도구 호출마다 열고 닫는다 (stdio 서버가 장시간 살아있으므로 홀딩 금지).
- 에러 메시지에는 다음 행동 힌트를 포함한다.
- 장기 실행 작업(survey/eval)은 도구로 노출하지 않는다 — CLI/Telegram 유지.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import ValidationError

from . import config, db, evaluate, gate, intake, llm
from .evaluate import AXES, latest_evaluations
from .models import DelegatedIntake, FeasibilityPayload, NoveltyPayload

mcp = FastMCP("triage")

# 판단 위임 모드에서도 프롬프트·검증의 소유권은 코드에 있다 (DESIGN §3 규칙 7).
# 위임 저장은 model="mcp-delegated"로 기록해 API 콜과 비용 집계에서 구분한다.
DELEGATED_MODEL = "mcp-delegated"


def _open() -> sqlite3.Connection:
    return db.connect(config.db_path())


def _fetch_idea(conn: sqlite3.Connection, idea_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM ideas WHERE id = ?", (idea_id,)).fetchone()
    if row is None:
        raise ToolError(f"아이디어 {idea_id} 없음 — list_ideas로 존재하는 id를 확인하세요.")
    return row


# ---------------------------------------------------------------- 읽기 도구


@mcp.tool()
def list_ideas(status: str | None = None) -> list[dict[str, Any]]:
    """심사 서류철의 아이디어 요약 목록을 반환한다.

    각 항목: {id, title(문제의식 첫 문장), status, target, verdict(최종 확정,
    없으면 null), axes_done(평가 완료된 축 목록), created_at}.
    status로 필터 가능: draft | surveyed | evaluated | go | pivot | killed | done.
    특정 아이디어를 깊이 보려면 get_idea / get_evaluations / get_gate를 이어서 호출.
    """
    conn = _open()
    try:
        if status:
            rows = conn.execute(
                "SELECT * FROM ideas WHERE status = ? ORDER BY id", (status,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM ideas ORDER BY id").fetchall()
        out = []
        for row in rows:
            last = conn.execute(
                "SELECT verdict FROM decisions WHERE idea_id = ? ORDER BY id DESC LIMIT 1",
                (row["id"],),
            ).fetchone()
            axes = sorted(
                r["axis"] for r in conn.execute(
                    "SELECT DISTINCT axis FROM evaluations WHERE idea_id = ?", (row["id"],)
                )
            )
            out.append({
                "id": row["id"],
                "title": db.title_of(row),
                "status": row["status"],
                "target": row["target"],
                "verdict": last["verdict"] if last else None,
                "axes_done": axes,
                "created_at": row["created_at"],
            })
        return out
    finally:
        conn.close()


@mcp.tool()
def get_idea(idea_id: int) -> dict[str, Any]:
    """아이디어 하나의 전체 구조화 필드를 반환한다.

    포함: 원문(raw_text), ScholarIdeas 3요소(problem/methods/experiments),
    4-facet(purpose/mechanism/evaluation/application), 영문 필드(english_abstract,
    *_en facet), resources_needed, seed_papers, target, status.
    평가 내용은 get_evaluations, 서베이 논문은 get_survey, 게이트 권고는 get_gate로.
    """
    conn = _open()
    try:
        row = _fetch_idea(conn, idea_id)
        d = dict(row)
        d["seed_papers"] = json.loads(d["seed_papers"] or "[]")
        d["experiments_inferred"] = bool(d["experiments_inferred"])
        return d
    finally:
        conn.close()


@mcp.tool()
def get_evaluations(idea_id: int, axis: str | None = None) -> dict[str, Any]:
    """아이디어의 4축 평가 payload 전문을 반환한다 (축별 최신 1건).

    포함 내용: feasibility의 kill_questions(사인 3가지)와 항목 점수,
    soundness의 방법 요소별 Support/Contradictions/Suggestions(+인용 논문 매핑),
    contribution의 차원별 Strengths/Weaknesses/Suggestions,
    novelty의 verdict와 top-10 인용 근거(reasoning).
    axis로 한 축만 조회 가능: soundness | contribution | novelty | feasibility.
    """
    if axis is not None and axis not in AXES:
        raise ToolError(f"알 수 없는 축: {axis} (허용: {', '.join(AXES)})")
    conn = _open()
    try:
        _fetch_idea(conn, idea_id)
        evals = latest_evaluations(conn, idea_id)
        if not evals:
            raise ToolError(
                f"아이디어 {idea_id}는 아직 평가가 없습니다 — "
                f"CLI에서 uv run triage eval {idea_id} --axis feasibility 등으로 실행하세요."
            )
        out = {}
        for ax, ev in evals.items():
            if axis and ax != axis:
                continue
            out[ax] = {
                "model": ev["model"],
                "created_at": ev["created_at"],
                "payload": json.loads(ev["payload_json"]),
            }
        if axis and not out:
            raise ToolError(
                f"아이디어 {idea_id}의 {axis} 축은 미평가 — "
                f"CLI에서 uv run triage eval {idea_id} --axis {axis} 로 실행하세요."
            )
        return out
    finally:
        conn.close()


@mcp.tool()
def get_survey(idea_id: int) -> dict[str, Any]:
    """아이디어의 문헌 서베이 결과를 반환한다.

    top_papers: facet 재순위 top-10 (rank, title, abstract, year, url, source).
    source_stats: 수집 소스별 유입 통계 (keyword/snippet/seed/augment/fixture).
    novelty·contribution 판정의 근거 문헌이 바로 이 집합이다.
    """
    conn = _open()
    try:
        _fetch_idea(conn, idea_id)
        top = [
            dict(r) for r in conn.execute(
                """
                SELECT ip.facet_rank AS rank, p.title, p.abstract, p.year, p.url, ip.source
                FROM idea_papers ip JOIN papers p ON p.id = ip.paper_id
                WHERE ip.idea_id = ? AND ip.facet_rank IS NOT NULL
                ORDER BY ip.facet_rank
                """,
                (idea_id,),
            )
        ]
        if not top:
            raise ToolError(
                f"아이디어 {idea_id}의 survey 미실행 — "
                f"CLI에서 uv run triage survey {idea_id} 로 실행하세요."
            )
        stats = {
            r["source"]: r["c"] for r in conn.execute(
                "SELECT source, count(*) c FROM idea_papers WHERE idea_id = ? GROUP BY source",
                (idea_id,),
            )
        }
        return {"top_papers": top, "source_stats": stats}
    finally:
        conn.close()


@mcp.tool()
def get_gate(idea_id: int) -> dict[str, Any]:
    """게이트 권고를 반환한다 — CLI `triage gate`와 동일 규칙, status 변경 없음.

    반환: {recommendation: go|pivot|kill|pending|hold, reason, axes_summary}.
    recommendation은 권고일 뿐이다 — 확정은 사람이 decide 도구/CLI로 내린다.
    pending = novelty/contribution 미평가, hold = feasibility 자체가 미평가.
    """
    conn = _open()
    try:
        _fetch_idea(conn, idea_id)
        verdict, message = gate.recommend(conn, idea_id)
        return {
            "recommendation": verdict,
            "reason": message,
            "axes_summary": gate.axes_summary(conn, idea_id),
        }
    finally:
        conn.close()


@mcp.tool()
def get_stats() -> dict[str, Any]:
    """서류철 전체 현황 — status별 분포, 총 건수, LLM 호출 집계.

    llm_calls는 콜 수·실패 수·모델별 출력량만 제공한다
    (입력 토큰 미기록으로 정확한 비용 집계는 불가).
    """
    conn = _open()
    try:
        status_counts = {
            r["status"]: r["c"] for r in conn.execute(
                "SELECT status, count(*) c FROM ideas GROUP BY status"
            )
        }
        by_model = [
            dict(r) for r in conn.execute(
                "SELECT model, count(*) calls, sum(ok = 0) failed, "
                "sum(length(output)) output_chars FROM llm_calls GROUP BY model"
            )
        ]
        return {
            "total_ideas": sum(status_counts.values()),
            "status_counts": status_counts,
            "llm_calls": {
                "total": sum(m["calls"] for m in by_model),
                "failed": sum(m["failed"] or 0 for m in by_model),
                "by_model": by_model,
            },
        }
    finally:
        conn.close()


# ---------------------------------------------------------------- 쓰기 도구


@mcp.tool()
def register_idea(
    raw_text: str, target: str | None = None, seed_papers: list[str] | None = None
) -> dict[str, Any]:
    """[쓰기] 새 아이디어를 등록한다 — CLI `triage add`와 동일 경로.

    LLM(P1)이 자유 텍스트를 3요소+4facet으로 구조화해 draft로 저장한다
    (ANTHROPIC_API_KEY 필요, 수 초~수십 초 소요). raw_text에는 문제의식·방법·
    검증 계획이 드러나야 구조화 품질이 좋다. seed_papers는 40자 hex S2 paperId
    또는 YYMM.NNNNN arXiv ID. 등록 후 서베이/평가는 CLI에서:
    uv run triage survey <id>.
    """
    if not raw_text.strip():
        raise ToolError("raw_text가 비어 있습니다 — 아이디어 서술을 넣어주세요.")
    conn = _open()
    try:
        idea_id, result, seeds = intake.add_idea(conn, raw_text, seed_papers, target)
        return {
            "id": idea_id,
            "status": "draft",
            "structured": result.model_dump(),
            "seed_papers": seeds,
            "next": f"서베이: uv run triage survey {idea_id}",
        }
    finally:
        conn.close()


@mcp.tool()
def decide(idea_id: int, verdict: str, reason: str, force: bool = False) -> dict[str, Any]:
    """[쓰기] 사람의 go/pivot/kill 확정을 기록하고 status를 바꾼다.

    ⚠️ 이 도구는 사람의 확정을 대행한다 — 사용자가 대화에서 명시적으로 결정을
    밝혔을 때만 호출하라. 게이트 권고(get_gate)를 근거로 모델이 임의 확정하는 것은
    금지. reason은 필수이며 사용자의 판단 근거를 담아야 한다.
    검증은 CLI decide와 동일: novelty/contribution 미평가 상태의 go는 force=True가
    필요하다 (이 역시 사용자가 명시적으로 강행을 요청한 경우에만).
    kill이어도 데이터는 전부 보존된다.
    """
    conn = _open()
    try:
        old_status, new_status = gate.apply_decision(conn, idea_id, verdict, reason, force)
    except ValueError as e:
        raise ToolError(
            f"{e} — verdict는 go|pivot|kill, reason에는 사용자의 판단 근거를 넣어주세요."
        )
    except LookupError:
        raise ToolError(f"아이디어 {idea_id} 없음 — list_ideas로 확인하세요.")
    except gate.DecisionBlocked as e:
        raise ToolError(
            f"{'/'.join(e.missing)} 미평가 상태라 go 확정이 차단됨. "
            f"평가를 먼저 실행하거나(uv run triage eval {idea_id} --axis novelty), "
            "사용자가 명시적으로 강행을 원하면 force=True로 재호출하세요."
        )
    finally:
        conn.close()
    return {
        "idea_id": idea_id,
        "verdict": verdict,
        "old_status": old_status,
        "new_status": new_status,
        "note": "kill이어도 아이디어·평가·논문 데이터는 보존됩니다.",
    }


# ---------------------------------------------------------------- 판단 위임 (P1/P7/P8)
#
# 패턴: get_*_context가 프롬프트 재료(지시문·ICL·입력·출력 스키마)를 조립해 주면
# 대화 모델이 추론을 수행하고 submit_*로 제출 — 코드가 검증 후 저장한다.
# 지시문의 단일 출처는 prompts/ 디렉토리 (이 레이어에 프롬프트 텍스트 하드코딩 금지).


def _log_delegated(
    conn: sqlite3.Connection, prompt_id: str, instructions: str,
    schema: dict, output: str, ok: bool,
) -> None:
    with conn:
        conn.execute(
            "INSERT INTO llm_calls (prompt_id, model, input_hash, output, ok) "
            "VALUES (?, ?, ?, ?, ?)",
            (prompt_id, DELEGATED_MODEL, llm._input_hash(instructions, schema),
             output, int(ok)),
        )


def _guard_overwrite(conn: sqlite3.Connection, idea_id: int, axis: str, overwrite: bool) -> None:
    if axis in latest_evaluations(conn, idea_id) and not overwrite:
        raise ToolError(
            f"아이디어 {idea_id}의 {axis} 평가가 이미 존재합니다 — 재평가를 추가하려면 "
            "overwrite=True로 재호출하세요 (사용자가 재평가를 원한 경우에만)."
        )


@mcp.tool()
def get_intake_context(raw_text: str) -> dict[str, Any]:
    """[위임/1단계] 아이디어 구조화(P1)를 직접 수행하기 위한 컨텍스트를 받는다.

    반환: {instructions: P1 지시문 전문(원문 포함), output_schema}.
    instructions에 따라 output_schema에 맞는 JSON을 만들어 submit_intake로 제출하라.
    영문 필드(english_abstract, facets_en)까지 필수 — 검색·novelty 판정의 입력이 된다.
    API 키 기반 자동 등록을 원하면 register_idea를 대신 사용.
    """
    if not raw_text.strip():
        raise ToolError("raw_text가 비어 있습니다.")
    return {
        "instructions": llm.load_prompt("p1_idea_structurer").replace("{idea_text}", raw_text),
        "output_schema": DelegatedIntake.model_json_schema(),
        "note": "판정 결과를 submit_intake(raw_text=동일 원문, structured=<JSON>)로 제출",
    }


@mcp.tool()
def submit_intake(
    raw_text: str,
    structured: dict[str, Any],
    target: str | None = None,
    seed_papers: list[str] | None = None,
) -> dict[str, Any]:
    """[위임/2단계] 직접 수행한 구조화 결과를 제출한다 — 검증 통과 시에만 저장.

    structured는 get_intake_context의 output_schema를 따라야 한다
    (3요소 + 4-facet + english_abstract + facets_en 전부 필수).
    검증 실패 시 저장하지 않고 사유를 반환하니 고쳐서 재제출하라.
    API 경로(register_idea)와 동일한 검증·저장 경로를 통과한다.
    """
    instructions = llm.load_prompt("p1_idea_structurer").replace("{idea_text}", raw_text)
    schema = DelegatedIntake.model_json_schema()
    conn = _open()
    try:
        try:
            result = DelegatedIntake.model_validate(structured)
        except ValidationError as e:
            _log_delegated(conn, "P1", instructions, schema,
                           json.dumps(structured, ensure_ascii=False, default=str), ok=False)
            raise ToolError(f"구조화 검증 실패 — 아래 사유를 고쳐 재제출하세요:\n{e}")
        idea_id, seeds = intake.insert_idea(conn, raw_text, result, seed_papers, target)
        _log_delegated(conn, "P1", instructions, schema, result.model_dump_json(), ok=True)
        return {
            "id": idea_id,
            "status": "draft",
            "seed_papers": seeds,
            "next": f"서베이: uv run triage survey {idea_id}",
        }
    finally:
        conn.close()


@mcp.tool()
def get_novelty_context(idea_id: int) -> dict[str, Any]:
    """[위임/1단계] novelty 판정(P7)을 직접 수행하기 위한 컨텍스트를 받는다.

    반환: {instructions: P7 정의문·규칙 전문(수정 금지 정의문 포함), icl_examples:
    expert-labeled 판정 예시, idea: 영문 4-facet + english_abstract, top10:
    (번호, title, abstract), output_schema}. instructions의 {슬롯}들은 이 필드들로
    대체해 읽어라. 판정은 반드시 top10 목록 안에서만 [번호] 인용하고, reasoning은
    한국어로 작성해 submit_novelty로 제출하라. survey가 선행돼야 한다.
    """
    conn = _open()
    try:
        idea = _fetch_idea(conn, idea_id)
        top10 = conn.execute(
            """
            SELECT ip.facet_rank AS n, p.title, p.abstract
            FROM idea_papers ip JOIN papers p ON p.id = ip.paper_id
            WHERE ip.idea_id = ? AND ip.facet_rank IS NOT NULL
            ORDER BY ip.facet_rank LIMIT 10
            """,
            (idea_id,),
        ).fetchall()
        if not top10:
            raise ToolError(
                f"아이디어 {idea_id}의 survey 미실행 — "
                f"CLI에서 uv run triage survey {idea_id} 를 먼저 실행하세요."
            )
        icl_n = config.load_config()["params"].get("icl_examples", 8)
        icl = conn.execute(
            "SELECT idea_text, papers_json, label, reasoning FROM novelty_examples "
            "ORDER BY id LIMIT ?", (icl_n,),
        ).fetchall()
        if not icl:
            raise ToolError("novelty_examples가 비어 있음 — scripts/seed_icl.py를 먼저 실행하세요.")
        abstract = evaluate.ensure_english_abstract(conn, idea)
        facets = evaluate.ensure_english_facets(conn, idea)
        return {
            "instructions": llm.load_prompt("p7_novelty_judge"),
            # ICL 논문 초록은 API 경로(evaluate._load_icl_examples)와 동일하게 600자 절단
            # — 컨텍스트 비대화 방지 (전문 그대로면 150k자를 넘겨 소비 불가)
            "icl_examples": [
                {"idea": r["idea_text"],
                 "papers": [{"title": p["title"], "abstract": p["abstract"][:600]}
                            for p in json.loads(r["papers_json"])],
                 "label": r["label"], "reasoning": r["reasoning"]}
                for r in icl
            ],
            "idea": {"english_abstract": abstract, **facets},
            "top10": [dict(r) for r in top10],
            "output_schema": NoveltyPayload.model_json_schema(),
            "note": "판정 결과를 submit_novelty(idea_id, verdict, reasoning, closest_papers)로 제출",
        }
    finally:
        conn.close()


@mcp.tool()
def submit_novelty(
    idea_id: int,
    verdict: str,
    reasoning: str,
    closest_papers: list[int],
    overwrite: bool = False,
) -> dict[str, Any]:
    """[위임/2단계] 직접 수행한 novelty 판정을 제출한다 — 검증 통과 시에만 저장.

    검증: verdict는 novel|not_novel, closest_papers와 reasoning의 [n] 인용은
    전부 top-10 범위 안이어야 한다 (위반 시 저장하지 않고 사유 반환 — 고쳐서 재제출).
    "(top-10 논문 기준 판정)" 문구는 자동으로 붙는다. 이미 novelty 평가가 있으면
    overwrite=True가 필요하다.
    """
    instructions = llm.load_prompt("p7_novelty_judge")
    schema = NoveltyPayload.model_json_schema()
    conn = _open()
    try:
        _fetch_idea(conn, idea_id)
        n_top = conn.execute(
            "SELECT count(*) FROM idea_papers WHERE idea_id = ? AND facet_rank IS NOT NULL",
            (idea_id,),
        ).fetchone()[0]
        if n_top == 0:
            raise ToolError(
                f"아이디어 {idea_id}의 survey 미실행 — uv run triage survey {idea_id} 먼저."
            )
        _guard_overwrite(conn, idea_id, "novelty", overwrite)
        try:
            payload = NoveltyPayload(
                verdict=verdict, reasoning=reasoning, closest_papers=closest_papers
            )
        except ValidationError as e:
            _log_delegated(conn, "P7", instructions, schema, reasoning[:500], ok=False)
            raise ToolError(f"스키마 검증 실패 — 고쳐서 재제출하세요:\n{e}")
        violations = evaluate._novelty_violations(payload, min(n_top, 10))
        if violations:
            _log_delegated(conn, "P7", instructions, schema, payload.model_dump_json(), ok=False)
            raise ToolError(
                "인용 검증 실패 — 저장하지 않았습니다. top-10 범위(1~{})의 번호만 "
                "인용해 재제출하세요:\n- {}".format(min(n_top, 10), "\n- ".join(violations))
            )
        scope_note = "(top-10 논문 기준 판정)"
        if scope_note not in payload.reasoning:
            payload.reasoning = f"{payload.reasoning.rstrip()} {scope_note}"
        evaluate._store_evaluation(
            conn, idea_id, "novelty", payload.model_dump_json(), "P7", model=DELEGATED_MODEL
        )
        _log_delegated(conn, "P7", instructions, schema, payload.model_dump_json(), ok=True)
        evaluate._maybe_mark_evaluated(conn, idea_id)
        return {"idea_id": idea_id, "axis": "novelty", "stored": True,
                "verdict": payload.verdict.value, "model": DELEGATED_MODEL}
    finally:
        conn.close()


@mcp.tool()
def get_feasibility_context(idea_id: int) -> dict[str, Any]:
    """[위임/1단계] feasibility 채점(P8)을 직접 수행하기 위한 컨텍스트를 받는다.

    반환: {instructions: P8 지시문 전문(kill question 선행·최솟값 수렴 규칙 포함),
    resource_profile: 리소스 프로필+보유 자산(assets — 외부 의존으로 오인 금지),
    idea: 구조화 전문, output_schema}. instructions의 {슬롯}들은 이 필드들로 대체해
    읽어라. 반드시 kill questions를 채점보다 먼저 생성하고, 종합 점수는 최솟값에
    수렴시킨 뒤 submit_feasibility로 제출하라.
    """
    conn = _open()
    try:
        idea = _fetch_idea(conn, idea_id)
        return {
            "instructions": llm.load_prompt("p8_feasibility_scorer"),
            "resource_profile": config.load_config()["resource_profile"],
            "idea": {k: idea[k] for k in
                     ("problem", "methods", "experiments", "resources_needed")},
            "output_schema": FeasibilityPayload.model_json_schema(),
            "note": "판정 결과를 submit_feasibility(idea_id, payload=<JSON>)로 제출",
        }
    finally:
        conn.close()


@mcp.tool()
def submit_feasibility(
    idea_id: int, payload: dict[str, Any], overwrite: bool = False
) -> dict[str, Any]:
    """[위임/2단계] 직접 수행한 feasibility 채점을 제출한다 — 검증 통과 시에만 저장.

    검증: kill_questions 정확히 3개, scores 4항목 각 1~5, 그리고 최솟값 수렴 규칙을
    코드로도 강제한다 — feasibility가 min(scores)+1을 초과하면 거부 (평균 금지).
    실패 시 저장하지 않고 사유를 반환하니 고쳐서 재제출하라. 이미 feasibility 평가가
    있으면 overwrite=True가 필요하다.
    """
    instructions = llm.load_prompt("p8_feasibility_scorer")
    schema = FeasibilityPayload.model_json_schema()
    conn = _open()
    try:
        _fetch_idea(conn, idea_id)
        _guard_overwrite(conn, idea_id, "feasibility", overwrite)
        try:
            result = FeasibilityPayload.model_validate(payload)
        except ValidationError as e:
            _log_delegated(conn, "P8", instructions, schema,
                           json.dumps(payload, ensure_ascii=False, default=str), ok=False)
            raise ToolError(f"스키마 검증 실패 — 고쳐서 재제출하세요:\n{e}")
        s = result.scores
        floor = min(s.data_access, s.compute_fit, s.time_fit, s.dependency_risk)
        if result.feasibility > floor + 1:
            _log_delegated(conn, "P8", instructions, schema, result.model_dump_json(), ok=False)
            raise ToolError(
                f"최솟값 수렴 규칙 위반 — 종합 {result.feasibility}은 min(scores)+1={floor + 1}을 "
                "초과할 수 없습니다 (가장 약한 고리가 프로젝트를 죽인다). 종합을 낮춰 재제출하세요."
            )
        evaluate._store_evaluation(
            conn, idea_id, "feasibility", result.model_dump_json(), "P8", model=DELEGATED_MODEL
        )
        _log_delegated(conn, "P8", instructions, schema, result.model_dump_json(), ok=True)
        evaluate._maybe_mark_evaluated(conn, idea_id)
        return {"idea_id": idea_id, "axis": "feasibility", "stored": True,
                "feasibility": result.feasibility, "model": DELEGATED_MODEL}
    finally:
        conn.close()


@mcp.tool()
def get_evaluation_context(idea_id: int, axis: str) -> dict[str, Any]:
    """축 이름으로 판단 위임 컨텍스트를 받는 디스패처.

    novelty | feasibility만 위임 가능. soundness/contribution은 S2 검색이 결합된
    다중 콜 파이프라인이라 위임을 지원하지 않는다 — CLI로 실행해야 한다.
    """
    if axis == "novelty":
        return get_novelty_context(idea_id)
    if axis == "feasibility":
        return get_feasibility_context(idea_id)
    if axis in ("soundness", "contribution"):
        raise ToolError(
            f"{axis} 축은 S2 검색 결합 다중 콜 파이프라인이라 위임 미지원 — "
            f"CLI에서 uv run triage eval {idea_id} --axis {axis} 를 실행하세요."
        )
    raise ToolError(f"알 수 없는 축: {axis} (위임 가능: novelty, feasibility)")


def main() -> None:
    mcp.run()  # stdio transport


if __name__ == "__main__":
    main()
