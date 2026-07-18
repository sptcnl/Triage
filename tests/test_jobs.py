"""작업 큐 + 알림 테스트 — 분리 프로세스 스폰과 LLM은 목킹."""

import pytest
from typer.testing import CliRunner

from triage import cli, db, jobs, notify

runner = CliRunner()


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    monkeypatch.setenv("TRIAGE_DB", str(path))
    conn = db.connect(path)
    conn.execute("INSERT INTO ideas (raw_text) VALUES ('r')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(jobs, "_spawn_runner", lambda job_id: None)  # 스폰 무력화
    return path


@pytest.fixture
def sent(monkeypatch):
    messages = []
    monkeypatch.setattr(notify, "send", lambda text: messages.append(text) or True)
    return messages


def get_job(db_path, job_id):
    conn = db.connect(db_path)
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    conn.close()
    return row


def test_enqueue_creates_queued_row(db_path):
    job_id = jobs.enqueue("test", 1, {"seconds": 0})
    row = get_job(db_path, job_id)
    assert row["status"] == "queued" and row["kind"] == "test"


def test_enqueue_rejects_unknown_kind(db_path):
    with pytest.raises(ValueError):
        jobs.enqueue("deploy", 1)


def test_execute_job_success_notifies(db_path, sent):
    job_id = jobs.enqueue("test", 1, {"seconds": 0})
    jobs.execute_job(job_id)
    row = get_job(db_path, job_id)
    assert row["status"] == "done" and row["finished_at"]
    assert sent == ["[Triage] idea#1 test 완료 — sleep 0s 완료"]


def test_execute_job_failure_records_error_and_notifies(db_path, sent, monkeypatch):
    def boom(conn, job):
        raise RuntimeError("의도된 실패")

    monkeypatch.setitem(jobs.RUNNERS, "test", boom)
    job_id = jobs.enqueue("test", 1)
    jobs.execute_job(job_id)
    row = get_job(db_path, job_id)
    assert row["status"] == "failed" and "의도된 실패" in row["error"]
    assert "실패" in sent[0]


def test_claim_is_atomic(db_path, sent):
    job_id = jobs.enqueue("test", 1, {"seconds": 0})
    jobs.execute_job(job_id)
    jobs.execute_job(job_id)  # 두 번째 실행은 클레임 실패로 no-op
    assert len(sent) == 1


def test_process_queue_drains_all(db_path, sent):
    for _ in range(3):
        jobs.enqueue("test", 1, {"seconds": 0})
    assert jobs.process_queue() == 3
    assert len(sent) == 3


def test_eval_runner_via_queue(db_path, sent, monkeypatch):
    from tests.test_gate_decide import make_payload
    from triage import evaluate

    monkeypatch.setattr(
        evaluate.llm, "call_llm", lambda conn, pid, prompt, model, **kw: make_payload(4)
    )
    job_id = jobs.enqueue("eval", 1, {"axis": "feasibility"})
    jobs.execute_job(job_id)
    assert get_job(db_path, job_id)["status"] == "done"
    assert sent == ["[Triage] idea#1 eval(feasibility) 완료 — feasibility 4/5"]


def test_cli_async_enqueues(db_path):
    result = runner.invoke(cli.app, ["eval", "1", "--axis", "feasibility", "--async"])
    assert result.exit_code == 0, result.output
    assert "작업 1 등록됨" in result.output
    assert get_job(db_path, 1)["status"] == "queued"


def test_cli_jobs_list(db_path):
    jobs.enqueue("test", 1)
    result = runner.invoke(cli.app, ["jobs"])
    assert result.exit_code == 0
    assert "queued" in result.output


def test_notify_skips_silently_without_env(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    assert notify.send("테스트") is False  # 예외 없이 False
