"""Semantic Scholar API 클라이언트 (httpx 비동기).

- 재시도: 429/5xx에 지수 백오프 (Retry-After 헤더 존중)
- 스로틀: API 키 없으면 초당 1회, 있으면 완화 (환경변수 SEMANTIC_SCHOLAR_API_KEY → x-api-key 헤더)
- abstract가 없는 논문은 버림 (임베딩/비교 불가 — DESIGN.md §2.2)
- 모든 결과는 papers 테이블에 upsert(s2_id 유니크), Paper 모델 리스트로 반환
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time

import httpx

from . import config, db
from .models import Paper

logger = logging.getLogger("triage.s2")

BASE_URL = "https://api.semanticscholar.org"
FIELDS = "paperId,title,abstract,year,url,externalIds"
RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 5
BACKOFF_BASE = 1.0  # 초 — 1, 2, 4, 8...
MAX_BACKOFF = 30.0


def _warn_if_non_english(text: str, context: str) -> None:
    """S2 검색 입력은 영어여야 함 (DESIGN.md §3 규칙 6). 차단하진 않고 경고만."""
    if not text:
        return
    ratio = sum(1 for ch in text if ord(ch) > 127) / len(text)
    if ratio > 0.2:
        logger.warning(
            "%s 입력의 비ASCII 비율 %.0f%% — S2 검색/임베딩은 영어 입력이어야 한다 "
            "(한국어 입력 시 검색 편향 + SPECTER-2 유사도 붕괴, DESIGN §3 규칙 6)",
            context, ratio * 100,
        )


class S2Client:
    """papers 테이블 upsert까지 담당하는 Semantic Scholar 클라이언트.

    사용: async with S2Client(conn) as s2: await s2.paper_search("...")
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        api_key: str | None = None,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,  # 테스트 주입용
    ):
        self.conn = conn
        key = api_key if api_key is not None else config.get_secret("semantic_scholar_api_key")
        headers = {"x-api-key": key} if key else {}
        # 키 없으면 공식 공용 rate limit(1 RPS)에 맞춰 스로틀, 키 있으면 완화
        self._min_interval = 0.15 if key else 1.0
        self._last_request = 0.0
        self._throttle_lock = asyncio.Lock()
        self._http = httpx.AsyncClient(
            base_url=BASE_URL, headers=headers, timeout=timeout, transport=transport
        )

    async def __aenter__(self) -> "S2Client":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------- 공개 API

    async def paper_search(self, query: str, limit: int = 20) -> list[Paper]:
        """키워드 검색 (DESIGN.md §2.2 STEP 1-1)."""
        _warn_if_non_english(query, "paper_search")
        data = await self._request(
            "GET",
            "/graph/v1/paper/search",
            params={"query": query, "limit": limit, "fields": FIELDS},
        )
        return self._store(data.get("data") or [])

    async def snippet_search(self, text: str, limit: int = 20) -> list[Paper]:
        """아이디어 전문을 통째로 넣는 스니펫 검색 (DESIGN.md §2.2 STEP 1-2).

        스니펫이 속한 paperId를 뽑아 POST /graph/v1/paper/batch 로 상세를 배치 조회.
        """
        _warn_if_non_english(text, "snippet_search")
        data = await self._request(
            "GET", "/graph/v1/snippet/search", params={"query": text, "limit": limit}
        )
        ids: list[str] = []
        for item in data.get("data") or []:
            paper = item.get("paper") or {}
            pid = paper.get("paperId")
            if not pid and paper.get("corpusId"):
                pid = f"CorpusId:{paper['corpusId']}"
            if pid and pid not in ids:
                ids.append(pid)
        if not ids:
            return []
        batch = await self._request(
            "POST", "/graph/v1/paper/batch", params={"fields": FIELDS}, json={"ids": ids}
        )
        return self._store([p for p in batch if p])  # 미확인 ID는 null로 옴

    async def recommendations(self, paper_id: str, limit: int = 20) -> list[Paper]:
        """seed 확장용 추천 논문 (DESIGN.md §2.2 STEP 1-3)."""
        data = await self._request(
            "GET",
            f"/recommendations/v1/papers/forpaper/{paper_id}",
            params={"limit": limit, "fields": FIELDS},
        )
        return self._store(data.get("recommendedPapers") or [])

    async def references(self, paper_id: str, limit: int = 50) -> list[Paper]:
        """seed 논문의 인용 논문 추출 (DESIGN.md §2.2 STEP 1-3)."""
        data = await self._request(
            "GET",
            f"/graph/v1/paper/{paper_id}/references",
            params={"limit": limit, "fields": FIELDS},
        )
        cited = [r.get("citedPaper") for r in (data.get("data") or [])]
        return self._store([p for p in cited if p])

    # ------------------------------------------------------------- 내부

    async def _throttle(self) -> None:
        async with self._throttle_lock:
            wait = self._last_request + self._min_interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_request = time.monotonic()

    async def _request(self, method: str, path: str, **kwargs) -> dict | list:
        for attempt in range(MAX_ATTEMPTS):
            await self._throttle()
            try:
                resp = await self._http.request(method, path, **kwargs)
            except httpx.TransportError as e:  # ReadError, 타임아웃 등 — 재시도 대상
                if attempt >= MAX_ATTEMPTS - 1:
                    raise
                delay = min(BACKOFF_BASE * 2**attempt, MAX_BACKOFF)
                logger.warning(
                    "%s %s 전송 오류(%s), %.1fs 후 재시도 (%d/%d)",
                    method, path, type(e).__name__, delay, attempt + 1, MAX_ATTEMPTS,
                )
                await asyncio.sleep(delay)
                continue
            if resp.status_code in RETRY_STATUSES and attempt < MAX_ATTEMPTS - 1:
                retry_after = resp.headers.get("retry-after")
                delay = (
                    float(retry_after)
                    if retry_after
                    else min(BACKOFF_BASE * 2**attempt, MAX_BACKOFF)
                )
                logger.warning(
                    "%s %s -> %d, %.1fs 후 재시도 (%d/%d)",
                    method, path, resp.status_code, delay, attempt + 1, MAX_ATTEMPTS,
                )
                await asyncio.sleep(delay)
                continue
            resp.raise_for_status()
            logger.info("%s %s -> %d", method, path, resp.status_code)
            return resp.json()
        raise RuntimeError("unreachable")  # 마지막 시도는 raise_for_status에서 끝남

    def _store(self, raw: list[dict]) -> list[Paper]:
        """abstract 있는 논문만 papers에 upsert하고 Paper 리스트 반환."""
        papers: list[Paper] = []
        seen: set[str] = set()
        dropped = 0
        for p in raw:
            s2_id = p.get("paperId")
            if not s2_id or not p.get("title") or s2_id in seen:
                continue
            seen.add(s2_id)
            if not p.get("abstract"):
                dropped += 1
                continue
            row_id = db.upsert_paper(
                self.conn, s2_id, p["title"], p["abstract"], p.get("year"), p.get("url")
            )
            papers.append(
                Paper(
                    id=row_id, s2_id=s2_id, title=p["title"],
                    abstract=p["abstract"], year=p.get("year"), url=p.get("url"),
                )
            )
        logger.info("논문 %d편 저장, %d편 버림 (abstract 없음)", len(papers), dropped)
        return papers
