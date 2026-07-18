# Triage 설계 문서

논문 기반 개인 연구 아이디어 평가·프로토타이핑 파이프라인.
버전 0.1 / 2026-07-17 / 작성: sptcnl + Claude

---

## 0. 목적과 범위

아이디어를 등록하면 문헌 서베이 → 문헌 근거 평가 → go/no-go 게이팅 → 실험 스캐폴딩까지 이어지는 개인용 파이프라인. 사용자 1명(본인), Raspberry Pi 셀프호스팅, CLI 우선.

핵심 설계 원칙 (근거 논문 명시):

1. **평가는 문헌에 근거한다.** LLM 파라메트릭 지식만으로 novelty를 판정하면 잘 알려진 개념도 novel로 오분류한다 (AI Scientist가 SGD micro-batching을 novel로 판정한 사례, Idea Novelty Checker §2에서 인용).
2. **novelty ≠ 실행 가능성.** LLM 아이디어는 novelty는 높지만 실행하면 격차가 드러난다 (Si et al., The Ideation-Execution Gap, ICLR 2026). 따라서 novelty와 별개로 feasibility 게이트를 둔다.
3. **점수만 내지 않는다.** 점수·이진 판정만 주는 시스템은 아이디어 개선에 못 쓴다 (ScholarEval §1). 모든 판정에 Suggestions 섹션을 강제한다.
4. **인용은 전부 실존해야 한다.** retrieval 파이프라인에서 가져온 논문만 인용하면 reference invalidity 0%가 구조적으로 보장된다 (ScholarEval Table 2). LLM이 기억으로 논문을 지어내는 걸 프롬프트+코드 양쪽에서 차단.

### 참고 논문

| 역할 | 논문 | 출처 |
|---|---|---|
| 평가 프레임워크 (soundness + contribution) | ScholarEval | arXiv:2510.16234 |
| retrieval + novelty 판정 | Idea Novelty Checker | arXiv:2506.22026 (SDP 2025) |
| feasibility 게이트 근거 | The Ideation-Execution Gap | arXiv:2506.20803 (ICLR 2026) |
| 선행: LLM vs 인간 아이디어 | Can LLMs Generate Novel Research Ideas? | arXiv:2409.04109 |
| 스캐폴딩 참고 | Agent Laboratory | arXiv:2501.04227 |

---

## 1. 전체 아키텍처

```
[1 Intake] ──> [2 Survey] ──> [3 Evaluate] ──> [4 Gate] ──> [5 Scaffold] ──> [6 Log]
   idea 구조화     retrieve         soundness       go /          실험 골격        결과 기록
   + facet 분해    -then-rerank     contribution    pivot /       생성             proceed/
                                    novelty         kill                           pivot/kill
                                    feasibility
```

- 1~3은 자동, 4는 시스템이 권고 + 최종 판단은 사람 (novelty 판정은 retrieval 커버리지에 의존하므로 시스템 판정을 절대시하지 않음 — ScholarEval Limitations에서 명시한 한계와 동일)
- 각 단계 결과는 SQLite에 저장, 아이디어는 죽어도 기록은 남긴다

---

## 2. 모듈 상세

### 2.1 Intake — 아이디어 구조화

입력: 자유 텍스트 한 덩어리 (`triage add "..."`).
LLM이 두 가지 표현으로 변환해 저장:

**(a) ScholarIdeas 3-요소 포맷** (ScholarEval §3.1 — 평가 입력용)
```json
{
  "problem": "...",
  "methods": "...",
  "experiments": "..."
}
```

**(b) 4-facet 분해** (Idea Novelty Checker §3 — novelty 판정 기준용)
```json
{
  "purpose":     "무엇을 해결하려는가 (objective)",
  "mechanism":   "어떤 기술적 접근인가",
  "evaluation":  "어떻게 검증하는가",
  "application": "어느 도메인에 적용하는가"
}
```

facet 분해가 중요한 이유: novelty 정의 자체가 facet 기반이다 (아래 2.3.3).

추가 필드: `resources_needed`(GPU/데이터셋/기간), `seed_papers`(있으면 arXiv ID 리스트), `target`(예: "SIA 포트폴리오", "총장배", "재미").

### 2.2 Survey — retrieve-then-rerank

Idea Novelty Checker의 파이프라인을 그대로 구현하되 개인용으로 파라미터를 줄인다.

**STEP 1: 후보 수집 (3소스 병렬)**
1. **키워드 검색**: LLM_query가 아이디어에서 검색 쿼리 생성 → Semantic Scholar Paper Search API
2. **스니펫 검색**: 아이디어 전문(구조화 텍스트)을 Semantic Scholar Snippet Search에 통째로 입력 — 키워드가 안 겹치는 관련 논문을 잡는 핵심 수단 (INC ablation에서 keyword-only accuracy 5.17% vs 전체 시스템 89.66%)
3. **seed 확장**: seed_papers가 있으면 Semantic Scholar Recommendations API + 인용 논문 추출

**STEP 2: 2단계 재순위**
1. **임베딩 필터**: SPECTER-2로 아이디어 vs 논문 초록 코사인 유사도, top **N=40** 선별
   (논문 기본값 N=100. 개인용은 뒤 단계 LLM 비용 절감을 위해 40으로 축소. Pi에서 SPECTER-2(≈110M)는 CPU 추론 가능하나 느리면 배치 큐로 처리)
2. **facet 기반 LLM 재순위 (RankGPT 방식)**: 우선순위 규칙을 프롬프트에 명시 —
   ① 4개 facet 전부 일치 > ② application+purpose 일치 > ③ purpose/mechanism/evaluation 중 하나 일치 > ④ 부분 일치
   → top **k=10** 확정 (논문 기본값 그대로. INC ablation: facet 재순위 제거 시 accuracy 89.66%→13.79%로 폭락하므로 이 단계는 생략 불가)

출력: `top_k_papers` (id, title, abstract, year, url) — 이후 모든 평가는 이 집합 안에서만 인용.

### 2.3 Evaluate — 4축 평가

#### 2.3.1 Soundness (ScholarEval §2.1)

방법론이 문헌상 실제로 작동해온 접근인지 검증.

파이프라인: **Method Extraction → 메서드별 스니펫 검색 → 관련성 필터 + 요약 → 종합**

1. LLM이 아이디어에서 방법 요소 M = {m1...mk} 추출 (알고리즘, 실험 설계, 평가 프로토콜 단위)
2. 각 m_i에 대해 스니펫 검색으로 유사 적용 사례 수집
3. 논문별로 "이 논문이 m_i 평가에 관련 있나" 필터 후 methods/results 압축 요약
   - **경량화 결정**: ScholarEval은 GROBID로 전문 파싱해 (abstract, methods, results) 트리플을 만들지만, 개인용에선 GROBID 서버 운영 부담이 커서 v1은 초록 + 스니펫 검색 결과 텍스트로 대체. 전문 파싱은 v2 옵션 (open-access PDF에 한해).
4. 출력 3섹션 (ScholarEval 포맷 그대로):
   - **Support**: 유사 방법이 성공한 근거 + 인용
   - **Contradictions**: 유사 맥락에서 실패/한계 보고 + 인용
   - **Suggestions**: 방법 개선 제안

#### 2.3.2 Contribution (ScholarEval §2.2)

기여가 어느 차원에서 새로운지 판별. 핵심 통찰: novelty는 범주적(novel/not)이 아니라 차원별로 다면적이다.

1. **Dimension Extraction**: 아이디어별로 기여 차원 D 추출 (고정 목록 아님 — 시스템 설계, 데이터, 평가 방법론, 개념 프레임 등 아이디어 성격에 맞게 LLM이 유연 추출)
2. **Paper Discovery**: 차원별 쿼리 생성 → 초록 검색 → LLM이 1~5점 관련성 채점, **≥3점만 seed 채택** → Recommendations API + 인용으로 증강 → 임베딩 필터 → 최종 비교 집합
3. **Pairwise Comparison**: 논문 초록 × 차원별로 아이디어와 1:1 비교
4. 출력: 차원별 **Strengths / Weaknesses / Suggestions**

ScholarEval ablation 근거: paper augmentation 제거 시 coverage 2.91→2.42, pairwise 비교 제거 시 →2.39. 두 단계 다 유지.

#### 2.3.3 Novelty 이진 판정 (Idea Novelty Checker §4.2)

Contribution이 서술형 리뷰라면, novelty는 게이팅용 이진 신호.

**novelty 정의 (프롬프트에 명시, INC 형식 그대로)**:
> 아이디어는 top-k 논문 전부와 비교해 (1) purpose, mechanism, evaluation 중 최소 한 facet이 다르거나, (2) facet들의 조합이 유일하거나, (3) 같은 facet을 새 application domain에 적용하면 novel이다.

- 입력: 아이디어 + top-10 논문 (title+abstract)
- in-context 예시: novel/not novel 판정 예시를 **직접 축적**해서 사용. 논문은 전문가 라벨 15개에서 최고 성능 (accuracy 0.81, F1 0.79 — 예시에 idea+papers+class+reasoning 전부 포함할 때). 시작은 INC 공개 저장소(github.com/simra-shahid/idea_novelty_checker)의 예시를 가져다 쓰고, 내 판정 이력이 쌓이면 교체 → 내 기준에 맞는 novelty 판정기가 됨
- 출력: `novel | not_novel` + top-k 논문 인용이 포함된 근거 (예시: "ARIES[1]와 purpose가 다르므로 novel")
- **주의 (INC 한계 그대로)**: retrieval이 놓친 논문이 있으면 오판. 판정문에 "top-10 기준" 명시를 강제하고, kill 결정은 사람이.

#### 2.3.4 Feasibility (자체 축 — Ideation-Execution Gap 근거)

두 논문 어디에도 없는 축이지만, Si et al.이 보여준 격차(novel해 보여도 실행하면 무너짐) 때문에 개인 파이프라인엔 필수. 내 리소스 프로필을 하드코딩한 체크리스트를 LLM이 채점:

```yaml
resource_profile:            # config.yaml
  compute: "Colab T4 / RTX 단일 GPU 수준"
  data: "공개 데이터셋만 (SEN12MS-CR 급 대용량은 스토리지 확인 필요)"
  time_budget_weeks: 8
  infra: "Raspberry Pi 배포 가능해야 함 (서빙 시)"
  assets:                    # 연구자 보유 자산 — 외부 의존으로 오인 감점 방지
    - "냠로그: 본인이 개발·운영하는 식단 기록 앱 (데이터 수집·동의 플로우 직접 구현 가능)"
    - "공동 주석자 1인 가용 (이중 주석의 두 번째 주석자)"
    - "Raspberry Pi 셀프호스팅 인프라 상시 가동"
```

assets는 P8 프롬프트에서 "외부 의존이 아닌 보유 리소스로 취급"이 강제된다 — 보유 자산을 외부 앱/제3자 협조로 오인해 data_access·dependency_risk를 깎는 오판을 막기 위함 (2026-07-18 idea 8 채점에서 실제 발생).

채점 항목: 데이터 접근성 / 컴퓨트 적합성 / 기간 내 Phase 1 완료 가능성 / 의존성 리스크.
추가로 **kill question**을 먼저 생성하게 함: "이 아이디어가 죽는다면 가장 유력한 사인(死因) 3가지" — 확증편향 방지용 선행 질문.

### 2.4 Gate — go/no-go

```
IF feasibility < 임계 → KILL 권고 (novelty가 아무리 높아도. Ideation-Execution Gap 원칙)
ELIF novel == false AND contribution 전 차원 Weaknesses 우세 → KILL 권고
ELIF novel == false BUT 특정 차원 Strengths 존재 → PIVOT 권고 (해당 차원 중심 재설계 제안)
ELSE → GO → Scaffold 단계 해제
```

권고일 뿐 자동 실행 아님. `triage decide <id> go|pivot|kill --reason "..."` 로 사람이 확정해야 다음 단계 열림 (Nadir의 Phase 1 → Phase 2 게이팅과 같은 구조).

### 2.5 Scaffold — 실험 골격 생성

GO 확정된 아이디어만. LLM이 생성:
- toy dataset 선정 (다운로드 스크립트 포함)
- 최소 메트릭 1~2개 + 성공 기준 수치
- 하루 안에 돌아가는 베이스라인 코드 골격 (`experiments/<idea_id>/` 에 생성)
- Suggestions(2.3.1, 2.3.2 출력)를 TODO 주석으로 코드에 삽입

Agent Laboratory처럼 전체 자동 실행까지는 안 감 — 준비까지만 하고 실행·해석은 사람.

### 2.6 Log — 실험 기록

`triage log <id> --result "..." --verdict proceed|pivot|kill`
kill된 아이디어도 사유·관련 논문·facet 분해와 함께 보존 → 나중에 facet 재조합으로 재활용 가능 (Scideator식 recombination 여지).

---

## 3. 프롬프트 설계 원칙

논문에서 검증된 사항을 규칙화:

1. **novelty 정의를 프롬프트에 박제.** INC의 TextGRAD 실험에서 유사한 지시문도 미묘한 워딩 차이로 성능이 크게 갈렸음 (validation acc 0~0.8까지 요동). 정의문은 한 번 확정하면 버전 관리하고 임의 수정 금지.
2. **in-context 예시는 (idea, papers, class, reasoning) 풀세트.** 부분 포함 시 성능 하락 (INC Table 1: 풀세트 0.81 > class만 0.78 > reasoning만 0.75).
3. **비교 대상 논문 수 상한.** 100편씩 넣으면 지시 무시 발생 (INC가 AI Scientist를 비판한 지점). top-10 고정.
4. **인용 강제**: 모든 판정 문장에 [논문번호] 인용 요구, 코드에서 인용 번호가 top-k 집합 밖이면 reject 후 재생성.
5. **출력은 전부 JSON 스키마 고정** (Pydantic 검증, 실패 시 1회 재시도).
6. **Semantic Scholar로 나가는 모든 텍스트(검색 쿼리, 스니펫 입력)와 SPECTER-2 임베딩 입력은 반드시 영어.** 한국어 텍스트를 그대로 쓰면 S2가 한국어 문서에 편향되고 SPECTER-2(영어 과학 문헌 모델)의 유사도 분리가 무너진다 (2026-07-18 survey 실검증에서 확인). 적용: P2 english_abstract(ideas에 저장·재사용), P4 description_en/search_query, P6 차원별 쿼리 전부 영어 생성 강제. s2.py는 비ASCII 비율 높은 입력에 경고 로그.
7. **판단 위임 모드에서도 프롬프트·검증의 소유권은 코드에 있다. MCP는 추론 실행 위치만 바꾼다.** get_*_context는 prompts/의 지시문·ICL·입력을 그대로 전달하고(MCP 레이어에 프롬프트 텍스트 하드코딩 금지), submit_*은 API 경로와 동일한 Pydantic 스키마 + 인용 가드 + 규칙 검증(예: feasibility 최솟값 수렴)을 통과해야만 저장한다. 위임 저장은 model="mcp-delegated"로 기록해 API 콜과 비용 집계에서 구분한다.

프롬프트 목록 (총 8개):
| ID | 이름 | 역할 | 근거 |
|---|---|---|---|
| P1 | idea_structurer | 자유 텍스트 → 3요소 + 4facet | ScholarIdeas / INC |
| P2 | query_generator | 검색 쿼리 생성 (키워드+제목 후보) | INC LLM_query |
| P3 | facet_reranker | RankGPT 스타일 facet 재순위 | INC LLM_rankgpt |
| P4 | method_extractor | soundness용 방법 추출 | ScholarEval §2.1 |
| P5 | soundness_synth | Support/Contradictions/Suggestions | ScholarEval §2.1 |
| P6 | contribution_synth | 차원 추출→비교→S/W/S | ScholarEval §2.2 |
| P7 | novelty_judge | 이진 판정 + ICL 예시 | INC §4.2 |
| P8 | feasibility_scorer | kill question + 리소스 채점 | Ideation-Execution Gap |

---

## 4. 파라미터 (논문값 vs 채택값)

| 파라미터 | 논문 | Triage 채택 | 비고 |
|---|---|---|---|
| 임베딩 모델 | SPECTER-2 | SPECTER-2 (로컬) | Pi CPU 추론, 느리면 큐 처리 |
| 임베딩 필터 N | 100 | **40** | LLM 재순위 비용 절감 |
| 최종 top-k | 10 | 10 | 유지 |
| contribution 관련성 임계 | ≥3/5 | ≥3/5 | 유지 |
| novelty ICL 예시 수 | 15 | 시작 8 → 축적 후 15 | 컨텍스트 비용 |
| 전문 파싱 | GROBID | v1 생략 (초록+스니펫) | v2 옵션 |
| 비용/시간 참고 | ScholarEval: 아이디어당 ~12분, 최대 $3 | 목표 <5분, <$0.5 | 축소 파라미터 + 경량 모델 믹스 |

모델 믹스 (비용 최적화): P2/P3 → 저가 모델(Haiku급), P5/P6/P7/P8 → 고성능 모델. INC도 재순위는 gpt-4o, 판정은 o3-mini로 분리 운용했음.
(P8은 원래 저가 배정이었으나 2026-07-18 비교 결과 저가 모델이 원문 리소스 명세를 오독해 kill question이 오염되고 임계 경계에서 권고가 뒤집혀 고성능으로 확정 — kill question은 게이트를 직접 좌우하므로 오독 비용이 모델 비용을 상회.)

---

## 5. 스택 & 인프라

- **백엔드**: FastAPI + SQLite, Raspberry Pi 포트 **8007** (8000~8006 사용 중 가정, 충돌 시 조정)
- **CLI**: typer — `triage add / survey / eval / gate / decide / scaffold / log / list`
- **외부 API**: Semantic Scholar (Paper Search, Snippet Search, Recommendations — 전부 무료, API 키 발급 시 rate limit 완화), Anthropic API
- **임베딩**: sentence-transformers로 SPECTER-2 로컬 로드
- **스케줄링**: survey/eval은 오래 걸리므로 APScheduler 작업 큐 → 완료 시 Telegram 알림 (Quorum 패턴 재사용)
- **대시보드**: v2. 아이디어 20개+ 쌓이면 React로 (facet 지도 시각화가 재밌을 듯)

### DB 스키마 (요약)

```sql
ideas(id, raw_text, problem, methods, experiments,
      purpose, mechanism, evaluation, application,
      resources_needed, seed_papers, target, status, created_at)
-- status: draft | surveyed | evaluated | go | pivot | killed | done

papers(id, s2_id, title, abstract, year, url)
idea_papers(idea_id, paper_id, source, embed_sim, facet_rank)  -- source: keyword|snippet|seed|augment

evaluations(id, idea_id, axis, payload_json, model, created_at)
-- axis: soundness | contribution | novelty | feasibility

decisions(id, idea_id, verdict, reason, decided_at)   -- 사람의 확정 기록
experiments(id, idea_id, scaffold_path, result_text, verdict, created_at)
novelty_examples(id, idea_text, papers_json, label, reasoning)  -- ICL 예시 축적
```

---

## 6. 구현 로드맵 (Phase 게이팅)

**Phase 1 — retrieval 코어 (1주)**
Intake(P1) + Survey 전체(P2, P3, 임베딩 필터). 완료 기준: 내 실제 아이디어 3개(Nadir 변형 등)로 top-10이 눈으로 봐도 관련 있게 나옴.
→ **여기 통과 못 하면 Phase 2 시작 금지.** INC ablation이 증명하듯 retrieval이 무너지면 뒤 전부 무의미 (keyword-only 5.17%).

**Phase 2 — 평가 4축 (1~2주)**
P4~P8 + Gate 로직 + ICL 예시 초기 8개 세팅.

**Phase 3 — 스캐폴딩 + 로그 + Telegram (1주)**

**Phase 4 (선택) — 자체 검증**
내가 이미 결론 아는 과거 아이디어 10개에 소급 적용 → 시스템 판정과 내 실제 결론의 일치율 측정. 이것 자체가 포트폴리오 README의 평가 섹션이 됨.

---

## 7. 알려진 한계 (README에 명시할 것)

- retrieval 커버리지 한계로 novelty 오판 가능 → 판정은 "top-10 기준" 명시, 최종 판단은 사람 (ScholarEval·INC 공통 한계)
- 초록 기반 soundness는 전문 기반보다 얕음 (v1 경량화의 대가)
- ICL 예시가 내 판정 이력에서 나오므로 내 편향을 학습함 — 의도된 개인화지만 범용 도구는 아님
- Semantic Scholar 색인 지연으로 최신 arXiv(수일 이내)는 누락 가능
- novelty 게이트는 연구 아이디어 전제 — 제품/사이드프로젝트 아이디어 평가는 novelty를 시장 차별성으로 치환한 별도 프로파일 필요 (v2 백로그; 2026-07-18 백테스트에서 도메인 미스매치로 확인, reports/backtest_20260718.md)
- P8 time_fit이 8주 예산을 실제 행동 기준보다 엄격하게 반영할 가능성 — 백테스트 feasibility=2 집중(6/10)에서 관찰되나 도메인 미스매치와 분리 불가, 연구 아이디어 실사용 사례 축적 후 재판단 (향후 과제)