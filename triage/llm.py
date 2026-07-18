"""Anthropic 호출 래퍼.

규칙 (DESIGN.md §3):
- 출력은 전부 JSON 스키마 고정 — Pydantic 모델로 검증, 실패 시 1회 재시도.
- 모델 믹스 라우팅: prompt_id(P1~P8) → cheap/strong (config.yaml models.routing).
- 모든 호출(실패한 시도 포함)은 llm_calls 테이블에 (prompt_id, model, input_hash, output) 로깅.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from pathlib import Path
from typing import TypeVar

import anthropic
from pydantic import BaseModel, ValidationError

from . import config

logger = logging.getLogger("triage.llm")

T = TypeVar("T", bound=BaseModel)

MAX_ATTEMPTS = 2  # 스키마 검증 실패 재시도: 최초 1회 + 1회
MAX_BUDGET_RETRIES = 2  # 잘림/빈 응답 시 max_tokens 2배 재시도 횟수
MAX_TOKENS_CAP = 65536
# claude-sonnet-5는 thinking 생략 시 adaptive thinking이 기본으로 켜지고,
# thinking 토큰이 max_tokens(총 출력 한도)를 잠식한다 — 잘림/빈 응답의 주원인.
PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


def load_prompt(name: str) -> str:
    """prompts/<name>.txt 를 읽는다. 플레이스홀더 치환은 호출자가 .replace()로 한다
    (프롬프트에 JSON 예시 중괄호가 들어갈 수 있어 str.format은 쓰지 않는다)."""
    path = PROMPTS_DIR / f"{name}.txt"
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise RuntimeError(f"프롬프트 파일이 비어 있습니다: {path}")
    return text


class LLMOutputError(RuntimeError):
    """재시도 후에도 스키마에 맞는 JSON을 얻지 못함."""


def _client() -> anthropic.Anthropic:
    api_key = config.get_secret("anthropic_api_key")
    if not api_key:
        raise RuntimeError("환경변수 ANTHROPIC_API_KEY가 설정되지 않았습니다.")
    return anthropic.Anthropic(api_key=api_key)


def _input_hash(prompt: str, schema: dict) -> str:
    payload = prompt + json.dumps(schema, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _log_call(
    conn: sqlite3.Connection,
    prompt_id: str,
    model: str,
    input_hash: str,
    output: str | None,
    ok: bool,
) -> None:
    with conn:
        conn.execute(
            "INSERT INTO llm_calls (prompt_id, model, input_hash, output, ok) VALUES (?, ?, ?, ?, ?)",
            (prompt_id, model, input_hash, output, int(ok)),
        )


def _extract_json(text: str) -> str:
    """응답에서 첫 '{'부터 마지막 '}'까지를 JSON 후보로 자른다 (마크다운 펜스 등 제거)."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("응답에 JSON 객체가 없음")
    return text[start : end + 1]


def _build_system(schema: dict) -> str:
    return (
        "다음 JSON 스키마에 정확히 맞는 JSON 객체 하나만 출력하라. "
        "마크다운 펜스, 설명 문장 등 JSON 외 텍스트 금지.\n"
        f"{json.dumps(schema, ensure_ascii=False)}"
    )


_RETRY_MSG = "출력이 스키마 검증에 실패했다: {error}\n스키마에 맞는 JSON 객체 하나만 다시 출력하라."


def _request_sync(client, model: str, max_tokens: int, system: str, messages: list):
    if max_tokens > 8192:  # 큰 출력은 SDK가 비스트리밍을 거부 — 스트리밍 수신
        with client.messages.stream(
            model=model, max_tokens=max_tokens, system=system, messages=messages
        ) as stream:
            return stream.get_final_message()
    return client.messages.create(
        model=model, max_tokens=max_tokens, system=system, messages=messages
    )


async def _request_async(client, model: str, max_tokens: int, system: str, messages: list):
    if max_tokens > 8192:
        async with client.messages.stream(
            model=model, max_tokens=max_tokens, system=system, messages=messages
        ) as stream:
            return await stream.get_final_message()
    return await client.messages.create(
        model=model, max_tokens=max_tokens, system=system, messages=messages
    )


def _truncated(response, text: str) -> bool:
    """잘림 또는 빈 텍스트 — adaptive thinking이 max_tokens를 소진한 경우 포함."""
    return response.stop_reason == "max_tokens" or not text.strip()


async def acall_llm(
    conn: sqlite3.Connection,
    prompt_id: str,
    prompt: str,
    output_model: type[T],
    max_tokens: int = 4096,
    semaphore: "asyncio.Semaphore | None" = None,
) -> T:
    """call_llm의 비동기 버전 — asyncio.gather 병렬용. semaphore로 동시성 제한."""
    import asyncio  # noqa: F401 (타입 힌트용)

    api_key = config.get_secret("anthropic_api_key")
    if not api_key:
        raise RuntimeError("환경변수 ANTHROPIC_API_KEY가 설정되지 않았습니다.")
    client = anthropic.AsyncAnthropic(api_key=api_key)

    model = config.model_for_prompt(prompt_id)
    schema = output_model.model_json_schema()
    input_hash = _input_hash(prompt, schema)
    system = _build_system(schema)
    messages: list[dict] = [{"role": "user", "content": prompt}]

    budget = max_tokens
    budget_retries = 0
    schema_failures = 0
    last_error: Exception | None = None
    while True:
        if semaphore:
            async with semaphore:
                response = await _request_async(client, model, budget, system, messages)
        else:
            response = await _request_async(client, model, budget, system, messages)
        text = "".join(b.text for b in response.content if b.type == "text")

        if _truncated(response, text):
            _log_call(conn, prompt_id, model, input_hash, text, ok=False)
            if budget_retries >= MAX_BUDGET_RETRIES:
                raise LLMOutputError(
                    f"{prompt_id}({model}): 출력 잘림/빈 응답 지속 "
                    f"(stop_reason={response.stop_reason}, budget={budget})"
                )
            budget_retries += 1
            budget = min(budget * 2, MAX_TOKENS_CAP)
            logger.warning("%s(%s): 잘림/빈 응답 — max_tokens %d로 재시도", prompt_id, model, budget)
            continue

        try:
            result = output_model.model_validate_json(_extract_json(text))
            _log_call(conn, prompt_id, model, input_hash, text, ok=True)
            return result
        except (ValueError, ValidationError) as e:
            last_error = e
            _log_call(conn, prompt_id, model, input_hash, text, ok=False)
            schema_failures += 1
            if schema_failures >= MAX_ATTEMPTS:
                raise LLMOutputError(
                    f"{prompt_id}({model}): {MAX_ATTEMPTS}회 시도 후에도 스키마 검증 실패 — {last_error}"
                )
            messages += [
                {"role": "assistant", "content": text},
                {"role": "user", "content": _RETRY_MSG.format(error=e)},
            ]


def call_llm(
    conn: sqlite3.Connection,
    prompt_id: str,
    prompt: str,
    output_model: type[T],
    max_tokens: int = 4096,
) -> T:
    """프롬프트를 보내고 output_model 스키마로 검증된 결과를 반환한다.

    파싱/검증 실패 시 오류 내용을 붙여 1회 재시도. 모든 시도는 llm_calls에 로깅.
    """
    model = config.model_for_prompt(prompt_id)
    schema = output_model.model_json_schema()
    input_hash = _input_hash(prompt, schema)
    client = _client()

    system = _build_system(schema)
    messages: list[dict] = [{"role": "user", "content": prompt}]

    budget = max_tokens
    budget_retries = 0
    schema_failures = 0
    last_error: Exception | None = None
    while True:
        response = _request_sync(client, model, budget, system, messages)
        text = "".join(b.text for b in response.content if b.type == "text")

        if _truncated(response, text):
            _log_call(conn, prompt_id, model, input_hash, text, ok=False)
            if budget_retries >= MAX_BUDGET_RETRIES:
                raise LLMOutputError(
                    f"{prompt_id}({model}): 출력 잘림/빈 응답 지속 "
                    f"(stop_reason={response.stop_reason}, budget={budget})"
                )
            budget_retries += 1
            budget = min(budget * 2, MAX_TOKENS_CAP)
            logger.warning("%s(%s): 잘림/빈 응답 — max_tokens %d로 재시도", prompt_id, model, budget)
            continue

        try:
            result = output_model.model_validate_json(_extract_json(text))
            _log_call(conn, prompt_id, model, input_hash, text, ok=True)
            return result
        except (ValueError, ValidationError) as e:
            last_error = e
            _log_call(conn, prompt_id, model, input_hash, text, ok=False)
            schema_failures += 1
            if schema_failures >= MAX_ATTEMPTS:
                raise LLMOutputError(
                    f"{prompt_id}({model}): {MAX_ATTEMPTS}회 시도 후에도 스키마 검증 실패 — {last_error}"
                )
            messages += [
                {"role": "assistant", "content": text},
                {"role": "user", "content": _RETRY_MSG.format(error=e)},
            ]
