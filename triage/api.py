"""FastAPI 앱 (포트 8007 — DESIGN.md §5). 프론트엔드용 심사 창구.

기동: uv run uvicorn triage.api:app --port 8007

읽기 + decide + 등록(register) + 파이프라인 실행 트리거를 제공한다.
장기 실행 작업(survey/eval)은 인라인으로 돌리지 않고 jobs 큐에 넣어 분리 프로세스가
처리한다 — 프론트는 job_id로 상태를 폴링한다. 등록(P1 1콜)만 인라인.
비즈니스 로직은 gate/intake/evaluate/jobs를 그대로 호출한다 (API에 로직 중복 금지).
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import asynccontextmanager
from typing import Any, Iterator, Literal

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator

from . import config, db, gate, intake, jobs
from .evaluate import AXES, latest_evaluations
from .jobs import kind_display


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db(config.db_path())
    yield


app = FastAPI(title="Triage API", version="0.2.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],  # 개발용 프론트 (Vite)
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


def get_conn() -> Iterator[sqlite3.Connection]:
    conn = db.connect(config.db_path())
    try:
        yield conn
    finally:
        conn.close()


# ---------------------------------------------------------------- 응답 스키마


class IdeaSummary(BaseModel):
    id: int
    title: str = Field(description="problem 첫 문장(없으면 raw_text) 100자 truncate")
    status: str
    target: str | None
    created_at: str
    verdict: str | None = Field(description="최종 decision verdict (없으면 null)")
    gate_recommendation: str | None = Field(
        description="확정 전 케이스의 게이트 권고 (go|pivot|kill, 가도장용 — 확정 있으면 null)"
    )
    axes_done: list[str]
    lineage_hint: list[int] = Field(description="decision reason에서 추출한 관련 아이디어 id")


class EvaluationOut(BaseModel):
    axis: str
    model: str
    created_at: str
    payload: dict[str, Any]


class DecisionOut(BaseModel):
    verdict: str
    reason: str
    decided_at: str


class TopPaperOut(BaseModel):
    facet_rank: int
    title: str
    year: int | None
    url: str | None
    source: str


class IdeaDetail(BaseModel):
    id: int
    raw_text: str
    problem: str | None
    methods: str | None
    experiments: str | None
    purpose: str | None
    mechanism: str | None
    evaluation: str | None
    application: str | None
    resources_needed: str | None
    seed_papers: list[str]
    target: str | None
    status: str
    created_at: str
    experiments_inferred: bool
    english_abstract: str | None
    evaluations: dict[str, EvaluationOut] = Field(description="축별 최신 평가")
    decisions: list[DecisionOut]
    top_papers: list[TopPaperOut] = Field(description="survey top-10, facet_rank 순")
    scaffold_path: str | None


class GateOut(BaseModel):
    recommendation: Literal["go", "pivot", "kill", "pending", "hold"]
    reason: str
    axes_summary: dict[str, str | None]


class DecideIn(BaseModel):
    verdict: Literal["go", "pivot", "kill"]
    reason: str
    force: bool = False

    @field_validator("reason")
    @classmethod
    def reason_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("reason이 비어 있습니다.")
        return v


class DecideOut(BaseModel):
    idea_id: int
    verdict: str
    old_status: str
    new_status: str


class RegisterIn(BaseModel):
    raw_text: str
    target: str | None = None
    seed_papers: list[str] = Field(default_factory=list)

    @field_validator("raw_text")
    @classmethod
    def not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("raw_text가 비어 있습니다.")
        return v


class RegisterOut(BaseModel):
    id: int
    status: str
    seed_papers: list[str]


class RunIn(BaseModel):
    kind: Literal["survey", "eval"]
    axis: Literal["soundness", "contribution", "novelty", "feasibility"] | None = None


class RunOut(BaseModel):
    job_id: int
    idea_id: int
    kind: str
    status: str = "queued"


class JobOut(BaseModel):
    id: int
    idea_id: int | None
    kind: str
    status: str
    error: str | None
    created_at: str
    finished_at: str | None


class LlmModelUsage(BaseModel):
    model: str
    calls: int
    failed: int
    output_chars: int


class LlmCallsStats(BaseModel):
    total: int
    failed: int
    by_model: list[LlmModelUsage]
    note: str = "입력 토큰 미기록 — 정확한 비용 집계 불가, 콜 수·출력량만 제공 (BACKLOG 참조)"


class StatsOut(BaseModel):
    total_ideas: int
    status_counts: dict[str, int]
    llm_calls: LlmCallsStats


# ---------------------------------------------------------------- 헬퍼

_LINEAGE_ARROW = re.compile(r"\d+(?:→\d+)+")
_LINEAGE_REF = re.compile(r"(?:아이디어\s*|\b)(\d+)\s*번")


def _lineage_hint(conn: sqlite3.Connection, idea_id: int, reasons: list[str]) -> list[int]:
    """decision reason에서 참조된 다른 아이디어 id를 best-effort 추출."""
    ids: set[int] = set()
    for reason in reasons:
        for chain in _LINEAGE_ARROW.findall(reason):
            ids.update(int(x) for x in chain.split("→"))
        ids.update(int(m) for m in _LINEAGE_REF.findall(reason))
    ids.discard(idea_id)
    if not ids:
        return []
    existing = {
        r["id"] for r in conn.execute(
            f"SELECT id FROM ideas WHERE id IN ({','.join('?' * len(ids))})",
            sorted(ids),
        )
    }
    return sorted(ids & existing)


# ---------------------------------------------------------------- 엔드포인트


@app.get("/ideas", response_model=list[IdeaSummary])
def list_ideas(status: str | None = None, conn: sqlite3.Connection = Depends(get_conn)):
    if status:
        rows = conn.execute(
            "SELECT * FROM ideas WHERE status = ? ORDER BY id", (status,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM ideas ORDER BY id").fetchall()

    out = []
    for row in rows:
        decisions = conn.execute(
            "SELECT verdict, reason FROM decisions WHERE idea_id = ? ORDER BY id",
            (row["id"],),
        ).fetchall()
        axes = [
            r["axis"] for r in conn.execute(
                "SELECT DISTINCT axis FROM evaluations WHERE idea_id = ?", (row["id"],)
            )
        ]
        # 확정 전 케이스만 게이트 권고를 계산 (가도장) — pending/hold는 도장 없음
        recommendation = None
        if not decisions:
            rec, _ = gate.recommend(conn, row["id"])
            recommendation = rec if rec in ("go", "pivot", "kill") else None
        out.append(IdeaSummary(
            id=row["id"],
            title=db.title_of(row),
            status=row["status"],
            target=row["target"],
            created_at=row["created_at"],
            verdict=decisions[-1]["verdict"] if decisions else None,
            gate_recommendation=recommendation,
            axes_done=sorted(axes),
            lineage_hint=_lineage_hint(conn, row["id"], [d["reason"] for d in decisions]),
        ))
    return out


@app.get("/ideas/{idea_id}", response_model=IdeaDetail)
def get_idea(idea_id: int, conn: sqlite3.Connection = Depends(get_conn)):
    row = conn.execute("SELECT * FROM ideas WHERE id = ?", (idea_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"idea {idea_id} not found")

    evaluations = {
        axis: EvaluationOut(
            axis=axis, model=ev["model"], created_at=ev["created_at"],
            payload=json.loads(ev["payload_json"]),
        )
        for axis, ev in latest_evaluations(conn, idea_id).items()
    }
    decisions = [
        DecisionOut(**dict(r)) for r in conn.execute(
            "SELECT verdict, reason, decided_at FROM decisions WHERE idea_id = ? ORDER BY id",
            (idea_id,),
        )
    ]
    top_papers = [
        TopPaperOut(**dict(r)) for r in conn.execute(
            """
            SELECT ip.facet_rank, p.title, p.year, p.url, ip.source
            FROM idea_papers ip JOIN papers p ON p.id = ip.paper_id
            WHERE ip.idea_id = ? AND ip.facet_rank IS NOT NULL
            ORDER BY ip.facet_rank
            """,
            (idea_id,),
        )
    ]
    scaffold = conn.execute(
        "SELECT scaffold_path FROM experiments WHERE idea_id = ? "
        "AND scaffold_path IS NOT NULL ORDER BY id DESC LIMIT 1",
        (idea_id,),
    ).fetchone()

    return IdeaDetail(
        **{k: row[k] for k in (
            "id", "raw_text", "problem", "methods", "experiments", "purpose",
            "mechanism", "evaluation", "application", "resources_needed",
            "target", "status", "created_at", "english_abstract",
        )},
        seed_papers=json.loads(row["seed_papers"] or "[]"),
        experiments_inferred=bool(row["experiments_inferred"]),
        evaluations=evaluations,
        decisions=decisions,
        top_papers=top_papers,
        scaffold_path=scaffold["scaffold_path"] if scaffold else None,
    )


@app.get("/ideas/{idea_id}/gate", response_model=GateOut)
def get_gate(idea_id: int, conn: sqlite3.Connection = Depends(get_conn)):
    if conn.execute("SELECT 1 FROM ideas WHERE id = ?", (idea_id,)).fetchone() is None:
        raise HTTPException(status_code=404, detail=f"idea {idea_id} not found")
    verdict, message = gate.recommend(conn, idea_id)  # CLI와 동일 규칙, status 변경 없음
    return GateOut(
        recommendation=verdict, reason=message,
        axes_summary=gate.axes_summary(conn, idea_id),
    )


@app.post("/ideas/{idea_id}/decide", response_model=DecideOut)
def post_decide(idea_id: int, body: DecideIn, conn: sqlite3.Connection = Depends(get_conn)):
    """상태를 바꾸는 유일한 엔드포인트 — 검증은 CLI decide와 동일 (gate.apply_decision)."""
    try:
        old_status, new_status = gate.apply_decision(
            conn, idea_id, body.verdict, body.reason, body.force
        )
    except LookupError:
        raise HTTPException(status_code=404, detail=f"idea {idea_id} not found")
    except gate.DecisionBlocked as e:
        raise HTTPException(status_code=409, detail=str(e))
    return DecideOut(
        idea_id=idea_id, verdict=body.verdict,
        old_status=old_status, new_status=new_status,
    )


@app.post("/ideas", response_model=RegisterOut)
def register_idea(body: RegisterIn, conn: sqlite3.Connection = Depends(get_conn)):
    """새 아이디어 등록 — P1 구조화 1콜(수 초~수십 초)이라 인라인. CLI add와 동일 경로."""
    if not config.get_secret("anthropic_api_key"):
        raise HTTPException(
            status_code=503,
            detail="ANTHROPIC_API_KEY 미설정 — .env에 키를 넣고 서버를 재기동하세요.",
        )
    idea_id, _, seeds = intake.add_idea(conn, body.raw_text, body.seed_papers, body.target)
    return RegisterOut(id=idea_id, status="draft", seed_papers=seeds)


@app.post("/ideas/{idea_id}/run", response_model=RunOut)
def run_pipeline(idea_id: int, body: RunIn, conn: sqlite3.Connection = Depends(get_conn)):
    """survey/eval을 jobs 큐에 등록하고 즉시 반환 — 분리 프로세스가 처리, /jobs로 폴링.

    eval은 axis 필수. soundness/contribution/novelty는 survey(top-10)가 선행돼야 한다
    (프론트가 순서를 강제하지만, 미선행 시 job이 실패로 기록되고 error에 힌트가 남는다).
    """
    if conn.execute("SELECT 1 FROM ideas WHERE id = ?", (idea_id,)).fetchone() is None:
        raise HTTPException(status_code=404, detail=f"idea {idea_id} not found")
    if body.kind == "eval" and body.axis is None:
        raise HTTPException(status_code=422, detail="eval에는 axis가 필요합니다.")
    params = {"axis": body.axis} if body.kind == "eval" else {}
    job_id = jobs.enqueue(body.kind, idea_id, params)
    label = f"{body.kind}({body.axis})" if body.axis else body.kind
    return RunOut(job_id=job_id, idea_id=idea_id, kind=label)


@app.get("/jobs", response_model=list[JobOut])
def list_jobs(
    limit: int = 20, idea_id: int | None = None,
    conn: sqlite3.Connection = Depends(get_conn),
):
    if idea_id is not None:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE idea_id = ? ORDER BY id DESC LIMIT ?", (idea_id, limit)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [
        JobOut(
            id=r["id"], idea_id=r["idea_id"], kind=kind_display(r), status=r["status"],
            error=r["error"], created_at=r["created_at"], finished_at=r["finished_at"],
        )
        for r in rows
    ]


@app.get("/stats", response_model=StatsOut)
def get_stats(conn: sqlite3.Connection = Depends(get_conn)):
    status_counts = {
        r["status"]: r["c"] for r in conn.execute(
            "SELECT status, count(*) c FROM ideas GROUP BY status"
        )
    }
    by_model = [
        LlmModelUsage(
            model=r["model"], calls=r["n"], failed=r["failed"],
            output_chars=r["out_chars"] or 0,
        )
        for r in conn.execute(
            "SELECT model, count(*) n, sum(ok = 0) failed, "
            "sum(length(output)) out_chars FROM llm_calls GROUP BY model"
        )
    ]
    return StatsOut(
        total_ideas=sum(status_counts.values()),
        status_counts=status_counts,
        llm_calls=LlmCallsStats(
            total=sum(m.calls for m in by_model),
            failed=sum(m.failed for m in by_model),
            by_model=by_model,
        ),
    )


if __name__ == "__main__":
    import uvicorn

    cfg = config.load_config().get("api", {})
    uvicorn.run(app, host=cfg.get("host", "127.0.0.1"), port=cfg.get("port", 8007))
