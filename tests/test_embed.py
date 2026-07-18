"""SPECTER-2 임베딩 테스트 — CLS pooling 구성 검증.

첫 실행 시 모델(~0.4GB)을 다운로드하므로 느리다. 로드 불가 환경에서는 skip.
"""

import json
from pathlib import Path

import pytest

from triage import embed

FIXTURE = Path(__file__).parent / "fixtures" / "sar_papers.json"

IDEA = (
    "Cloud removal in Sentinel-2 optical imagery by fine-tuning a pretrained latent "
    "diffusion model with LoRA, conditioned on Sentinel-1 SAR, inpainting only "
    "cloud-masked regions. Trained on SEN12MS-CR, evaluated with PSNR/SSIM and "
    "downstream land cover classification."
)


@pytest.fixture(scope="module")
def cls_model():
    try:
        return embed.get_model()
    except Exception as e:  # 오프라인/디스크 부족 등
        pytest.skip(f"SPECTER-2 로드 불가: {e}")


@pytest.mark.slow
def test_model_uses_cls_pooling_not_mean(cls_model):
    assert cls_model[1].get_config_dict()["pooling_mode"] == "cls"


@pytest.mark.slow
def test_cls_vs_mean_pooling_produces_different_ranking(cls_model):
    """SPECTER는 CLS 기반 — mean pooling으로 잘못 로드하면 유사도 순위가 달라짐을 확인."""
    texts = [f"{p['title']} {p['abstract']}" for p in json.loads(FIXTURE.read_text("utf-8"))]

    name = embed.config.load_config()["params"]["embedding_model"]
    mean_model = embed._build_model(name, "mean")

    def ranking(model):
        emb = model.encode([IDEA] + texts, normalize_embeddings=True, show_progress_bar=False)
        sims = emb[1:] @ emb[0]
        return sorted(range(len(texts)), key=lambda i: -sims[i])

    rank_cls, rank_mean = ranking(cls_model), ranking(mean_model)
    assert rank_cls != rank_mean, "cls와 mean pooling 순위가 완전히 동일 — pooling 구성 확인 필요"


@pytest.mark.slow
def test_filter_top_n_returns_sorted_topn(cls_model, tmp_path):
    from triage.models import Paper

    papers = [
        Paper(id=i, s2_id=p["s2_id"], title=p["title"], abstract=p["abstract"])
        for i, p in enumerate(json.loads(FIXTURE.read_text("utf-8")))
    ]
    result = embed.filter_top_n(IDEA, papers, n=5)
    assert len(result) == 5
    sims = [s for _, s in result]
    assert sims == sorted(sims, reverse=True)
