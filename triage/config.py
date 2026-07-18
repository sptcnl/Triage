"""config.yaml 로딩 헬퍼.

API 키 값은 config.yaml에 직접 쓰지 않는다 — secrets 섹션에 환경변수 이름만 적고
여기서 os.environ으로 해석한다.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = _ROOT / "config.yaml"

# 프로젝트 루트 .env를 로드 (이미 설정된 환경변수가 우선)
load_dotenv(_ROOT / ".env")


@lru_cache(maxsize=1)
def load_config(path: str | Path = CONFIG_PATH) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def db_path() -> Path:
    """우선순위: TRIAGE_DB 환경변수 > config.yaml db_path > ./triage.db"""
    env = os.environ.get("TRIAGE_DB")
    if env:
        return Path(env)
    return Path(load_config().get("db_path", "triage.db"))


def get_secret(name: str) -> str | None:
    """config.yaml secrets 섹션의 '<name>_env'에 적힌 환경변수를 읽는다."""
    env_var = load_config().get("secrets", {}).get(f"{name}_env")
    return os.environ.get(env_var) if env_var else None


def model_for_prompt(prompt_id: str) -> str:
    """P1~P8 → 실제 모델 ID (config.yaml models.routing 기반)."""
    models = load_config()["models"]
    tier = models["routing"].get(prompt_id, "strong")
    return models[tier]
