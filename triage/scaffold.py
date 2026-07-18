"""Scaffold — GO 확정 아이디어의 실험 골격 생성 (DESIGN.md §2.5).

전체 자동 실행까지는 안 감 — toy 실험 준비까지만 하고 실행·해석은 사람.
soundness/contribution의 Suggestions와 feasibility의 어휘/OOV 계열 kill question을
baseline.py 최상단에 # TODO(triage): 주석으로 삽입한다.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from pathlib import Path

from . import config, llm
from .evaluate import latest_evaluations
from .models import ScaffoldFile, ScaffoldFileContent, ScaffoldPlan

logger = logging.getLogger("triage.scaffold")

# 생성 순서: 데이터 -> 본체 -> 판정 -> 문서 (README는 실제 코드를 문서화하도록 마지막)
REQUIRED_FILES = ("data.py", "baseline.py", "eval.py", "README.md")
MAX_EXTRA_FILES = 2
# TODO 최상단 배치 우선순위 키워드 (OOV 버킷 처리, 매핑 가이드라인 등)
PRIORITY_RE = re.compile(r"OOV|어휘|매핑 가이드", re.IGNORECASE)


class ScaffoldError(RuntimeError):
    pass


def collect_todos(conn: sqlite3.Connection, idea_id: int) -> list[str]:
    """평가 산출물에서 TODO 주석 소스 수집. 우선순위 키워드 매칭 항목이 최상단."""
    evals = latest_evaluations(conn, idea_id)
    todos: list[str] = []
    if "feasibility" in evals:
        payload = json.loads(evals["feasibility"]["payload_json"])
        todos += [
            f"[kill question] {q}" for q in payload.get("kill_questions", [])
            if PRIORITY_RE.search(q)
        ]
    if "contribution" in evals:
        payload = json.loads(evals["contribution"]["payload_json"])
        for d in payload.get("dimensions", []):
            todos += [f"(contribution/{d['name']}) {s}" for s in d.get("suggestions", [])]
    if "soundness" in evals:
        payload = json.loads(evals["soundness"]["payload_json"])
        for m in payload.get("methods", []):
            todos += [f"(soundness/{m['name']}) {s}" for s in m.get("suggestions", [])]
    todos.sort(key=lambda t: 0 if PRIORITY_RE.search(t) else 1)  # stable — 그룹 내 순서 유지
    return todos


def _idea_context(idea: sqlite3.Row) -> str:
    parts = [f"raw: {idea['raw_text']}"]
    for f in ("problem", "methods", "experiments", "english_abstract"):
        if idea[f]:
            parts.append(f"{f}: {idea[f]}")
    return "\n\n".join(parts)


def _eval_context(conn: sqlite3.Connection, idea_id: int) -> str:
    evals = latest_evaluations(conn, idea_id)
    lines = []
    if "soundness" in evals:
        p = json.loads(evals["soundness"]["payload_json"])
        lines.append(f"soundness {p['overall_soundness']}/5: {p['summary']}")
    if "contribution" in evals:
        p = json.loads(evals["contribution"]["payload_json"])
        lines.append(f"contribution: {p['summary']}")
    if "novelty" in evals:
        p = json.loads(evals["novelty"]["payload_json"])
        lines.append(f"novelty {p['verdict']}: {p['reasoning'][:400]}")
    return "\n\n".join(lines) or "(평가 요약 없음)"


def _unique_dir(base: Path) -> Path:
    if not base.exists():
        return base
    for i in range(2, 100):
        candidate = base.with_name(f"{base.name}-{i}")
        if not candidate.exists():
            return candidate
    raise ScaffoldError(f"실험 디렉토리 이름 충돌: {base}")


def _generate_files(
    conn: sqlite3.Connection, plan: ScaffoldPlan, idea_context: str, notes: str
) -> list[ScaffoldFile]:
    """P9b — 파일을 하나씩 생성 (거대 단일 출력 회피 + 인터페이스 정합).

    앞서 생성된 파일 전체를 컨텍스트로 넘겨 함수명/포맷이 어긋나지 않게 한다.
    """
    purposes = {f.path: f.purpose for f in plan.files}
    extras = [p for p in purposes if p not in REQUIRED_FILES][:MAX_EXTRA_FILES]
    # 보조 모듈 -> data -> baseline -> eval -> README 순
    order = extras + [p for p in REQUIRED_FILES]

    template = llm.load_prompt("p9b_file_writer")
    base = (
        template
        .replace("{slug}", plan.slug)
        .replace("{design_notes}", plan.design_notes)
        .replace("{file_plans}", "\n".join(f"- {f.path}: {f.purpose}" for f in plan.files))
        .replace("{idea_context}", idea_context)
        .replace("{notes}", notes)
    )
    written: list[ScaffoldFile] = []
    for path in order:
        written_block = "\n\n".join(
            f"### {f.path}\n```\n{f.content}\n```" for f in written
        ) or "(아직 없음)"
        prompt = (
            base
            .replace("{written}", written_block)
            .replace("{path}", path)
            .replace("{purpose}", purposes.get(path, "계획에 따라 작성"))
        )
        result: ScaffoldFileContent = llm.call_llm(
            conn, "P9b", prompt, ScaffoldFileContent, max_tokens=8192
        )
        written.append(ScaffoldFile(path=path, content=result.content))
        logger.info("파일 생성: %s (%d자)", path, len(result.content))
    return written


def run_scaffold(
    conn: sqlite3.Connection, idea_id: int, notes: str | None = None
) -> Path:
    """status=go 아이디어의 실험 골격을 experiments/<id>_<slug>/에 생성."""
    idea = conn.execute("SELECT * FROM ideas WHERE id = ?", (idea_id,)).fetchone()
    if idea is None:
        raise ScaffoldError(f"아이디어 {idea_id} 없음")
    if idea["status"] != "go":
        raise ScaffoldError(
            f"아이디어 {idea_id}의 status가 '{idea['status']}'입니다. "
            "scaffold는 go 확정 후에만 가능 — gate 확인 후 "
            f"`triage decide {idea_id} go --reason ...`로 확정하세요."
        )

    notes = notes or "(추가 제약 없음 — 아이디어의 최소 검증 실험을 자유 설계)"
    idea_context = _idea_context(idea)
    plan_prompt = (
        llm.load_prompt("p9_scaffolder")
        .replace("{idea_context}", idea_context)
        .replace("{eval_context}", _eval_context(conn, idea_id))
        .replace("{notes}", notes)
    )
    plan: ScaffoldPlan = llm.call_llm(conn, "P9", plan_prompt, ScaffoldPlan)
    logger.info("scaffold 계획: %s — %s", plan.slug, ", ".join(f.path for f in plan.files))

    files = _generate_files(conn, plan, idea_context, notes)

    slug = re.sub(r"[^a-z0-9-]+", "-", plan.slug.lower()).strip("-") or "experiment"
    exp_dir = _unique_dir(Path("experiments") / f"{idea_id}_{slug}")
    exp_dir.mkdir(parents=True)

    todos = collect_todos(conn, idea_id)
    todo_block = "\n".join(f"# TODO(triage): {t}" for t in todos)
    for f in files:
        target = exp_dir / f.path
        if not target.resolve().is_relative_to(exp_dir.resolve()):
            raise ScaffoldError(f"디렉토리 밖 경로: {f.path}")
        target.parent.mkdir(parents=True, exist_ok=True)
        content = f.content
        if f.path == "baseline.py" and todo_block:
            content = f"{todo_block}\n\n{content}"
        target.write_text(content, encoding="utf-8", newline="\n")

    with conn:
        conn.execute(
            "INSERT INTO experiments (idea_id, scaffold_path) VALUES (?, ?)",
            (idea_id, str(exp_dir)),
        )
    logger.info("scaffold 생성: %s (파일 %d개, TODO %d개)", exp_dir, len(files), len(todos))
    return exp_dir


def log_result(
    conn: sqlite3.Connection, idea_id: int, result_text: str, verdict: str
) -> str:
    """실험 결과 기록 + verdict 반영 (DESIGN.md §2.6). 반환: 상태 요약."""
    if verdict not in ("proceed", "pivot", "kill"):
        raise ValueError(f"verdict는 proceed|pivot|kill 중 하나: {verdict}")
    idea = conn.execute("SELECT id, status FROM ideas WHERE id = ?", (idea_id,)).fetchone()
    if idea is None:
        raise ValueError(f"아이디어 {idea_id} 없음")

    with conn:
        row = conn.execute(
            "SELECT id FROM experiments WHERE idea_id = ? AND result_text IS NULL "
            "ORDER BY id DESC LIMIT 1",
            (idea_id,),
        ).fetchone()
        if row:  # scaffold가 만든 미기록 실험에 결과를 채움
            conn.execute(
                "UPDATE experiments SET result_text = ?, verdict = ? WHERE id = ?",
                (result_text, verdict, row["id"]),
            )
        else:
            conn.execute(
                "INSERT INTO experiments (idea_id, result_text, verdict) VALUES (?, ?, ?)",
                (idea_id, result_text, verdict),
            )
        # proceed는 status 유지, pivot/kill은 반영. kill이어도 데이터는 전부 보존.
        new_status = {"pivot": "pivot", "kill": "killed"}.get(verdict)
        if new_status:
            conn.execute("UPDATE ideas SET status = ? WHERE id = ?", (new_status, idea_id))

    status_after = new_status or idea["status"]
    logger.info("실험 기록: idea %d, verdict=%s, status=%s", idea_id, verdict, status_after)
    return status_after
