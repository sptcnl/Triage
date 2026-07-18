"""Pydantic 모델 전부 (Idea, Paper, Evaluation payload 스키마들).

LLM 출력은 전부 이 스키마들로 검증된다 (DESIGN.md §3 규칙 5).
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field

# ---------------------------------------------------------------- enums


class IdeaStatus(str, Enum):
    draft = "draft"
    surveyed = "surveyed"
    evaluated = "evaluated"
    go = "go"
    pivot = "pivot"
    killed = "killed"
    done = "done"


class PaperSource(str, Enum):
    keyword = "keyword"
    snippet = "snippet"
    seed = "seed"
    augment = "augment"


class EvalAxis(str, Enum):
    soundness = "soundness"
    contribution = "contribution"
    novelty = "novelty"
    feasibility = "feasibility"


class DecisionVerdict(str, Enum):
    go = "go"
    pivot = "pivot"
    kill = "kill"


class ExperimentVerdict(str, Enum):
    proceed = "proceed"
    pivot = "pivot"
    kill = "kill"


class NoveltyLabel(str, Enum):
    novel = "novel"
    not_novel = "not_novel"


# ---------------------------------------------------------------- intake (P1)


class StructuredIdea(BaseModel):
    """ScholarIdeas 3-요소 포맷 (ScholarEval §3.1)."""

    problem: str
    methods: str
    experiments: str


class Facets(BaseModel):
    """4-facet 분해 (Idea Novelty Checker §3) — novelty 판정 기준."""

    purpose: str = Field(description="무엇을 해결하려는가 (objective)")
    mechanism: str = Field(description="어떤 기술적 접근인가")
    evaluation: str = Field(description="어떻게 검증하는가")
    application: str = Field(description="어느 도메인에 적용하는가")


class IntakeResult(BaseModel):
    """P1 idea_structurer 출력 — 3요소 + 4-facet flat 스키마 (prompts/p1_idea_structurer.txt)."""

    problem: str
    methods: str
    experiments: str
    purpose: str
    mechanism: str
    evaluation: str
    application: str
    resources_needed: str
    suggested_seed_papers: list[str] = Field(
        default_factory=list, description="arXiv ID 추정, 없으면 []"
    )
    inferred: bool = Field(
        False, description="experiments가 원문에 없어 LLM이 최소 검증 실험을 제안했으면 true"
    )
    # 영문 필드 — S2 검색·SPECTER-2·P7 입력용 (DESIGN §3 규칙 6). 등록 시점에 확보.
    english_abstract: str | None = Field(
        None, description="영어 학술 초록 스타일 한 문단 (150~250단어)"
    )
    facets_en: "FacetsEn | None" = Field(
        None, description="4-facet의 충실한 영어 버전 (각 1~2문장)"
    )


class DelegatedIntake(IntakeResult):
    """MCP 판단 위임(submit_intake)용 — 영문 필드까지 필수.

    API 경로(P1 직접 호출)와 같은 스키마를 공유하되, 위임 제출에서는
    english_abstract·facets_en 누락을 검증 단계에서 거부한다.
    """

    english_abstract: str = Field(min_length=1)
    facets_en: "FacetsEn"


class Idea(BaseModel):
    id: int | None = None
    raw_text: str
    problem: str | None = None
    methods: str | None = None
    experiments: str | None = None
    purpose: str | None = None
    mechanism: str | None = None
    evaluation: str | None = None
    application: str | None = None
    resources_needed: str | None = None
    seed_papers: list[str] = Field(default_factory=list)
    target: str | None = None
    status: IdeaStatus = IdeaStatus.draft
    created_at: datetime | None = None


# ---------------------------------------------------------------- survey (P2, P3)


class Paper(BaseModel):
    id: int | None = None
    s2_id: str
    title: str
    abstract: str | None = None
    year: int | None = None
    url: str | None = None


class QueryKind(str, Enum):
    keyword = "keyword"
    title = "title"


class SearchQuery(BaseModel):
    query: str
    kind: QueryKind
    facets_covered: list[str] = Field(
        description="이 쿼리가 겨냥한 facet들 (purpose|mechanism|evaluation|application)"
    )


class QueryGenResult(BaseModel):
    """P2 query_generator 출력 — 키워드형 3 + 가상 제목형 2 + 영어 초록.

    english_abstract는 스니펫 검색·SPECTER-2 임베딩용 — 한국어 아이디어를 그대로 쓰면
    S2 스니펫 검색이 한국어 문서에 편향되고 SPECTER-2(영어 과학 문헌 모델)의
    유사도 분리가 무너진다 (2026-07-18 실검증에서 확인).
    """

    queries: list[SearchQuery] = Field(min_length=5, max_length=5)
    english_abstract: str = Field(
        description="아이디어를 영어 학술 초록 스타일 한 문단(150~250단어)으로 재서술"
    )
    facets_en: "FacetsEn" = Field(
        description="4-facet의 충실한 영어 버전 — P7 novelty 판정 입력용 (각 1~2문장)"
    )


class FacetsEn(BaseModel):
    """4-facet 영어 버전 (P7 입력은 ICL 예시와 형식을 맞춰 영어)."""

    purpose: str
    mechanism: str
    evaluation: str
    application: str


class WindowRanking(BaseModel):
    """P3 facet_reranker 출력 — 윈도우 내 논문 번호(1-based)를 관련성 내림차순으로."""

    ranking: list[int] = Field(description="윈도우 내 모든 논문 번호, 관련성 내림차순, 누락/중복 금지")
    reasoning: str = Field(description="상위 논문들이 왜 위인지 짧게")


# ---------------------------------------------------------------- evaluate (P4~P8)


class CitedStatement(BaseModel):
    """모든 판정 문장은 파이프라인이 수집한 논문 번호만 인용해야 한다 (DESIGN.md §3 규칙 4)."""

    claim: str
    paper_ids: list[int] = Field(description="제시된 논문 번호 (1-based), 목록 밖 인용 금지")


class MethodItem(BaseModel):
    """P4가 추출하는 방법 요소 m_i. S2로 나가는 필드는 영어 강제 (DESIGN §3 규칙 6)."""

    name: str = Field(description="방법 요소 이름 (한국어 가능)")
    description_en: str = Field(
        description="영어 2~4문장 서술 — snippet_search 입력용, 논문 방법 섹션 문체"
    )
    search_query: str = Field(description="영어 키워드 검색 쿼리 (2~6단어)")


class MethodExtraction(BaseModel):
    """P4 method_extractor 출력 — 알고리즘/실험 설계/평가 프로토콜 단위 2~5개."""

    methods: list[MethodItem] = Field(min_length=2, max_length=5)


class PaperRelevance(BaseModel):
    index: int = Field(description="제시된 논문 번호")
    relevant: bool = Field(description="이 방법 요소의 soundness 평가에 관련 있는가")
    summary: str = Field("", description="relevant일 때 methods/results 3문장 요약")


class RelevanceFilter(BaseModel):
    """P4b — 방법 요소별 논문 관련성 필터 + 요약."""

    papers: list[PaperRelevance]


class MethodSoundness(BaseModel):
    name: str
    support: list[CitedStatement] = Field(description="유사 방법이 성공한 근거 + 인용")
    contradictions: list[CitedStatement] = Field(description="유사 맥락 실패/한계 보고 + 인용")
    suggestions: list[str]


class SoundnessSynthesis(BaseModel):
    """P5 soundness_synth LLM 출력 (ScholarEval §2.1 포맷)."""

    methods: list[MethodSoundness]
    overall_soundness: int = Field(ge=1, le=5)
    summary: str


class SoundnessPaperRef(BaseModel):
    index: int
    s2_id: str
    title: str


class SoundnessPayload(SoundnessSynthesis):
    """저장용 = P5 출력 + 인용 번호 -> 논문 매핑 (코드가 채움, LLM 출력 아님)."""

    papers: list[SoundnessPaperRef] = Field(default_factory=list)


class DimensionItem(BaseModel):
    """P6a가 추출하는 기여 차원. 검색 쿼리는 영어 강제 (DESIGN §3 규칙 6)."""

    name: str = Field(description="기여 차원 이름 (한국어 가능, 고정 목록 없음)")
    rationale: str = Field(description="이 아이디어가 그 차원에서 기여한다고 볼 근거 1문장")
    search_query_en: str = Field(description="이 차원의 선행 연구 검색용 영어 쿼리 (2~6단어)")


class DimensionExtraction(BaseModel):
    """P6a dimension_extractor 출력."""

    dimensions: list[DimensionItem] = Field(min_length=2, max_length=4)


class PaperScore(BaseModel):
    index: int = Field(description="제시된 논문 번호")
    score: int = Field(ge=1, le=5, description="5=직접 경쟁/동일 차원 기여, 1=무관")


class RelevanceScores(BaseModel):
    """P6r — 차원별 논문 관련성 1~5 채점 (≥3만 채택)."""

    papers: list[PaperScore]


class DimComparisonNote(BaseModel):
    dimension: str
    note: str = Field(description="이 차원에서 논문이 아이디어와 어떻게 겹치고 다른지 2~3문장")


class PairwiseResult(BaseModel):
    """P6b — 논문 1편 × 해당 차원들 1:1 비교."""

    comparisons: list[DimComparisonNote]


class ContributionDimensionResult(BaseModel):
    name: str
    rationale: str
    strengths: list[CitedStatement] = Field(description="선행 대비 아이디어의 강점 + 인용")
    weaknesses: list[CitedStatement] = Field(description="선행이 이미 커버하는 지점 + 인용")
    suggestions: list[str]


class ContributionSynthesis(BaseModel):
    """P6c contribution_synth LLM 출력 (ScholarEval §2.2)."""

    dimensions: list[ContributionDimensionResult]
    summary: str


class ContributionPayload(ContributionSynthesis):
    """저장용 = P6c 출력 + 인용 번호 -> 논문 매핑 (코드가 채움)."""

    papers: list[SoundnessPaperRef] = Field(default_factory=list)


class NoveltyPayload(BaseModel):
    """P7 novelty_judge 출력 (INC §4.2). 판정은 top-k 논문 기준임을 명시 강제."""

    verdict: NoveltyLabel
    reasoning: str = Field(
        description="top-k 논문 인용([n])이 포함된 근거. 'top-10 기준' 판정임을 명시"
    )
    closest_papers: list[int] = Field(
        description="아이디어와 가장 가까운 top-k 논문 번호들 (1-based)"
    )


class ICLPaper(BaseModel):
    """novelty ICL 예시에 포함되는 논문 (title + abstract 필수)."""

    title: str = Field(min_length=1)
    abstract: str = Field(min_length=1)


class FeasibilityScores(BaseModel):
    """리소스 프로필(config.yaml) 대비 1~5 채점."""

    data_access: int = Field(ge=1, le=5)
    compute_fit: int = Field(ge=1, le=5)
    time_fit: int = Field(ge=1, le=5, description="기간 내 Phase 1 완료 가능성")
    dependency_risk: int = Field(ge=1, le=5, description="5가 리스크 낮음")


class FeasibilityPayload(BaseModel):
    """P8 feasibility_scorer 출력 (Ideation-Execution Gap 근거).

    필드 순서 고정: kill_questions가 scores보다 반드시 앞 — 채점 전에
    사인(死因)부터 생성하게 하는 확증편향 차단 장치 (스키마 순서가 곧 생성 순서).
    """

    kill_questions: list[str] = Field(
        min_length=3, max_length=3,
        description="이 아이디어가 실패한다면 가장 유력한 사인 3가지 — 채점보다 먼저",
    )
    scores: FeasibilityScores
    feasibility: int = Field(
        ge=1, le=5, description="종합 — 최솟값 수렴, 평균 금지 (한 항목 1이면 종합 1~2)"
    )
    reasoning: str


class Evaluation(BaseModel):
    id: int | None = None
    idea_id: int
    axis: EvalAxis
    payload: SoundnessPayload | ContributionPayload | NoveltyPayload | FeasibilityPayload
    model: str
    created_at: datetime | None = None


# ---------------------------------------------------------------- scaffold (P9)


class ScaffoldFile(BaseModel):
    path: str = Field(description="실험 디렉토리 기준 상대 경로 (예: baseline.py)")
    content: str


class ScaffoldFilePlan(BaseModel):
    path: str
    purpose: str = Field(description="이 실험에서 이 파일의 구체적 역할·내용 계획 (3~5문장)")


class ScaffoldPlan(BaseModel):
    """P9 scaffolder 계획 출력 — 파일 내용은 P9b가 하나씩 생성."""

    slug: str = Field(description="실험 디렉토리 슬러그 (영문 소문자-하이픈)")
    design_notes: str = Field(
        description="파일들이 공유할 설계 결정 — 데이터 포맷, 함수 인터페이스, 메트릭 정의"
    )
    files: list[ScaffoldFilePlan] = Field(min_length=4, max_length=6)


class ScaffoldFileContent(BaseModel):
    """P9b file_writer 출력 — 파일 하나의 전체 내용."""

    content: str


# ---------------------------------------------------------------- gate / log


class Decision(BaseModel):
    id: int | None = None
    idea_id: int
    verdict: DecisionVerdict
    reason: str
    decided_at: datetime | None = None


class Experiment(BaseModel):
    id: int | None = None
    idea_id: int
    scaffold_path: str | None = None
    result_text: str | None = None
    verdict: ExperimentVerdict | None = None
    created_at: datetime | None = None


class NoveltyExample(BaseModel):
    """ICL 예시 — (idea, papers, class, reasoning) 풀세트 필수 (INC Table 1)."""

    id: int | None = None
    idea_text: str
    papers_json: str
    label: NoveltyLabel
    reasoning: str
