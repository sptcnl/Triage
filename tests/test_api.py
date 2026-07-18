"""API 엔드포인트 테스트 — 임시 DB, LLM 없음."""

import json

import pytest
from fastapi.testclient import TestClient

from triage import db
from triage.api import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    monkeypatch.setenv("TRIAGE_DB", str(path))
    conn = db.connect(path)
    with conn:
        # 아이디어 1: 4축 완비 + novel + go 이력 + top-2 + scaffold
        conn.execute(
            "INSERT INTO ideas (raw_text, problem, status, target) "
            "VALUES ('원문1', '첫 문장이다. 둘째 문장.', 'go', '포트폴리오')"
        )
        # 아이디어 2: 평가 없음 (draft)
        conn.execute("INSERT INTO ideas (raw_text, status) VALUES ('원문2', 'draft')")
        # 아이디어 3: feasibility만 (낮음)
        conn.execute("INSERT INTO ideas (raw_text, status) VALUES ('원문3', 'surveyed')")

        payloads = {
            "feasibility": {"kill_questions": ["q"] * 3,
                            "scores": {"data_access": 3, "compute_fit": 3,
                                       "time_fit": 3, "dependency_risk": 3},
                            "feasibility": 3, "reasoning": "r"},
            "soundness": {"methods": [], "overall_soundness": 4, "summary": "s", "papers": []},
            "novelty": {"verdict": "novel", "reasoning": "[1] (top-10 논문 기준 판정)",
                        "closest_papers": [1]},
            "contribution": {"dimensions": [{"name": "d", "rationale": "r",
                                             "strengths": [{"claim": "s", "paper_ids": [1]}],
                                             "weaknesses": [], "suggestions": []}],
                             "summary": "s", "papers": []},
        }
        for axis, p in payloads.items():
            conn.execute(
                "INSERT INTO evaluations (idea_id, axis, payload_json, model) "
                "VALUES (1, ?, ?, 'm')", (axis, json.dumps(p)),
            )
        conn.execute(
            "INSERT INTO evaluations (idea_id, axis, payload_json, model) VALUES (3, ?, ?, 'm')",
            ("feasibility", json.dumps({**payloads["feasibility"], "feasibility": 1})),
        )
        conn.execute(
            "INSERT INTO decisions (idea_id, verdict, reason) "
            "VALUES (1, 'go', '2→6→7 반복 끝에 확정, 3번 참고')"
        )
        for i in range(2):
            conn.execute("INSERT INTO papers (s2_id, title, year, url, abstract) "
                         "VALUES (?, ?, 2025, 'http://x', 'a')", (f"s{i}", f"T{i}"))
            conn.execute(
                "INSERT INTO idea_papers (idea_id, paper_id, source, facet_rank) "
                "VALUES (1, ?, 'keyword', ?)", (i + 1, i + 1),
            )
        conn.execute(
            "INSERT INTO experiments (idea_id, scaffold_path) VALUES (1, 'experiments/1_x')"
        )
        conn.execute("INSERT INTO jobs (idea_id, kind, params, status) "
                     "VALUES (1, 'eval', '{\"axis\": \"feasibility\"}', 'done')")
        conn.execute("INSERT INTO llm_calls (prompt_id, model, input_hash, output, ok) "
                     "VALUES ('P1', 'm1', 'h', '응답', 1)")
        conn.execute("INSERT INTO llm_calls (prompt_id, model, input_hash, output, ok) "
                     "VALUES ('P5', 'm1', 'h', '', 0)")
    conn.close()
    with TestClient(app) as tc:
        yield tc


def test_list_ideas_summary_fields(client):
    ideas = client.get("/ideas").json()
    assert len(ideas) == 3
    idea1 = ideas[0]
    assert idea1["title"] == "첫 문장이다."
    assert idea1["verdict"] == "go"
    assert sorted(idea1["axes_done"]) == ["contribution", "feasibility", "novelty", "soundness"]
    assert idea1["lineage_hint"] == [2, 3]  # 2→6→7 체인 중 실존(2) + '3번' 참조, 6·7은 없어서 제외
    assert ideas[1]["verdict"] is None and ideas[1]["axes_done"] == []
    # 가도장: 확정 있으면 null, 확정 없으면 go/pivot/kill 권고만 (hold/pending은 null)
    assert idea1["gate_recommendation"] is None  # decision 존재
    assert ideas[1]["gate_recommendation"] is None  # feasibility 미평가 → hold
    assert ideas[2]["gate_recommendation"] == "kill"  # feasibility 1/5, 확정 없음


def test_list_ideas_status_filter(client):
    ideas = client.get("/ideas", params={"status": "draft"}).json()
    assert [i["id"] for i in ideas] == [2]


def test_idea_detail(client):
    detail = client.get("/ideas/1").json()
    assert detail["status"] == "go"
    assert set(detail["evaluations"]) == {"feasibility", "soundness", "novelty", "contribution"}
    assert detail["evaluations"]["novelty"]["payload"]["verdict"] == "novel"
    assert [p["facet_rank"] for p in detail["top_papers"]] == [1, 2]
    assert detail["top_papers"][0]["source"] == "keyword"
    assert detail["decisions"][0]["verdict"] == "go"
    assert detail["scaffold_path"] == "experiments/1_x"
    assert client.get("/ideas/999").status_code == 404


def test_gate_endpoint_matches_cli_rules(client):
    g1 = client.get("/ideas/1/gate").json()
    assert g1["recommendation"] == "go"  # 4축 완비 + novel
    assert g1["axes_summary"]["feasibility"].startswith("3/5")

    g3 = client.get("/ideas/3/gate").json()
    assert g3["recommendation"] == "kill"  # feasibility 1/5 < 3
    assert "Ideation-Execution Gap" in g3["reason"]
    assert g3["axes_summary"]["novelty"] is None

    g2 = client.get("/ideas/2/gate").json()
    assert g2["recommendation"] == "hold"  # feasibility 미평가
    assert client.get("/ideas/999/gate").status_code == 404


def test_decide_requires_reason_422(client):
    resp = client.post("/ideas/2/decide", json={"verdict": "kill"})
    assert resp.status_code == 422
    resp = client.post("/ideas/2/decide", json={"verdict": "kill", "reason": "   "})
    assert resp.status_code == 422


def test_decide_invalid_verdict_422(client):
    assert client.post(
        "/ideas/2/decide", json={"verdict": "maybe", "reason": "r"}
    ).status_code == 422


def test_decide_go_blocked_without_force_409(client):
    resp = client.post("/ideas/2/decide", json={"verdict": "go", "reason": "그냥"})
    assert resp.status_code == 409
    assert "novelty" in resp.json()["detail"]
    # 상태 불변 확인
    assert client.get("/ideas/2").json()["status"] == "draft"


def test_decide_go_with_force_and_kill(client):
    resp = client.post(
        "/ideas/2/decide", json={"verdict": "go", "reason": "수동 검토", "force": True}
    )
    assert resp.status_code == 200
    assert resp.json() == {"idea_id": 2, "verdict": "go",
                           "old_status": "draft", "new_status": "go"}

    resp = client.post("/ideas/3/decide", json={"verdict": "kill", "reason": "실행 불가"})
    assert resp.json()["new_status"] == "killed"
    assert client.get("/ideas/3").json()["status"] == "killed"
    assert client.post(
        "/ideas/999/decide", json={"verdict": "kill", "reason": "r"}
    ).status_code == 404


def test_jobs(client):
    jobs = client.get("/jobs").json()
    assert len(jobs) == 1
    assert jobs[0]["kind"] == "eval(feasibility)"
    assert jobs[0]["status"] == "done"


def test_jobs_filter_by_idea(client):
    assert client.get("/jobs", params={"idea_id": 1}).json()[0]["idea_id"] == 1
    assert client.get("/jobs", params={"idea_id": 999}).json() == []


def test_register_idea(client, monkeypatch):
    from triage.models import FacetsEn, IntakeResult

    fake = IntakeResult(
        problem="p", methods="m", experiments="e", purpose="pu", mechanism="me",
        evaluation="ev", application="ap", resources_needed="r",
        suggested_seed_papers=["2005.11401"], inferred=False,
        english_abstract="Abs.", facets_en=FacetsEn(purpose="P", mechanism="M",
                                                     evaluation="E", application="A"),
    )
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr("triage.llm.call_llm", lambda *a, **kw: fake)
    resp = client.post("/ideas", json={"raw_text": "새 아이디어", "target": "t",
                                        "seed_papers": ["2506.22026"]})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "draft"
    assert body["seed_papers"] == ["2506.22026", "2005.11401"]  # 사용자 우선 + 제안 병합
    assert client.get(f"/ideas/{body['id']}").json()["english_abstract"] == "Abs."


def test_register_blank_422(client):
    assert client.post("/ideas", json={"raw_text": "   "}).status_code == 422


def test_run_enqueues(client, monkeypatch):
    calls = {}

    def fake_enqueue(kind, iid, params=None, spawn=True):
        calls["c"] = (kind, iid, params)
        return 42

    monkeypatch.setattr("triage.jobs.enqueue", fake_enqueue)
    resp = client.post("/ideas/1/run", json={"kind": "eval", "axis": "novelty"})
    assert resp.status_code == 200
    assert resp.json() == {"job_id": 42, "idea_id": 1, "kind": "eval(novelty)",
                           "status": "queued"}
    assert calls["c"] == ("eval", 1, {"axis": "novelty"})

    monkeypatch.setattr("triage.jobs.enqueue", lambda *a, **kw: 43)
    assert client.post("/ideas/1/run", json={"kind": "survey"}).json()["kind"] == "survey"


def test_run_eval_requires_axis(client):
    assert client.post("/ideas/1/run", json={"kind": "eval"}).status_code == 422


def test_run_missing_idea_404(client):
    assert client.post("/ideas/999/run", json={"kind": "survey"}).status_code == 404


def test_stats(client):
    stats = client.get("/stats").json()
    assert stats["total_ideas"] == 3
    assert stats["status_counts"] == {"go": 1, "draft": 1, "surveyed": 1}
    llm = stats["llm_calls"]
    assert llm["total"] == 2 and llm["failed"] == 1
    assert llm["by_model"][0]["model"] == "m1"
