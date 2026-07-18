"""Gate — go/pivot/kill 권고 산출과 사람의 확정 기록 (DESIGN.md §2.4).

권고(recommend)는 자동 실행 아님 — 확정(apply_decision)은 사람이.
CLI / API / backtest가 공용으로 사용 — 로직은 여기에만 둔다.
"""

from __future__ import annotations

import json
import sqlite3

from . import config
from .evaluate import AXES, latest_evaluations

VERDICT_TO_STATUS = {"go": "go", "pivot": "pivot", "kill": "killed"}


class DecisionBlocked(Exception):
    """novelty/contribution 미평가 상태의 go 확정 시도 (force 없이)."""

    def __init__(self, missing: list[str]):
        self.missing = missing
        super().__init__(
            f"{'/'.join(missing)} 미평가 상태입니다. novelty 판정 없이 GO는 "
            "권장되지 않습니다 (retrieval 근거 부재). force로만 확정 가능."
        )


def axes_summary(conn: sqlite3.Connection, idea_id: int) -> dict[str, str | None]:
    """축별 한 줄 요약. 미평가 축은 None — CLI 테이블과 API가 공용."""
    evals = latest_evaluations(conn, idea_id)
    threshold = config.load_config()["params"].get("feasibility_threshold", 3)
    out: dict[str, str | None] = {}
    for axis in AXES:
        if axis not in evals:
            out[axis] = None
            continue
        p = json.loads(evals[axis]["payload_json"])
        if axis == "feasibility":
            out[axis] = f"{p['feasibility']}/5 (임계 {threshold})"
        elif axis == "soundness":
            out[axis] = f"{p['overall_soundness']}/5"
        elif axis == "novelty":
            out[axis] = p["verdict"]
        else:  # contribution
            out[axis] = "차원 {}개 (S{}/W{})".format(
                len(p["dimensions"]),
                sum(len(d["strengths"]) for d in p["dimensions"]),
                sum(len(d["weaknesses"]) for d in p["dimensions"]),
            )
    return out


def apply_decision(
    conn: sqlite3.Connection, idea_id: int, verdict: str, reason: str, force: bool = False
) -> tuple[str, str]:
    """사람의 확정을 기록하고 status를 바꾼다. 반환: (이전 status, 새 status).

    검증: verdict/reason 형식(ValueError), 아이디어 존재(LookupError),
    go는 novelty/contribution 완비 또는 force(DecisionBlocked).
    kill이어도 모든 데이터 보존.
    """
    if verdict not in VERDICT_TO_STATUS:
        raise ValueError(f"verdict는 go|pivot|kill 중 하나여야 합니다: {verdict}")
    if not reason.strip():
        raise ValueError("reason이 비어 있습니다.")
    idea = conn.execute("SELECT id, status FROM ideas WHERE id = ?", (idea_id,)).fetchone()
    if idea is None:
        raise LookupError(f"아이디어 {idea_id} 없음")

    if verdict == "go":
        missing = [
            a for a in ("novelty", "contribution")
            if a not in latest_evaluations(conn, idea_id)
        ]
        if missing and not force:
            raise DecisionBlocked(missing)

    with conn:
        conn.execute(
            "INSERT INTO decisions (idea_id, verdict, reason) VALUES (?, ?, ?)",
            (idea_id, verdict, reason),
        )
        conn.execute(
            "UPDATE ideas SET status = ? WHERE id = ?",
            (VERDICT_TO_STATUS[verdict], idea_id),
        )
    return idea["status"], VERDICT_TO_STATUS[verdict]


def recommend(conn: sqlite3.Connection, idea_id: int) -> tuple[str, str]:
    """게이트 권고. 반환: (verdict: kill|pivot|go|pending|hold, 권고 메시지).

    hold = feasibility 자체가 미평가 (권고 불가), pending = novelty/contribution 누락.
    """
    evals = latest_evaluations(conn, idea_id)
    payloads = {axis: json.loads(row["payload_json"]) for axis, row in evals.items()}
    threshold = config.load_config()["params"].get("feasibility_threshold", 3)

    if "feasibility" not in payloads:
        return "hold", "권고 보류: feasibility 미평가. 먼저 `triage eval <id> --axis feasibility`."

    feasibility = payloads["feasibility"]["feasibility"]
    if feasibility < threshold:
        return "kill", (
            f"KILL — feasibility {feasibility}/5 < {threshold}. "
            "Ideation-Execution Gap 원칙 — novelty와 무관하게 실행 격차로 kill."
        )

    missing = [a for a in ("novelty", "contribution") if a not in payloads]
    if missing:
        return "pending", (
            f"PENDING ({'/'.join(missing)} 미평가). "
            "축 누락 상태에서는 GO/PIVOT 권고를 내지 않습니다."
        )

    not_novel = payloads["novelty"]["verdict"] == "not_novel"
    dims = payloads["contribution"]["dimensions"]
    if not_novel and all(len(d["weaknesses"]) > len(d["strengths"]) for d in dims):
        return "kill", (
            "KILL — not_novel이고 contribution 전 차원에서 weaknesses 우세. "
            f"근거: {payloads['novelty']['reasoning'][:200]}"
        )
    if not_novel:
        strong_dims = [d["name"] for d in dims if d["strengths"]]
        return "pivot", (
            f"PIVOT — not_novel이지만 strengths가 있는 차원 존재: {', '.join(strong_dims)}. "
            "해당 차원 중심 재설계를 검토하라."
        )
    return "go", "GO — feasibility 통과 + novel 판정. Scaffold 단계로 진행 가능."