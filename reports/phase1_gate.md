# Phase 1 게이트 검증 — retrieval 코어 (2026-07-17~18)

DESIGN.md §6 Phase 1 완료 기준: "실제 아이디어 3개로 top-10이 눈으로 봐도 관련 있게 나옴". 통과 과정에서 확인된 사항 3건을 기록한다.

## 1. facet 재순위 ablation의 재현 (오프라인 fixture)

실존 arXiv 논문 15편(관련 10 + 방해군 5: SAR 선박 탐지 3, 초해상도 2)으로 STEP 2만 분리 검증 (`scripts/dry_run_step2.py`, 아이디어 1 기준):

- **임베딩 필터(SPECTER-2)만으로는 분리 실패** — 코사인 유사도가 0.877~0.919로 압축되어 방해군이 2위(영상복원)·7위(선박탐지)까지 상승.
- **P3 facet 재순위 후 top-10 중 9편이 관련 논문**, 선박 탐지·초해상도 방해군 전부 강등. 임베딩 13위였던 관련 논문(SADER)이 #4로 상승 — 슬라이딩 윈도우 병합 작동 확인.
- INC ablation("facet 재순위 제거 시 accuracy 89.66%→13.79%")의 방향성이 개인용 축소 파라미터(N=40, w=10, s=5)에서도 재현됨.

## 2. 한국어 입력 → 검색·임베딩 오염 발견

실 API 첫 실행에서 top-10에 무관한 한국어 논문이 혼입되고 후보 풀이 오염됨. 원인: 한국어 아이디어 텍스트를 S2 스니펫 검색과 SPECTER-2(영어 과학 문헌 모델)에 그대로 입력. 조치:

- P2가 english_abstract(+영어 facet 4종)를 생성해 ideas에 저장·재사용, 검색·임베딩은 영어만 사용 (DESIGN §3 규칙 6으로 성문화).
- 수정 후 아이디어 1·2·3(구름 제거 / 영양 추정 / 멀티에이전트 트레이딩) 재검증 — 세 도메인 모두 top-10 전부 관련 논문. **Phase 1 게이트 통과.**

## 3. SPECTER-2 CLS pooling 명시 구성

sentence-transformers 기본 자동 로드는 mean pooling을 붙이지만 SPECTER 계열은 CLS 토큰 기반. `models.Transformer + Pooling(pooling_mode="cls")`로 명시 구성했고, 두 pooling의 유사도 순위가 실제로 달라짐을 회귀 테스트로 고정 (`tests/test_embed.py::test_cls_vs_mean_pooling_produces_different_ranking`) — 기본 로드를 썼다면 조용히 다른 순위가 나왔을 결함.
