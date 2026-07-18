"""novelty-examples CLI 테스트 (list/add/remove/promote 풀세트 검증)."""

import json

import pytest
from typer.testing import CliRunner

from triage import cli, db

runner = CliRunner()

PAPERS = json.dumps(
    [{"title": "T1", "abstract": "A1"}, {"title": "T2", "abstract": "A2"}],
    ensure_ascii=False,
)


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    monkeypatch.setenv("TRIAGE_DB", str(path))
    db.init_db(path)
    return path


def add_example(extra=()):
    args = [
        "novelty-examples", "add",
        "--idea-text", "예시 아이디어",
        "--papers", PAPERS,
        "--label", "novel",
        "--reasoning", "purpose가 다름",
    ]
    return runner.invoke(cli.app, [*args, *extra])


def test_add_and_list(db_path):
    assert add_example().exit_code == 0
    result = runner.invoke(cli.app, ["novelty-examples", "list"])
    assert result.exit_code == 0
    assert "novel" in result.output and "예시 아이디어" in result.output
    assert "novel 1 / not_novel 0" in result.output


def test_add_rejects_bad_label(db_path):
    result = runner.invoke(
        cli.app,
        ["novelty-examples", "add", "--idea-text", "i", "--papers", PAPERS,
         "--label", "maybe", "--reasoning", "r"],
    )
    assert result.exit_code == 1


def test_add_rejects_bad_papers_schema(db_path):
    bad = json.dumps([{"title": "T만 있음"}])
    result = runner.invoke(
        cli.app,
        ["novelty-examples", "add", "--idea-text", "i", "--papers", bad,
         "--label", "novel", "--reasoning", "r"],
    )
    assert result.exit_code == 1
    assert "스키마" in result.output


def test_remove(db_path):
    add_example()
    assert runner.invoke(cli.app, ["novelty-examples", "remove", "1"]).exit_code == 0
    assert runner.invoke(cli.app, ["novelty-examples", "remove", "1"]).exit_code == 1


@pytest.fixture
def dummy_eval(db_path):
    """survey top-3 + novelty 평가가 있는 더미 상태."""
    conn = db.connect(db_path)
    with conn:
        conn.execute(
            "INSERT INTO ideas (raw_text, problem, methods, experiments) "
            "VALUES ('r', 'p', 'm', 'e')"
        )
        for i in range(3):
            conn.execute(
                "INSERT INTO papers (s2_id, title, abstract) VALUES (?, ?, ?)",
                (f"s{i}", f"T{i}", f"A{i}"),
            )
            conn.execute(
                "INSERT INTO idea_papers (idea_id, paper_id, source, facet_rank) "
                "VALUES (1, ?, 'fixture', ?)",
                (i + 1, i + 1),
            )
        conn.execute(
            "INSERT INTO evaluations (idea_id, axis, payload_json, model) "
            "VALUES (1, 'novelty', '{}', 'm')"
        )
        conn.execute(
            "INSERT INTO evaluations (idea_id, axis, payload_json, model) "
            "VALUES (1, 'feasibility', '{}', 'm')"
        )
    conn.close()
    return db_path


def test_promote_from_dummy_eval(dummy_eval):
    result = runner.invoke(
        cli.app,
        ["novelty-examples", "promote", "1", "--label", "not_novel",
         "--reasoning", "T0과 mechanism 동일"],
    )
    assert result.exit_code == 0, result.output

    conn = db.connect(dummy_eval)
    row = conn.execute("SELECT * FROM novelty_examples").fetchone()
    conn.close()
    assert row["label"] == "not_novel"
    assert row["idea_text"] == "p m e"  # 구조화 3요소
    papers = json.loads(row["papers_json"])
    assert [p["title"] for p in papers] == ["T0", "T1", "T2"]  # facet_rank 순
    assert all(set(p) == {"title", "abstract"} for p in papers)


def test_promote_rejects_non_novelty_eval(dummy_eval):
    result = runner.invoke(
        cli.app,
        ["novelty-examples", "promote", "2", "--label", "novel", "--reasoning", "r"],
    )
    assert result.exit_code == 1
    assert "novelty가 아닙니다" in result.output


def test_promote_missing_eval(db_path):
    result = runner.invoke(
        cli.app,
        ["novelty-examples", "promote", "99", "--label", "novel", "--reasoning", "r"],
    )
    assert result.exit_code == 1


def test_promote_requires_topk_papers(db_path):
    conn = db.connect(db_path)
    with conn:
        conn.execute("INSERT INTO ideas (raw_text) VALUES ('r')")
        conn.execute(
            "INSERT INTO evaluations (idea_id, axis, payload_json, model) "
            "VALUES (1, 'novelty', '{}', 'm')"
        )
    conn.close()
    result = runner.invoke(
        cli.app,
        ["novelty-examples", "promote", "1", "--label", "novel", "--reasoning", "r"],
    )
    assert result.exit_code == 1
    assert "top-k 논문이 없습니다" in result.output
