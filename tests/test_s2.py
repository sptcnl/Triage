"""S2Client 테스트 — httpx.MockTransport로 네트워크 없이 검증."""

import json

import httpx
import pytest

from triage import db, s2

PAPER_A = {
    "paperId": "aaa",
    "title": "Paper A",
    "abstract": "SAR-optical cloud removal with diffusion.",
    "year": 2024,
    "url": "https://example.org/a",
}
PAPER_NO_ABSTRACT = {"paperId": "bbb", "title": "Paper B", "abstract": None, "year": 2023}


@pytest.fixture
def conn(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    yield conn
    conn.close()


def make_client(conn, handler, api_key="k"):
    client = s2.S2Client(conn, api_key=api_key, transport=httpx.MockTransport(handler))
    client._min_interval = 0  # 테스트에서는 스로틀 생략
    return client


@pytest.mark.anyio
async def test_paper_search_upserts_and_drops_null_abstract(conn):
    def handler(request):
        assert request.headers["x-api-key"] == "k"
        assert request.url.params["query"] == "sar cloud removal"
        return httpx.Response(200, json={"data": [PAPER_A, PAPER_NO_ABSTRACT]})

    async with make_client(conn, handler) as client:
        papers = await client.paper_search("sar cloud removal")

    assert [p.s2_id for p in papers] == ["aaa"]  # abstract 없는 bbb는 버림
    rows = conn.execute("SELECT s2_id FROM papers").fetchall()
    assert [r["s2_id"] for r in rows] == ["aaa"]


@pytest.mark.anyio
async def test_upsert_is_idempotent(conn):
    def handler(request):
        return httpx.Response(200, json={"data": [PAPER_A]})

    async with make_client(conn, handler) as client:
        first = await client.paper_search("q")
        second = await client.paper_search("q")

    assert first[0].id == second[0].id
    assert conn.execute("SELECT count(*) c FROM papers").fetchone()["c"] == 1


@pytest.mark.anyio
async def test_retry_on_429_then_success(conn, monkeypatch):
    monkeypatch.setattr(s2, "BACKOFF_BASE", 0.001)
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(429)
        return httpx.Response(200, json={"data": [PAPER_A]})

    async with make_client(conn, handler) as client:
        papers = await client.paper_search("q")

    assert calls["n"] == 3
    assert papers[0].s2_id == "aaa"


@pytest.mark.anyio
async def test_retry_on_transport_error_then_success(conn, monkeypatch):
    monkeypatch.setattr(s2, "BACKOFF_BASE", 0.001)
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadError("connection dropped")
        return httpx.Response(200, json={"data": [PAPER_A]})

    async with make_client(conn, handler) as client:
        papers = await client.paper_search("q")

    assert calls["n"] == 2
    assert papers[0].s2_id == "aaa"


@pytest.mark.anyio
async def test_snippet_search_batches_paper_details(conn):
    def handler(request):
        if request.url.path == "/graph/v1/snippet/search":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"snippet": {"text": "..."}, "paper": {"paperId": "aaa"}},
                        {"snippet": {"text": "..."}, "paper": {"corpusId": 123}},
                        {"snippet": {"text": "..."}, "paper": {"paperId": "aaa"}},  # 중복
                    ]
                },
            )
        assert request.url.path == "/graph/v1/paper/batch"
        ids = json.loads(request.content)["ids"]
        assert ids == ["aaa", "CorpusId:123"]
        return httpx.Response(200, json=[PAPER_A, None])  # 미확인 ID는 null

    async with make_client(conn, handler) as client:
        papers = await client.snippet_search("아이디어 전문 " * 100)

    assert [p.s2_id for p in papers] == ["aaa"]


@pytest.mark.anyio
async def test_references_extracts_cited_papers(conn):
    def handler(request):
        assert request.url.path == "/graph/v1/paper/xyz/references"
        return httpx.Response(
            200, json={"data": [{"citedPaper": PAPER_A}, {"citedPaper": None}]}
        )

    async with make_client(conn, handler) as client:
        papers = await client.references("xyz")

    assert [p.s2_id for p in papers] == ["aaa"]


@pytest.fixture
def anyio_backend():
    return "asyncio"
