"""Telegram 알림 — sendMessage 직접 호출 (Quorum 패턴 재사용).

봇 토큰/chat_id는 환경변수 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID (.env 지원).
미설정이면 조용히 스킵하고 로그만 남긴다. 풀 프레임워크(python-telegram-bot) 불필요.
"""

from __future__ import annotations

import logging

import httpx

from . import config

logger = logging.getLogger("triage.notify")


def send(text: str) -> bool:
    """1줄 알림 전송. 성공 시 True, 미설정/실패 시 False (예외 없음)."""
    token = config.get_secret("telegram_bot_token")
    chat_id = config.get_secret("telegram_chat_id")
    if not token or not chat_id:
        logger.info("Telegram 미설정 — 알림 스킵: %s", text)
        return False
    try:
        resp = httpx.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text},
            timeout=10,
        )
        resp.raise_for_status()
        logger.info("Telegram 알림 전송됨: %s", text)
        return True
    except Exception as e:
        logger.warning("Telegram 전송 실패(%s): %s", e, text)
        return False
