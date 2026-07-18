"""MCP 서버 도구 테스트 — FastMCP 데코레이터가 원함수를 반환하므로 직접 호출."""

import json

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from triage import db, mcp_server
from triage.models import IntakeResult


@pytest.fixture
def seeded_db(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    monkeypatch.setenv("TRIAGE_DB", str(path))
    conn = db.connect(path)
    with conn:
        conn.execute(
            "INSERT INTO ideas (raw_text, problem, status, target) "
            "VALUES ('원문', '문제다. 상세.', 'evaluated', '포트폴리오')"
        )
        conn.execute("INSERT INTO ideas (raw_text, status) VALUES ('빈 아이디어', 'draft')")
        for axis, payload in {
            "feasibility": {"kill_questions": ["q1", "q2", "q3"], "scores": {},
                            "feasibility": 4, "reasoning": "r"},
            "novelty": {"verdict": "novel", "reasoning": "[1]", "closest_papers": [1]},
            "contribution": {"dimensions": [{"name": "d", "rationale": "r",
                                             "strengths": [{"claim": "s", "paper_ids": [1]}],
                                             "weaknesses": [], "suggestions": []}],
                             "summary": "s", "papers": []},
            "soundness": {"methods": [], "overall_soundness": 4, "summary": "s", "papers": []},
        }.items():
            conn.execute(
                "INSERT INTO evaluations (idea_id, axis, payload_json, model) "
                "VALUES (1, ?, ?, 'm')", (axis, json.dumps(payload)),
            )
        conn.execute("INSERT INTO papers (s2_id, title, abstract, year, url) "
                     "VALUES ('sA', 'T', 'A', 2025, 'http://x')")
        conn.execute("INSERT INTO idea_papers (idea_id, paper_id, source, facet_rank) "
                     "VALUES (1, 1, 'keyword', 1)")
        conn.execute("INSERT INTO llm_calls (prompt_id, model, input_hash, output) "
                     "VALUES ('P1', 'm1', 'h', 'o')")
    conn.close()
    return path


def test_list_ideas(seeded_db):
    ideas = mcp_server.list_ideas()
    assert len(ideas) == 2
    assert ideas[0]["title"] == "문제다."
    assert ideas[0]["axes_done"] == ["contribution", "feasibility", "novelty", "soundness"]
    assert mcp_server.list_ideas(status="draft")[0]["id"] == 2


def test_get_idea_and_missing(seeded_db):
    d = mcp_server.get_idea(1)
    assert d["problem"] == "문제다. 상세." and d["seed_papers"] == []
    with pytest.raises(ToolError, match="list_ideas"):
        mcp_server.get_idea(99)


def test_get_evaluations_full_and_axis(seeded_db):
    evals = mcp_server.get_evaluations(1)
    assert set(evals) == {"feasibility", "novelty", "contribution", "soundness"}
    assert evals["feasibility"]["payload"]["kill_questions"] == ["q1", "q2", "q3"]
    only = mcp_server.get_evaluations(1, axis="novelty")
    assert list(only) == ["novelty"]
    with pytest.raises(ToolError, match="평가가 없습니다"):
        mcp_server.get_evaluations(2)
    with pytest.raises(ToolError, match="알 수 없는 축"):
        mcp_server.get_evaluations(1, axis="vibes")


def test_get_survey_and_hint(seeded_db):
    s = mcp_server.get_survey(1)
    assert s["top_papers"][0]["rank"] == 1 and s["source_stats"] == {"keyword": 1}
    with pytest.raises(ToolError, match="triage survey 2"):
        mcp_server.get_survey(2)


def test_get_gate_no_status_change(seeded_db):
    g = mcp_server.get_gate(1)
    assert g["recommendation"] == "go"
    assert mcp_server.get_idea(1)["status"] == "evaluated"  # 불변


def test_get_stats(seeded_db):
    s = mcp_server.get_stats()
    assert s["total_ideas"] == 2 and s["llm_calls"]["total"] == 1


def test_decide_validation_hints(seeded_db):
    with pytest.raises(ToolError, match="reason"):
        mcp_server.decide(1, "kill", "   ")
    with pytest.raises(ToolError, match="force=True"):
        mcp_server.decide(2, "go", "그냥")
    result = mcp_server.decide(1, "go", "novel 판정 + 사용자 확정")
    assert result["new_status"] == "go"


def test_register_idea(seeded_db, monkeypatch):
    fake = IntakeResult(
        problem="p", methods="m", experiments="e", purpose="pu", mechanism="me",
        evaluation="ev", application="ap", resources_needed="r",
        suggested_seed_papers=[], inferred=False,
    )
    monkeypatch.setattr("triage.llm.call_llm", lambda *a, **kw: fake)
    result = mcp_server.register_idea("새 아이디어 서술", target="테스트")
    assert result["status"] == "draft" and result["structured"]["problem"] == "p"
    with pytest.raises(ToolError, match="비어"):
        mcp_server.register_idea("   ")


def test_all_tools_registered():
    import asyncio

    tools = asyncio.run(mcp_server.mcp.list_tools())
    names = {t.name for t in tools}
    assert names == {
        # 읽기 + 쓰기 (M1)
        "list_ideas", "get_idea", "get_evaluations", "get_survey",
        "get_gate", "get_stats", "register_idea", "decide",
        # 판단 위임 (M2)
        "get_intake_context", "submit_intake",
        "get_novelty_context", "submit_novelty",
        "get_feasibility_context", "submit_feasibility",
        "get_evaluation_context",
    }
    # docstring이 description으로 노출되는지 (도구 선택 근거)
    decide_tool = next(t for t in tools if t.name == "decide")
    assert "명시적으로" in decide_tool.description
