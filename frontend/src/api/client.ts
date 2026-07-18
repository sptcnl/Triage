/** Triage API 클라이언트 — 스키마는 triage/api.py의 Pydantic 모델과 1:1. */

// localhost는 브라우저에서 IPv6(::1) 우선 해석될 수 있고 uvicorn 기본 바인딩은 127.0.0.1 —
// 명시적 IPv4로 연결 실패(CORS로 위장되는 net::ERR_FAILED)를 피한다.
const BASE = import.meta.env.VITE_API_BASE ?? "http://127.0.0.1:8007";

export interface IdeaSummary {
  id: number;
  title: string;
  status: string;
  target: string | null;
  created_at: string;
  verdict: string | null;
  gate_recommendation: string | null;
  axes_done: string[];
  lineage_hint: number[];
}

export interface EvaluationOut {
  axis: string;
  model: string;
  created_at: string;
  payload: Record<string, unknown>;
}

export interface DecisionOut {
  verdict: string;
  reason: string;
  decided_at: string;
}

export interface TopPaperOut {
  facet_rank: number;
  title: string;
  year: number | null;
  url: string | null;
  source: string;
}

export interface IdeaDetail {
  id: number;
  raw_text: string;
  problem: string | null;
  methods: string | null;
  experiments: string | null;
  purpose: string | null;
  mechanism: string | null;
  evaluation: string | null;
  application: string | null;
  resources_needed: string | null;
  seed_papers: string[];
  target: string | null;
  status: string;
  created_at: string;
  experiments_inferred: boolean;
  english_abstract: string | null;
  evaluations: Record<string, EvaluationOut>;
  decisions: DecisionOut[];
  top_papers: TopPaperOut[];
  scaffold_path: string | null;
}

export type Verdict = "go" | "pivot" | "kill";

export interface GateOut {
  recommendation: Verdict | "pending" | "hold";
  reason: string;
  axes_summary: Record<string, string | null>;
}

export interface DecideIn {
  verdict: Verdict;
  reason: string;
  force?: boolean;
}

export interface DecideOut {
  idea_id: number;
  verdict: string;
  old_status: string;
  new_status: string;
}

export interface JobOut {
  id: number;
  idea_id: number | null;
  kind: string;
  status: string;
  error: string | null;
  created_at: string;
  finished_at: string | null;
}

export interface RegisterIn {
  raw_text: string;
  target?: string;
  seed_papers?: string[];
}

export interface RegisterOut {
  id: number;
  status: string;
  seed_papers: string[];
}

export type Axis = "soundness" | "contribution" | "novelty" | "feasibility";

export interface RunIn {
  kind: "survey" | "eval";
  axis?: Axis;
}

export interface RunOut {
  job_id: number;
  idea_id: number;
  kind: string;
  status: string;
}

export interface StatsOut {
  total_ideas: number;
  status_counts: Record<string, number>;
  llm_calls: {
    total: number;
    failed: number;
    by_model: { model: string; calls: number; failed: number; output_chars: number }[];
    note: string;
  };
}

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: unknown,
  ) {
    super(typeof detail === "string" ? detail : `API ${status}`);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!resp.ok) {
    const body = await resp.json().catch(() => null);
    throw new ApiError(resp.status, body?.detail ?? resp.statusText);
  }
  return resp.json();
}

export const api = {
  ideas: (status?: string) =>
    request<IdeaSummary[]>(`/ideas${status ? `?status=${status}` : ""}`),
  idea: (id: number) => request<IdeaDetail>(`/ideas/${id}`),
  gate: (id: number) => request<GateOut>(`/ideas/${id}/gate`),
  decide: (id: number, body: DecideIn) =>
    request<DecideOut>(`/ideas/${id}/decide`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  jobs: (ideaId?: number, limit = 20) =>
    request<JobOut[]>(`/jobs?limit=${limit}${ideaId != null ? `&idea_id=${ideaId}` : ""}`),
  stats: () => request<StatsOut>(`/stats`),
  register: (body: RegisterIn) =>
    request<RegisterOut>(`/ideas`, { method: "POST", body: JSON.stringify(body) }),
  run: (id: number, body: RunIn) =>
    request<RunOut>(`/ideas/${id}/run`, { method: "POST", body: JSON.stringify(body) }),
};
