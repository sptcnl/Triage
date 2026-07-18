"""MCP 판단 위임 도구 테스트 — 컨텍스트 조립·검증·거부 루프·위임 로깅."""

import json

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from triage import db, mcp_server

STRUCTURED_OK = {
    "problem": "p", "methods": "m", "experiments": "e",
    "purpose": "pu", "mechanism": "me", "evaluation": "ev", "application": "ap",
    "resources_needed": "r", "suggested_seed_papers": [], "inferred": False,
    "english_abstract": "An English abstract of the idea.",
    "facets_en": {"purpose": "PU", "mechanism": "ME", "evaluation": "EV", "application": "AP"},
}


@pytest.fixture
def seeded(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    monkeypatch.setenv("TRIAGE_DB", str(path))
    conn = db.connect(path)
    with conn:
        conn.execute(
            "INSERT INTO ideas (raw_text, problem, methods, experiments, resources_needed, "
            "status, english_abstract, purpose_en, mechanism_en, evaluation_en, application_en) "
            "VALUES ('r', 'p', 'm', 'e', 'rn', 'surveyed', 'Abs.', 'PU', 'ME', 'EV', 'AP')"
        )
        for i in range(3):
            conn.execute("INSERT INTO papers (s2_id, title, abstract) VALUES (?, ?, ?)",
                         (f"s{i}", f"T{i}", f"A{i}"))
            conn.execute(
                "INSERT INTO idea_papers (idea_id, paper_id, source, facet_rank) "
                "VALUES (1, ?, 'keyword', ?)", (i + 1, i + 1),
            )
        conn.execute(
            "INSERT INTO novelty_examples (idea_text, papers_json, label, reasoning) "
            "VALUES ('예시', ?, 'novel', '근거')",
            (json.dumps([{"title": "T", "abstract": "A"}]),),
        )
        # 위임 미지원 축 확인용 아이디어 (survey 없음)
        conn.execute("INSERT INTO ideas (raw_text, status) VALUES ('no-survey', 'draft')")
    conn.close()
    return path


def delegated_calls(db_path, prompt_id):
    conn = db.connect(db_path)
    rows = conn.execute(
        "SELECT ok FROM llm_calls WHERE prompt_id = ? AND model = 'mcp-delegated'",
        (prompt_id,),
    ).fetchall()
    conn.close()
    return [r["ok"] for r in rows]


# ------------------------------------------------------------------ P1 위임


def test_intake_context_contains_prompt_and_schema(seeded):
    ctx = mcp_server.get_intake_context("새 아이디어")
    assert "새 아이디어" in ctx["instructions"]
    assert "영문 필드" in ctx["instructions"]  # prompts/p1이 단일 출처
    assert "english_abstract" in ctx["output_schema"]["required"]


def test_submit_intake_valid_and_invalid(seeded):
    result = mcp_server.submit_intake("원문", STRUCTURED_OK, target="테스트")
    idea_id = result["id"]

    conn = db.connect(seeded)
    row = conn.execute("SELECT * FROM ideas WHERE id = ?", (idea_id,)).fetchone()
    conn.close()
    assert row["english_abstract"].startswith("An English")
    assert row["purpose_en"] == "PU"
    assert delegated_calls(seeded, "P1") == [1]

    bad = {k: v for k, v in STRUCTURED_OK.items() if k != "facets_en"}
    with pytest.raises(ToolError, match="facets_en"):
        mcp_server.submit_intake("원문2", bad)
    assert delegated_calls(seeded, "P1") == [1, 0]  # 실패도 로깅, 저장은 없음
    conn = db.connect(seeded)
    assert conn.execute("SELECT count(*) FROM ideas WHERE raw_text='원문2'").fetchone()[0] == 0
    conn.close()


# ------------------------------------------------------------------ P7 위임


def test_novelty_context_assembly(seeded):
    ctx = mcp_server.get_novelty_context(1)
    assert "NOVEL" in ctx["instructions"]  # p7 정의문 그대로
    assert ctx["icl_examples"][0]["label"] == "novel"
    assert ctx["idea"]["purpose"] == "PU"  # 영문 facet
    assert [p["n"] for p in ctx["top10"]] == [1, 2, 3]
    with pytest.raises(ToolError, match="survey"):
        mcp_server.get_novelty_context(2)


def test_submit_novelty_citation_reject_then_fix(seeded):
    # 범위 밖 [15] 인용 → 거부 + 사유, 저장 없음
    with pytest.raises(ToolError, match="인용 검증 실패"):
        mcp_server.submit_novelty(1, "not_novel", "[15]와 겹침", [15])
    conn = db.connect(seeded)
    assert conn.execute("SELECT count(*) FROM evaluations").fetchone()[0] == 0
    conn.close()
    assert delegated_calls(seeded, "P7") == [0]

    # 수정 재제출 → 저장 + scope note + mcp-delegated
    result = mcp_server.submit_novelty(1, "not_novel", "[1]과 mechanism 동일", [1])
    assert result["stored"] and result["model"] == "mcp-delegated"
    conn = db.connect(seeded)
    ev = conn.execute("SELECT * FROM evaluations WHERE axis='novelty'").fetchone()
    conn.close()
    assert ev["model"] == "mcp-delegated"
    payload = json.loads(ev["payload_json"])
    assert payload["reasoning"].endswith("(top-10 논문 기준 판정)")
    assert delegated_calls(seeded, "P7") == [0, 1]


def test_submit_novelty_overwrite_guard(seeded):
    mcp_server.submit_novelty(1, "novel", "[2]와 purpose 다름", [2])
    with pytest.raises(ToolError, match="overwrite=True"):
        mcp_server.submit_novelty(1, "novel", "[2] 재판정", [2])
    result = mcp_server.submit_novelty(1, "novel", "[2] 재판정", [2], overwrite=True)
    assert result["stored"]


# ------------------------------------------------------------------ P8 위임


def feas_payload(overall, scores=(3, 3, 3, 3)):
    da, cf, tf, dr = scores
    return {
        "kill_questions": ["사인1", "사인2", "사인3"],
        "scores": {"data_access": da, "compute_fit": cf, "time_fit": tf,
                   "dependency_risk": dr},
        "feasibility": overall,
        "reasoning": "r",
    }


def test_feasibility_context(seeded):
    ctx = mcp_server.get_feasibility_context(1)
    assert "최솟값에 수렴" in ctx["instructions"]  # p8 전문
    assert "assets" in ctx["resource_profile"]
    assert ctx["idea"]["problem"] == "p"


def test_submit_feasibility_min_rule(seeded):
    # min(scores)=2, 종합 4 > 2+1 → 거부
    with pytest.raises(ToolError, match="최솟값 수렴"):
        mcp_server.submit_feasibility(1, feas_payload(4, scores=(2, 5, 5, 5)))
    assert delegated_calls(seeded, "P8") == [0]

    result = mcp_server.submit_feasibility(1, feas_payload(3, scores=(2, 5, 5, 5)))
    assert result["stored"] and result["feasibility"] == 3
    assert delegated_calls(seeded, "P8") == [0, 1]


def test_submit_feasibility_schema_reject(seeded):
    bad = feas_payload(3)
    bad["kill_questions"] = ["하나뿐"]
    with pytest.raises(ToolError, match="스키마 검증 실패"):
        mcp_server.submit_feasibility(1, bad)


# ------------------------------------------------------------------ 디스패처


def test_dispatcher_and_non_delegable(seeded):
    ctx = mcp_server.get_evaluation_context(1, "feasibility")
    assert "resource_profile" in ctx
    with pytest.raises(ToolError, match="위임 미지원"):
        mcp_server.get_evaluation_context(1, "soundness")
    with pytest.raises(ToolError, match="위임 미지원"):
        mcp_server.get_evaluation_context(1, "contribution")
    with pytest.raises(ToolError, match="알 수 없는 축"):
        mcp_server.get_evaluation_context(1, "vibes")
