"""scaffold/log 테스트 — LLM 목킹, 파일 생성·TODO 삽입·상태 전이 검증."""

import json
import re

import pytest

from triage import db, scaffold
from triage.models import ScaffoldFileContent, ScaffoldFilePlan, ScaffoldPlan

PLAN = ScaffoldPlan(
    slug="Test Exp!",
    design_notes="공유 설계",
    files=[
        ScaffoldFilePlan(path=p, purpose=f"{p} 역할")
        for p in ("README.md", "data.py", "baseline.py", "eval.py")
    ],
)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    monkeypatch.setenv("TRIAGE_DB", str(path))
    monkeypatch.chdir(tmp_path)  # experiments/가 tmp에 생기도록
    conn = db.connect(path)
    with conn:
        conn.execute(
            "INSERT INTO ideas (raw_text, problem, methods, experiments, status, "
            "english_abstract) VALUES ('r', 'p', 'm', 'e', 'go', 'Abs.')"
        )
        conn.execute(
            "INSERT INTO evaluations (idea_id, axis, payload_json, model) VALUES (1, ?, ?, 'm')",
            ("feasibility", json.dumps({
                "kill_questions": ["일반 리스크", "어휘 OOV로 매칭 왜곡", "기타"],
                "scores": {}, "feasibility": 3, "reasoning": "r",
            })),
        )
        conn.execute(
            "INSERT INTO evaluations (idea_id, axis, payload_json, model) VALUES (1, ?, ?, 'm')",
            ("contribution", json.dumps({
                "dimensions": [{"name": "벤치마크", "rationale": "r", "strengths": [],
                                "weaknesses": [], "suggestions": ["매핑 가이드라인 초안 작성"]}],
                "summary": "s", "papers": [],
            })),
        )
        conn.execute(
            "INSERT INTO evaluations (idea_id, axis, payload_json, model) VALUES (1, ?, ?, 'm')",
            ("soundness", json.dumps({
                "methods": [{"name": "m1", "support": [], "contradictions": [],
                             "suggestions": ["일반 개선 제안"]}],
                "overall_soundness": 4, "summary": "s", "papers": [],
            })),
        )
    yield conn
    conn.close()


@pytest.fixture
def fake_llm(monkeypatch):
    calls = {"plan": 0, "files": [], "plan_result": PLAN}

    def fake_call(c, pid, prompt, model, **kw):
        if pid == "P9":
            calls["plan"] += 1
            return calls["plan_result"]
        assert pid == "P9b"
        path = re.search(r"## 지금 작성할 파일\n(\S+)", prompt).group(1)
        calls["files"].append(path)
        return ScaffoldFileContent(content=f"content of {path}")

    monkeypatch.setattr(scaffold.llm, "call_llm", fake_call)
    return calls


def test_scaffold_requires_go_status(conn, fake_llm):
    conn.execute("UPDATE ideas SET status='evaluated' WHERE id=1")
    conn.commit()
    with pytest.raises(scaffold.ScaffoldError, match="go 확정 후에만"):
        scaffold.run_scaffold(conn, 1)


def test_scaffold_writes_files_and_records(conn, fake_llm, tmp_path):
    exp_dir = scaffold.run_scaffold(conn, 1)
    assert exp_dir.name == "1_test-exp"  # slug 정규화
    assert {p.name for p in exp_dir.iterdir()} == {"README.md", "data.py", "baseline.py", "eval.py"}
    # 생성 순서: data -> baseline -> eval -> README (README가 실제 코드를 문서화)
    assert fake_llm["files"] == ["data.py", "baseline.py", "eval.py", "README.md"]

    row = conn.execute("SELECT * FROM experiments WHERE idea_id=1").fetchone()
    assert row["scaffold_path"] == str(exp_dir)


def test_scaffold_todo_block_priority_order(conn, fake_llm):
    exp_dir = scaffold.run_scaffold(conn, 1)
    lines = (exp_dir / "baseline.py").read_text(encoding="utf-8").splitlines()
    todos = [ln for ln in lines if ln.startswith("# TODO(triage):")]
    # OOV/매핑 가이드라인 관련이 최상단, 일반 제안은 뒤
    assert "OOV" in todos[0]
    assert "매핑 가이드라인" in todos[1]
    assert "일반 개선 제안" in todos[-1]
    assert lines[0].startswith("# TODO(triage):")  # 파일 최상단


def test_scaffold_unique_dir_on_rerun(conn, fake_llm):
    first = scaffold.run_scaffold(conn, 1)
    second = scaffold.run_scaffold(conn, 1)
    assert first != second and second.name == "1_test-exp-2"


def test_scaffold_generates_extra_planned_files_first(conn, fake_llm):
    fake_llm["plan_result"] = ScaffoldPlan(
        slug="x", design_notes="d",
        files=PLAN.files + [ScaffoldFilePlan(path="utils.py", purpose="공용 함수")],
    )
    exp_dir = scaffold.run_scaffold(conn, 1)
    assert fake_llm["files"][0] == "utils.py"  # 보조 모듈이 먼저 (다른 파일이 import)
    assert (exp_dir / "utils.py").exists()


def test_log_fills_scaffold_experiment_and_proceed_keeps_status(conn, fake_llm):
    scaffold.run_scaffold(conn, 1)
    status = scaffold.log_result(conn, 1, "MAE 12% — 기준 통과", "proceed")
    assert status == "go"
    row = conn.execute("SELECT * FROM experiments WHERE idea_id=1").fetchone()
    assert row["result_text"].startswith("MAE") and row["verdict"] == "proceed"
    assert conn.execute("SELECT count(*) c FROM experiments").fetchone()["c"] == 1  # 새 행 아님


def test_log_kill_changes_status_but_preserves_data(conn, fake_llm):
    scaffold.run_scaffold(conn, 1)
    status = scaffold.log_result(conn, 1, "IAA 붕괴", "kill")
    assert status == "killed"
    assert conn.execute("SELECT status FROM ideas WHERE id=1").fetchone()["status"] == "killed"
    assert conn.execute("SELECT count(*) c FROM experiments").fetchone()["c"] == 1


def test_log_without_scaffold_inserts_row(conn):
    status = scaffold.log_result(conn, 1, "수동 실험", "pivot")
    assert status == "pivot"
    assert conn.execute("SELECT count(*) c FROM experiments").fetchone()["c"] == 1


def test_log_rejects_bad_verdict(conn):
    with pytest.raises(ValueError):
        scaffold.log_result(conn, 1, "r", "maybe")
