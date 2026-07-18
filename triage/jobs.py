"""비동기 작업 큐 (DESIGN.md §5 — survey/eval은 오래 걸리므로 큐 + Telegram 알림).

동작 방식 (작업 타입 무관):
- enqueue(): jobs 테이블에 queued 행 삽입 + 그 작업만 처리하는 분리(detached)
  프로세스를 스폰 → CLI는 즉시 반환.
- `python -m triage.jobs --worker`: APScheduler 상주 워커 — 큐를 폴링해 밀린
  작업을 소비 (Pi 배포용, CLI로는 `triage worker`).
- 두 경로가 겹쳐도 안전: 클레임이 원자적(UPDATE ... WHERE status='queued').

완료/실패 시 Telegram 1줄 알림 (notify.py, 미설정이면 스킵).
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

from . import config, db, notify

logger = logging.getLogger("triage.jobs")

# ------------------------------------------------------------------ 러너 (작업 타입별)


def _run_survey(conn: sqlite3.Connection, job: sqlite3.Row) -> str:
    from . import survey

    params = json.loads(job["params"] or "{}")
    fixture = Path(params["fixture"]) if params.get("fixture") else None
    results = survey.run_survey(conn, job["idea_id"], fixture)
    return f"top-{sum(1 for *_, r in results if r)} 확정"


def _run_eval(conn: sqlite3.Connection, job: sqlite3.Row) -> str:
    from . import evaluate

    axis = json.loads(job["params"] or "{}").get("axis")
    _, summary = evaluate.run_eval(conn, job["idea_id"], axis)
    return summary


def _run_test(conn: sqlite3.Connection, job: sqlite3.Row) -> str:
    seconds = json.loads(job["params"] or "{}").get("seconds", 5)
    time.sleep(seconds)
    return f"sleep {seconds}s 완료"


RUNNERS: dict[str, Callable[[sqlite3.Connection, sqlite3.Row], str]] = {
    "survey": _run_survey,
    "eval": _run_eval,
    "test": _run_test,
}


def kind_display(job: sqlite3.Row) -> str:
    if job["kind"] == "eval":
        axis = json.loads(job["params"] or "{}").get("axis", "?")
        return f"eval({axis})"
    return job["kind"]


# ------------------------------------------------------------------ 큐 조작


def enqueue(
    kind: str, idea_id: int | None, params: dict | None = None, spawn: bool = True
) -> int:
    """작업을 큐에 넣고 분리 프로세스를 스폰한다. job id 반환."""
    if kind not in RUNNERS:
        raise ValueError(f"알 수 없는 작업 타입: {kind} (허용: {', '.join(RUNNERS)})")
    conn = db.connect(config.db_path())
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO jobs (idea_id, kind, params) VALUES (?, ?, ?)",
                (idea_id, kind, json.dumps(params or {}, ensure_ascii=False)),
            )
        job_id = cur.lastrowid
    finally:
        conn.close()
    if spawn:
        _spawn_runner(job_id)
    return job_id


def _spawn_runner(job_id: int) -> None:
    """해당 작업만 처리하고 종료하는 분리 프로세스."""
    kwargs: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        kwargs["creationflags"] = 0x00000008 | 0x00000200
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen([sys.executable, "-m", "triage.jobs", str(job_id)], **kwargs)


def _claim(conn: sqlite3.Connection, job_id: int) -> bool:
    """queued -> running 원자 전이. 이미 다른 프로세스가 잡았으면 False."""
    with conn:
        cur = conn.execute(
            "UPDATE jobs SET status = 'running' WHERE id = ? AND status = 'queued'",
            (job_id,),
        )
    return cur.rowcount == 1


def execute_job(job_id: int) -> None:
    """작업 하나를 클레임해 실행하고 상태 갱신 + 알림."""
    conn = db.connect(config.db_path())
    try:
        if not _claim(conn, job_id):
            logger.info("작업 %d: 이미 처리 중/완료 — 스킵", job_id)
            return
        job = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        label = f"idea#{job['idea_id']}" if job["idea_id"] else "job"
        try:
            summary = RUNNERS[job["kind"]](conn, job)
            with conn:
                conn.execute(
                    "UPDATE jobs SET status='done', finished_at=datetime('now') WHERE id=?",
                    (job_id,),
                )
            notify.send(f"[Triage] {label} {kind_display(job)} 완료 — {summary}")
        except Exception as e:
            logger.exception("작업 %d 실패", job_id)
            with conn:
                conn.execute(
                    "UPDATE jobs SET status='failed', error=?, finished_at=datetime('now') "
                    "WHERE id=?",
                    (str(e)[:500], job_id),
                )
            notify.send(f"[Triage] {label} {kind_display(job)} 실패 — {str(e)[:120]}")
    finally:
        conn.close()


def process_queue() -> int:
    """밀린 queued 작업을 전부 소비. 처리한 개수 반환 (워커 폴링용)."""
    conn = db.connect(config.db_path())
    try:
        ids = [r["id"] for r in conn.execute("SELECT id FROM jobs WHERE status='queued' ORDER BY id")]
    finally:
        conn.close()
    for job_id in ids:
        execute_job(job_id)
    return len(ids)


def run_worker(poll_seconds: int = 3) -> None:
    """APScheduler 상주 워커 — 큐를 주기 폴링 (Pi 배포용, Ctrl+C로 종료)."""
    from apscheduler.schedulers.blocking import BlockingScheduler

    logger.info("워커 시작 (폴링 %ds) — DB: %s", poll_seconds, config.db_path())
    scheduler = BlockingScheduler()
    scheduler.add_job(process_queue, "interval", seconds=poll_seconds, max_instances=1)
    process_queue()  # 시작 시 밀린 작업 즉시 소비
    scheduler.start()


# ------------------------------------------------------------------ 진입점 (분리 프로세스/워커)

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Triage 작업 실행기")
    parser.add_argument("job_id", nargs="?", type=int, help="이 작업 하나만 실행 후 종료")
    parser.add_argument("--worker", action="store_true", help="APScheduler 상주 워커로 실행")
    parser.add_argument("--poll", type=int, default=3, help="워커 폴링 주기(초)")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.FileHandler(Path("jobs.log"), encoding="utf-8")],
    )
    # httpx INFO는 요청 URL을 통째로 남겨 Telegram 봇 토큰이 로그에 유출됨 — 차단
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if args.worker:
        run_worker(args.poll)
    elif args.job_id is not None:
        execute_job(args.job_id)
    else:
        parser.error("job_id 또는 --worker 필요")
