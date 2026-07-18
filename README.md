# Triage

연구 아이디어를 등록하면 문헌 서베이 → 문헌 근거 4축 평가(soundness / contribution / novelty / feasibility) → go/pivot/kill 게이팅 → 실험 스캐폴딩까지 이어주는 개인용 CLI + API 파이프라인.

설계 문서: [docs/DESIGN.md](docs/DESIGN.md) · 이월 항목: [docs/BACKLOG.md](docs/BACKLOG.md)

## 상태 (2026-07-18 기준)

| 항목 | 현황 |
|---|---|
| 로드맵 | Phase 1 retrieval 코어 ✅ · Phase 2 평가 4축+게이트 ✅ · Phase 3 스캐폴딩/로그/알림 ✅ · Phase 4 백테스트 ✅ · 프론트엔드(열람·등록·실행·decide) ✅ · MCP(열람+판단 위임) ✅ |
| 테스트 | 134개 전체 통과 (LLM/S2 목킹 + SPECTER-2 실모델 회귀 포함) |
| DB | 아이디어 20개 (evaluated 12 · killed 4 · surveyed 2 · go 1 · pivot 1), 첫 GO 아이디어의 실험 골격 생성 완료 |
| LLM 사용량 | 총 1,306콜 (Haiku 1,170 / Sonnet 131 / mcp-delegated 5), 스키마·잘림 실패 21건은 자동 재시도로 처리. 입력 토큰 미기록이라 정확한 비용 집계는 불가 — 출력량 기준 수 달러 규모로 추정 |

## 적용 범위 (Scope)

본 시스템은 **학술 novelty가 게이트 축인 연구 아이디어 평가용**이다. novelty 판정(INC §4.2)과 게이트의 GO/PIVOT 분기는 "top-10 선행 문헌 대비 facet이 구별되는가"를 묻는다. 제품/사이드프로젝트 아이디어에는 이 분기가 부적합함을 백테스트로 확인했다 — 학술 선행이 존재해도 만들 가치가 있는 아이디어를 시스템은 PIVOT/KILL로 권고한다. 제품 아이디어용 프로파일(novelty → 시장 차별성 치환)은 v2 백로그.

## 설치

```bash
uv sync                    # 파이썬 의존성 (첫 실행 시 SPECTER-2 모델을 받아 다소 걸림)
cp .env.example .env       # 이후 ANTHROPIC_API_KEY 채우기
uv run pytest -m "not slow"  # 빠른 테스트로 설치 확인
```

`.env` 키: `ANTHROPIC_API_KEY`(필수), `SEMANTIC_SCHOLAR_API_KEY`(선택 — rate limit 완화, survey에 사실상 필요), `TELEGRAM_BOT_TOKEN`/`TELEGRAM_CHAT_ID`(선택 — 작업 완료 알림).

## 워크플로우

아이디어 하나를 처음부터 끝까지 심사하는 전체 흐름 (CLI 기준):

```bash
# 1. 등록 — 자유 텍스트를 P1이 3요소+4facet으로 구조화 (--file 로 md 입력도 가능)
uv run triage add "위성 광학 영상은 구름 때문에..." --target "포트폴리오" --seed-papers "2510.16234"

# 2. 서베이 — 3소스 수집 → SPECTER-2 필터(N=40) → facet 재순위(top-10)
uv run triage survey 1

# 3. 평가 4축 — 각 축은 독립 실행 (soundness/contribution/novelty는 서베이 선행 필요)
uv run triage eval 1 --axis feasibility
uv run triage eval 1 --axis soundness
uv run triage eval 1 --axis contribution
uv run triage eval 1 --axis novelty

# 4. 게이트 — go/pivot/kill 권고 (status 변경 없음, 권고만)
uv run triage gate 1

# 5. 확정 — 사람의 최종 판단을 기록하고 status 변경 (reason 필수)
uv run triage decide 1 go --reason "novel 판정 + feasibility 통과, 파일럿 진행"

# 6. 스캐폴드 — GO 확정 아이디어의 실험 골격 생성 (experiments/<id>_<slug>/)
uv run triage scaffold 1

# 7. 로그 — 실험 결과 기록 (kill이어도 데이터 보존)
uv run triage log 1 --result "MAE 12% 개선" --verdict proceed
```

오래 걸리는 survey/eval은 `--async`로 백그라운드 작업 큐에 넣을 수 있다 (`triage jobs`로 상태 조회, 완료 시 Telegram 알림). 장시간 셀프호스팅에는 `triage worker`(APScheduler 폴링 상주).

### CLI 명령 레퍼런스

| 명령 | 역할 |
|---|---|
| `add <text>` / `--file` | 아이디어 등록 (P1 구조화) |
| `list [--status]` / `show <id>` | 목록 / 상세 |
| `survey <id> [--async]` | 문헌 서베이 (retrieve-then-rerank) |
| `eval <id> --axis <축> [--async]` | 4축 평가 (feasibility/soundness/contribution/novelty) |
| `gate <id>` | go/pivot/kill 권고 (status 불변) |
| `decide <id> <verdict> --reason` | 사람의 확정 (`--force`로 미완 축 무시) |
| `scaffold <id>` | 실험 골격 생성 (GO 전제) |
| `log <id> --result --verdict` | 실험 결과 기록 |
| `jobs` / `worker` | 작업 큐 조회 / 상주 워커 |
| `novelty-examples list\|add\|remove\|promote` | novelty ICL 예시 관리 |

## 웹 UI (심사 서류철)

읽기 + 등록 + 파이프라인 실행 + 확정을 브라우저에서. 백엔드(8007)와 프론트(5173) 두 프로세스를 띄운다:

```bash
# 터미널 1 — API 서버
uv run uvicorn triage.api:app --port 8007

# 터미널 2 — 프론트 (최초 1회 npm install)
cd frontend && npm install && npm run dev   # http://localhost:5173
```

- **목록**: "+ 새 아이디어 접수"로 등록, 각 케이스에 상태·확정 도장(실선) 또는 게이트 권고 가도장(점선) 표시.
- **상세**: 4-facet·평가 4축·서베이 top-10·결정 이력 열람 + "파이프라인 실행" 패널(서베이/축별 평가 버튼, 백그라운드 job으로 실행되며 완료 시 자동 갱신) + 확정 패널.
- survey/eval은 웹에서 트리거해도 실제 실행은 CLI와 같은 작업 큐(분리 프로세스)를 탄다.

## MCP (Claude Code에서 대화로 심사)

```bash
claude mcp add triage -- uv run --project /path/to/Triage triage-mcp
```

또는 이 저장소 안에서 Claude Code를 열면 루트의 `.mcp.json`이 자동 인식된다. 두 계층의 도구:

**열람·확정 (M1)** — 읽기 6종(`list_ideas` `get_idea` `get_evaluations` `get_survey` `get_gate` `get_stats`) + 쓰기 2종(`register_idea`, `decide`). "8번 아이디어 심사 결과 요약해줘" 한 마디로 열람 도구가 연쇄 호출된다. `decide`는 사용자가 명시적으로 결정을 밝혔을 때만 호출되도록 설계.

**판단 위임 (M2)** — 코드가 프롬프트 재료(정의문·ICL·입력·스키마)를 조립해 주면 대화 모델이 직접 판정하고 제출한다. `get_intake_context`/`submit_intake`(P1), `get_novelty_context`/`submit_novelty`(P7), `get_feasibility_context`/`submit_feasibility`(P8). 검증(인용 가드, feasibility 최솟값 수렴 등)은 코드가 소유하므로, 규칙 위반 제출은 거부되고 사유를 반환한다(고쳐서 재제출). 위임 저장은 `model="mcp-delegated"`로 API 콜과 구분 기록. soundness/contribution은 S2 검색 결합 파이프라인이라 위임 미지원 — CLI로 실행한다.

survey/eval 같은 장기 실행 작업은 MCP로 노출하지 않는다.

## 참고 논문

1. **ScholarEval** — 평가 프레임워크 (soundness + contribution). [arXiv:2510.16234](https://arxiv.org/abs/2510.16234)
2. **Idea Novelty Checker** — retrieval-then-rerank + facet 기반 novelty 판정. [arXiv:2506.22026](https://arxiv.org/abs/2506.22026) (SDP 2025)
3. **The Ideation-Execution Gap** (Si et al., ICLR 2026) — feasibility 게이트의 근거. [arXiv:2506.20803](https://arxiv.org/abs/2506.20803)
4. **Can LLMs Generate Novel Research Ideas?** (Si et al.) — LLM vs 인간 아이디어 선행 연구. [arXiv:2409.04109](https://arxiv.org/abs/2409.04109)

## 평가

### Phase 1 게이트 — retrieval 코어 검증

전체 리포트: [reports/phase1_gate.md](reports/phase1_gate.md)

- **facet 재순위 ablation 재현**: 실존 arXiv 15편(관련 10 + 방해군 5) fixture에서 SPECTER-2 임베딩만으로는 방해군이 2위까지 올라왔으나(유사도 0.877~0.919로 압축), P3 facet 재순위 후 top-10 중 9편 관련·방해군 전부 강등 — INC ablation의 방향성이 축소 파라미터에서도 재현.
- **한국어 입력 오염 발견·수정**: 한국어 아이디어 텍스트를 스니펫 검색·SPECTER-2에 그대로 쓰면 검색이 한국어 문서에 편향되고 유사도 분리가 붕괴. P2가 영어 초록·facet을 생성해 저장·재사용하는 규칙으로 성문화(DESIGN §3 규칙 6) 후 실제 아이디어 3개(원격탐사/영양추정/트레이딩)에서 top-10 전부 관련 논문 확인.
- **SPECTER-2 CLS pooling**: sentence-transformers 기본 로드(mean pooling)와 명시 CLS 구성의 유사도 순위가 실제로 달라짐을 회귀 테스트로 고정.

### 실전 사례 — 4회 반복으로 첫 GO에 도달

같은 문제의식(한국 가정식 사진 기반 영양 추정)이 파이프라인을 4회 통과하며 다듬어졌다 (decisions 테이블 기록 기준):

아이디어 2(RAG 접지 파이프라인 제안)는 novelty 판정에서 DietAI24·Open-KNEAD·FoodAgent의 **선점이 확인**되어 PIVOT — 단 contribution이 "한국 가정식 영양 라벨 벤치마크 부재"를 문헌으로 확인해 재설계 방향을 제공했다. 재등록된 6(벤치마크 구축)은 novel 판정을 받았으나 feasibility가 **500장 계량 촬영의 8주 예산 초과**를 적발해 KILL 후 스코프 축소. 7은 P8의 kill question이 **구조적 모순**(공유접시·리필 축에서 개인 섭취 GT가 원리적으로 불가능 — novelty의 근거인 난이도 축이 측정 불가능)을 적발해 2-티어 GT 구조로 재설계. 8은 리소스 프로필에 보유 자산(자체 운영 식단 앱, 공동 주석자)이 없어 feasibility가 오판되던 **정보 격차**를 해소한 뒤 4축 통과 — 첫 GO 확정, 실험 골격 자동 생성(`experiments/8_kmeal-2tier-mini`, mock 모드 완주·성공 기준 자동 판정 PASS)까지 이어졌다. 각 반복에서 시스템이 제공한 것은 점수가 아니라 **다음 반복의 구체적 사유**였다.

### 백테스트 — 과거 아이디어 10건 소급 적용

결론을 이미 아는 과거 아이디어 10개(go 5 / pivot 3 / kill 2)에 파이프라인을 소급 적용해 시스템 권고와 실제 결론의 일치율을 측정했다 (`scripts/backtest.py`, 전체 리포트: [reports/backtest_20260718.md](reports/backtest_20260718.md)).

**정확 일치 2/10 (20%), 인접 일치(한 단계 차이) 포함 8/10.**

| 실제 \ 권고 | go | pivot | kill |
|---|---|---|---|
| **go** (5) | 0 | 3 | 2 |
| **pivot** (3) | 1 | 0 | 2 |
| **kill** (2) | 0 | 0 | **2** |

- 오판 8건 중 7건이 시스템이 사람보다 엄격한 방향(go→pivot, pivot→kill), 반대 방향은 1건. **kill 재현율 100% / 정밀도 33%** — "살릴 것을 놓치는" 필터가 아니라 "죽일 이유를 대는" 반증 도구로서의 오류 프로파일이다.
- 낮은 정확 일치율의 주원인은 측정 타당성이다: 백테스트의 go("만들어 배포까지 갔다")와 시스템의 GO("학술 문헌 대비 novel하고 연구로 실행 가능하다")는 **다른 질문**이고, 백테스트 셋은 대부분 사이드프로젝트다. not_novel→PIVOT 과잉 3건은 시스템이 자기 질문에는 옳게 답한 사례(해당 도메인 선행 연구가 실재하고 정확히 인용됨).
- 이 결과에 따른 임계값 완화·novelty 가중 축소·target별 임계 분리는 **적용하지 않기로 결정** — 보수 편향은 반증 도구로서 의도된 방향이고, 도메인 미스매치는 캘리브레이션이 아니라 적용 범위 문제이며, 10건에 게이트를 맞추는 것은 과적합이다. 상세 근거는 리포트의 "해석 및 결정" 절 참조.

## 한계

- **novelty 판정은 retrieval로 가져온 top-10 논문 기준이다.** retrieval이 놓친 논문이 있으면 오판할 수 있으므로, 시스템 출력은 권고일 뿐이며 **go/pivot/kill 최종 판단은 사람이 내린다** (ScholarEval·Idea Novelty Checker 공통 한계).
- 초록 기반 soundness 평가는 전문(full-text) 기반보다 얕다 (v1 경량화의 대가).
- novelty ICL 예시가 사용자 본인의 판정 이력에서 축적되므로 개인 편향을 학습한다 — 의도된 개인화이며 범용 도구가 아니다.
- Semantic Scholar 색인 지연으로 수일 이내 최신 arXiv 논문은 누락될 수 있다.
