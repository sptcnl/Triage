"""backtest 스크립트 단위 테스트 — 입력 검증과 리포트 생성 (LLM/네트워크 없음)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import backtest  # noqa: E402


def write_yaml(tmp_path, content: str) -> Path:
    p = tmp_path / "ideas.yaml"
    p.write_text(content, encoding="utf-8")
    return p


def test_load_ideas_ok(tmp_path):
    p = write_yaml(tmp_path, """
ideas:
  - label: A
    text: 실제 아이디어 서술
    actual: kill
  - text: 두 번째
    actual: go
""")
    ideas = backtest.load_ideas(p)
    assert len(ideas) == 2 and ideas[0]["actual"] == "kill"


def test_load_ideas_rejects_bad_actual(tmp_path):
    p = write_yaml(tmp_path, "ideas:\n  - text: x\n    actual: maybe\n")
    with pytest.raises(ValueError, match="actual"):
        backtest.load_ideas(p)


def test_load_ideas_rejects_template_placeholders(tmp_path):
    p = write_yaml(tmp_path, "ideas:\n  - label: 예시-1\n    text: 아무거나\n    actual: kill\n")
    with pytest.raises(ValueError, match="템플릿"):
        backtest.load_ideas(p)


def test_load_ideas_rejects_empty(tmp_path):
    p = write_yaml(tmp_path, "ideas: []\n")
    with pytest.raises(ValueError):
        backtest.load_ideas(p)


FAKE_ROWS = [
    {"label": "A", "actual": "kill", "predicted": "kill", "idea_id": 1,
     "scores": {"feasibility": 1, "soundness": 3, "novelty": "not_novel",
                "contribution_sw": "S2/W5"}, "reason": ""},
    {"label": "B", "actual": "go", "predicted": "pivot", "idea_id": 2,
     "scores": {"feasibility": 4, "soundness": 4, "novelty": "not_novel",
                "contribution_sw": "S5/W2"}, "reason": ""},
    {"label": "C", "actual": "go", "predicted": "error", "idea_id": None,
     "scores": {}, "reason": "RuntimeError: S2 429"},
]


def test_build_report_agreement_and_matrix():
    report = backtest.build_report(FAKE_ROWS, "2026-07-18 12:00")
    assert "일치율: 1/3 (33%)" in report
    assert "| **kill** | 0 | 0 | 1 | 0 | 0 |" in report  # kill->kill
    assert "| **go** | 0 | 1 | 0 | 0 | 1 |" in report    # go->pivot, go->error
    assert "RuntimeError: S2 429" in report               # 오류 사유 표기
    assert "kill ✅" in report and "pivot ❌" in report


def test_build_report_axis_distribution():
    report = backtest.build_report(FAKE_ROWS, "2026-07-18 12:00")
    assert "feasibility: [1, 4] (평균 2.5)" in report
    assert "not_novel 2" in report
