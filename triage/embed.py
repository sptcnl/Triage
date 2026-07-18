"""SPECTER-2 임베딩 필터 (DESIGN.md §2.2 STEP 2-1).

주의: sentence-transformers의 기본 자동 로드는 mean pooling을 붙이지만
SPECTER 계열은 CLS 토큰 임베딩 기반이다. 반드시 models.Transformer +
models.Pooling(pooling_mode="cls")로 명시 구성한다.
"""

from __future__ import annotations

import logging

import numpy as np

from . import config
from .models import Paper

logger = logging.getLogger("triage.embed")

_MODEL = None  # 전역 캐시 — 로드가 느리므로 프로세스당 1회


def _build_model(model_name: str, pooling_mode: str = "cls"):
    from sentence_transformers import SentenceTransformer

    try:  # sentence-transformers >= 5.6
        from sentence_transformers.sentence_transformer import modules as st_models
    except ImportError:
        from sentence_transformers import models as st_models

    transformer = st_models.Transformer(model_name, max_seq_length=512)
    get_dim = getattr(
        transformer, "get_embedding_dimension",
        getattr(transformer, "get_word_embedding_dimension", None),
    )
    pooling = st_models.Pooling(get_dim(), pooling_mode=pooling_mode)
    return SentenceTransformer(modules=[transformer, pooling])


def get_model():
    """CLS pooling SPECTER-2 (전역 캐시)."""
    global _MODEL
    if _MODEL is None:
        name = config.load_config()["params"].get("embedding_model", "allenai/specter2_base")
        logger.info("임베딩 모델 로드 중: %s (cls pooling)", name)
        _MODEL = _build_model(name, "cls")
    return _MODEL


def encode(texts: list[str], batch_size: int = 16) -> np.ndarray:
    """배치 인코딩, L2 정규화된 임베딩 반환 (코사인 = 내적)."""
    return get_model().encode(
        texts, batch_size=batch_size, normalize_embeddings=True, show_progress_bar=False
    )


def paper_text(paper: Paper) -> str:
    """SPECTER 입력 규약: title [SEP] abstract."""
    sep = get_model().tokenizer.sep_token or "[SEP]"
    return f"{paper.title}{sep}{paper.abstract or ''}"


def filter_top_n(
    idea_text: str, papers: list[Paper], n: int | None = None
) -> list[tuple[Paper, float]]:
    """아이디어 vs 논문 초록 코사인 유사도로 top-N 선별 (기본 N=40, config params.n_embed_filter)."""
    if n is None:
        n = config.load_config()["params"].get("n_embed_filter", 40)
    if not papers:
        return []
    embeddings = encode([idea_text] + [paper_text(p) for p in papers])
    sims = embeddings[1:] @ embeddings[0]
    ranked = sorted(zip(papers, sims.tolist()), key=lambda t: t[1], reverse=True)
    logger.info("임베딩 필터: %d편 -> top %d", len(papers), min(n, len(papers)))
    return ranked[:n]
