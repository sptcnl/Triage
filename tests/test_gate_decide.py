"""eval(feasibility)/gate/decide 테스트 — LLM은 목킹."""

import json

import pytest
from typer.testing import CliRunner

from triage import cli, db, evaluate
from triage.models import FeasibilityPayload, FeasibilityScores

runner = CliRunner()


def make_payload(feasibility: int) -> FeasibilityPayload:
    return FeasibilityPayload(
        kill_questions=["사인1", "사인2", "사인3"],
        scores=FeasibilityScores(
            data_access=feasibility, compute_fit=feasibility,
            time_fit=feasibility, dependency_risk=feasibility,
        ),
        feasibility=feasibility,
        reasoning="mock",
    )


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    monkeypatch.setenv("TRIAGE_DB", str(path))
    conn = db.connect(path)
    conn.execute(
        "INSERT INTO ideas (raw_text, problem, methods, experiments) "
        "VALUES ('r', 'p', 'm', 'e')"
    )
    conn.commit()
    conn.close()
    return path


def insert_eval(db_path, axis: str, payload: dict):
    conn = db.connect(db_path)
    with conn:
        conn.execute(
            "INSERT INTO evaluations (idea_id, axis, payload_json, model) VALUES (1, ?, ?, 'm')",
            (axis, json.dumps(payload)),
        )
    conn.close()


# ------------------------------------------------------------------ eval


def test_eval_feasibility_stores_evaluation(db_path, monkeypatch):
    monkeypatch.setattr(
        evaluate.llm, "call_llm", lambda conn, pid, prompt, model, **kw: make_payload(4)
    )
    result = runner.invoke(cli.app, ["eval", "1", "--axis", "feasibility"])
    assert result.exit_code == 0, result.output
    assert "kill questions" in result.output

    conn = db.connect(db_path)
    row = conn.execute("SELECT * FROM evaluations WHERE idea_id=1").fetchone()
    conn.close()
    assert row["axis"] == "feasibility"
    assert json.loads(row["payload_json"])["feasibility"] == 4


def test_eval_invalid_axis_exits(db_path):
    result = runner.invoke(cli.app, ["eval", "1", "--axis", "vibes"])
    assert result.exit_code == 1
    assert "알 수 없는 축" in result.output


def test_eval_prompt_injects_resource_profile(db_path, monkeypatch):
    captured = {}

    def fake_call(conn, pid, prompt, model, **kw):
        captured["prompt"] = prompt
        return make_payload(3)

    monkeypatch.setattr(evaluate.llm, "call_llm", fake_call)
    runner.invoke(cli.app, ["eval", "1", "--axis", "feasibility"])
    assert pid_ok(captured["prompt"])


def pid_ok(prompt: str) -> bool:
    return "Colab T4" in prompt and "{resource_profile}" not in prompt


# ------------------------------------------------------------------ gate


def test_gate_low_feasibility_recommends_kill(db_path):
    insert_eval(db_path, "feasibility", make_payload(2).model_dump())
    result = runner.invoke(cli.app, ["gate", "1"])
    assert result.exit_code == 0
    assert "권고: KILL" in result.output
    assert "Ideation-Execution Gap" in result.output


def test_gate_pending_when_axes_missing(db_path):
    insert_eval(db_path, "feasibility", make_payload(4).model_dump())
    result = runner.invoke(cli.app, ["gate", "1"])
    assert result.exit_code == 0
    assert "권고: PENDING" in result.output
    assert "GO" not in result.output.split("권고: PENDING")[0]  # PENDING 전에 GO 없음
    assert result.output.count("PENDING") >= 3  # novelty/contribution/soundness 축 표시


def test_gate_without_feasibility_holds(db_path):
    result = runner.invoke(cli.app, ["gate", "1"])
    assert result.exit_code == 1
    assert "권고 보류" in result.output


def test_gate_never_recommends_go_with_missing_axes(db_path):
    insert_eval(db_path, "feasibility", make_payload(5).model_dump())
    result = runner.invoke(cli.app, ["gate", "1"])
    assert "권고: GO" not in result.output


def contribution_payload(dims):
    """dims: [(name, n_strengths, n_weaknesses), ...]"""
    return {
        "dimensions": [
            {
                "name": name,
                "rationale": "r",
                "strengths": [{"claim": "s", "paper_ids": [1]}] * ns,
                "weaknesses": [{"claim": "w", "paper_ids": [1]}] * nw,
                "suggestions": [],
            }
            for name, ns, nw in dims
        ],
        "summary": "s",
        "papers": [],
    }


def novelty_payload(verdict):
    return {"verdict": verdict, "reasoning": "[1] 근거 (top-10 논문 기준 판정)",
            "closest_papers": [1]}


def full_axes(db_path, verdict, dims, feasibility=4):
    insert_eval(db_path, "feasibility", make_payload(feasibility).model_dump())
    insert_eval(db_path, "soundness", {"methods": [], "overall_soundness": 4,
                                       "summary": "s", "papers": []})
    insert_eval(db_path, "novelty", novelty_payload(verdict))
    insert_eval(db_path, "contribution", contribution_payload(dims))


def test_gate_kill_when_not_novel_and_all_weak(db_path):
    full_axes(db_path, "not_novel", [("d1", 0, 2), ("d2", 1, 3)])
    result = runner.invoke(cli.app, ["gate", "1"])
    assert "권고: KILL" in result.output and "weaknesses 우세" in result.output
    assert "PENDING" not in result.output


def test_gate_pivot_when_not_novel_but_strengths_exist(db_path):
    full_axes(db_path, "not_novel", [("경량화", 2, 1), ("조건화", 0, 3)])
    result = runner.invoke(cli.app, ["gate", "1"])
    assert "권고: PIVOT" in result.output
    assert "경량화" in result.output and "조건화" not in result.output.split("차원 존재:")[1].split(".")[0]


def test_gate_go_when_novel(db_path):
    full_axes(db_path, "novel", [("d1", 1, 2)])
    result = runner.invoke(cli.app, ["gate", "1"])
    assert "권고: GO" in result.output
    assert "PENDING" not in result.output


def test_gate_feasibility_kill_overrides_novel(db_path):
    full_axes(db_path, "novel", [("d1", 3, 0)], feasibility=1)
    result = runner.invoke(cli.app, ["gate", "1"])
    assert "권고: KILL" in result.output and "Ideation-Execution Gap" in result.output


def test_decide_go_unblocked_when_axes_complete(db_path):
    full_axes(db_path, "novel", [("d1", 1, 0)])
    result = runner.invoke(cli.app, ["decide", "1", "go", "--reason", "novel 확인"])
    assert result.exit_code == 0, result.output  # --force 불필요


# ------------------------------------------------------------------ decide


def test_decide_requires_reason(db_path):
    result = runner.invoke(cli.app, ["decide", "1", "kill"])
    assert result.exit_code != 0  # --reason 필수 (typer가 강제)


def test_decide_go_blocked_without_force(db_path):
    result = runner.invoke(cli.app, ["decide", "1", "go", "--reason", "좋아 보임"])
    assert result.exit_code == 1
    assert "--force" in result.output

    conn = db.connect(db_path)
    assert conn.execute("SELECT count(*) c FROM decisions").fetchone()["c"] == 0
    assert conn.execute("SELECT status FROM ideas WHERE id=1").fetchone()["status"] == "draft"
    conn.close()


def test_decide_go_with_force_records(db_path):
    result = runner.invoke(
        cli.app, ["decide", "1", "go", "--reason", "수동 검토 완료", "--force"]
    )
    assert result.exit_code == 0, result.output

    conn = db.connect(db_path)
    row = conn.execute("SELECT * FROM decisions WHERE idea_id=1").fetchone()
    assert row["verdict"] == "go" and row["reason"] == "수동 검토 완료"
    assert conn.execute("SELECT status FROM ideas WHERE id=1").fetchone()["status"] == "go"
    conn.close()


def test_decide_kill_preserves_all_data(db_path):
    insert_eval(db_path, "feasibility", make_payload(2).model_dump())
    result = runner.invoke(cli.app, ["decide", "1", "kill", "--reason", "실행 불가"])
    assert result.exit_code == 0, result.output
    assert "보존" in result.output

    conn = db.connect(db_path)
    assert conn.execute("SELECT status FROM ideas WHERE id=1").fetchone()["status"] == "killed"
    assert conn.execute("SELECT count(*) c FROM ideas").fetchone()["c"] == 1
    assert conn.execute("SELECT count(*) c FROM evaluations").fetchone()["c"] == 1
    conn.close()


def test_decide_invalid_verdict_rejected(db_path):
    result = runner.invoke(cli.app, ["decide", "1", "maybe", "--reason", "x"])
    assert result.exit_code == 1
