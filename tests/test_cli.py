"""CLI 테스트 — LLM 호출은 목킹."""

import json

import pytest
from typer.testing import CliRunner

from triage import cli, db
from triage.models import IntakeResult

runner = CliRunner()

FAKE_P1 = IntakeResult(
    problem="p",
    methods="m",
    experiments="e",
    purpose="pu",
    mechanism="me",
    evaluation="ev",
    application="ap",
    resources_needed="T4 1장, 4주",
    suggested_seed_papers=["2510.16234"],
    inferred=True,
)


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "test.db"
    monkeypatch.setenv("TRIAGE_DB", str(path))
    return path


def test_add_inserts_structured_idea(db_path, monkeypatch):
    monkeypatch.setattr("triage.llm.call_llm", lambda conn, pid, prompt, model, **kw: FAKE_P1)
    result = runner.invoke(
        cli.app,
        ["add", "테스트 아이디어", "--seed-papers", "2506.22026", "--target", "재미"],
    )
    assert result.exit_code == 0, result.output

    conn = db.connect(db_path)
    row = conn.execute("SELECT * FROM ideas").fetchone()
    conn.close()
    assert row["status"] == "draft"
    assert row["problem"] == "p"
    assert row["purpose"] == "pu"
    assert row["experiments_inferred"] == 1
    # 사용자 seed 우선 + LLM 제안 병합
    assert json.loads(row["seed_papers"]) == ["2506.22026", "2510.16234"]
    assert row["target"] == "재미"


def test_add_passes_idea_text_into_prompt(db_path, monkeypatch):
    captured = {}

    def fake_call(conn, pid, prompt, model, **kw):
        captured["prompt_id"] = pid
        captured["prompt"] = prompt
        return FAKE_P1

    monkeypatch.setattr("triage.llm.call_llm", fake_call)
    result = runner.invoke(cli.app, ["add", "SAR 융합 구름 제거"])
    assert result.exit_code == 0, result.output
    assert captured["prompt_id"] == "P1"
    assert "SAR 융합 구름 제거" in captured["prompt"]
    assert "{idea_text}" not in captured["prompt"]


def test_add_requires_exactly_one_input(db_path):
    assert runner.invoke(cli.app, ["add"]).exit_code == 1


def test_add_from_file(db_path, tmp_path, monkeypatch):
    monkeypatch.setattr("triage.llm.call_llm", lambda conn, pid, prompt, model, **kw: FAKE_P1)
    idea_file = tmp_path / "idea.md"
    idea_file.write_text("파일 아이디어", encoding="utf-8")
    result = runner.invoke(cli.app, ["add", "--file", str(idea_file)])
    assert result.exit_code == 0, result.output

    conn = db.connect(db_path)
    row = conn.execute("SELECT raw_text FROM ideas").fetchone()
    conn.close()
    assert row["raw_text"] == "파일 아이디어"


def test_list_empty(db_path):
    result = runner.invoke(cli.app, ["list"])
    assert result.exit_code == 0
    assert "아이디어가 없습니다" in result.output
