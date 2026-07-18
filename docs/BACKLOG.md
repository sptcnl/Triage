# Triage 백로그

구현 과정에서 이월된 항목. 우선순위·착수 여부는 미정 (기록 목적).
정리 시점: 2026-07-18 (Phase 1~4 완료 직후).

## 파이프라인

- **`triage refine <id>`** — 아이디어 텍스트 보강 → P1 재분해 → 선택 축만 재평가하는 반복 루프의 공식화. 현재는 kill 후 신규 등록으로 우회 중(아이디어 2→6→7→8이 이 패턴 — 기록은 남지만 계보가 decisions reason 텍스트에만 존재). 재등록 간 parent_id 연결도 함께 검토.
- **제품 아이디어용 평가 프로파일** — novelty(학술 선행 대비)를 시장 차별성으로 치환한 별도 게이트. 2026-07-18 백테스트에서 연구용 게이트가 사이드프로젝트 도메인에 부적합함을 확인 (reports/backtest_20260718.md "해석 및 결정").
- **ICL 예시 전면 교체** — 현재 novelty_examples는 INC 공개 데이터 8건. `novelty-examples promote`로 내 판정 사례가 8건 이상 축적되면 교체 → 내 기준에 맞는 novelty 판정기로 개인화 (DESIGN §2.3.3). 15건 도달 시 config `icl_examples`도 8→15 상향.

## LLM 호출 계층

- **프롬프트별 thinking 정책 컬럼** — config.yaml routing에 모델뿐 아니라 thinking 정책 추가. claude-sonnet-5는 thinking 생략 시 adaptive가 기본으로 켜져 max_tokens를 잠식함(2026-07-18 P9 디버깅에서 확인). 단순 구조화 출력 콜(P2/P3/P4b/P6r 등)은 `{type: "disabled"}` 또는 저예산으로 비용·잘림 위험을 줄이고, 판정·생성 콜(P5/P6c/P7/P9)은 thinking 유지. 현재는 전 콜 adaptive + 잘림 시 예산 2배 재시도로 대응 중.
- **llm_calls에 토큰 사용량 기록** — 현재 (prompt_id, model, input_hash, output)만 로깅해 비용 집계가 부정확. response.usage의 input/output_tokens 컬럼 추가.

## Scaffold

- **산출 파이썬 파일의 `ast.parse` 완결성 체크** — P9b가 생성한 .py 파일을 저장 전 구문 검사, 실패 시 해당 파일만 재생성. (현재는 실행 시점에 발견.)
- **outputs 경로 고정** — 생성된 baseline.py가 상대 경로 `outputs/`를 사용해 실행 위치에 따라 산출물 위치가 달라짐. 스크립트 파일 기준 경로로 생성하도록 P9b 규칙 보강.

## Survey / 평가

- **GROBID 전문 파싱 (soundness v2)** — 현재 초록+스니펫 기반(DESIGN §2.3.1 경량화). open-access PDF에 한해 (abstract, methods, results) 트리플 구성.
- **웹 대시보드 (v2)** — 아이디어 20개+ 시점에 React로. facet 지도 시각화 (DESIGN §5).

## 운영

- **P8 time_fit 재캘리브레이션 재검토** — 연구 아이디어 실사용 사례가 축적된 뒤, 8주 예산 반영이 실제 행동 대비 엄격한지 도메인 미스매치와 분리해 재판단 (DESIGN §7).
- **Raspberry Pi 배포** — worker(`triage worker`) + API + Telegram 알림의 상시 가동 구성. 현재 로컬 검증까지 완료.
