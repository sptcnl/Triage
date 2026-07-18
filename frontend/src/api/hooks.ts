import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type DecideIn, type RegisterIn, type RunIn } from "./client";

export function useIdeas(status?: string) {
  return useQuery({ queryKey: ["ideas", status ?? "all"], queryFn: () => api.ideas(status) });
}

export function useIdea(id: number) {
  return useQuery({ queryKey: ["idea", id], queryFn: () => api.idea(id), enabled: !isNaN(id) });
}

export function useGate(id: number) {
  return useQuery({ queryKey: ["gate", id], queryFn: () => api.gate(id), enabled: !isNaN(id) });
}

export function useStats() {
  return useQuery({ queryKey: ["stats"], queryFn: () => api.stats() });
}

/** idea별 job 폴링 — 진행 중(queued/running) job이 있으면 2초 간격 refetch. */
export function useJobs(ideaId?: number, poll = false) {
  return useQuery({
    queryKey: ["jobs", ideaId ?? "all"],
    queryFn: () => api.jobs(ideaId),
    refetchInterval: poll ? 2000 : false,
  });
}

export function useRegister() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: RegisterIn) => api.register(body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["ideas"] });
      qc.invalidateQueries({ queryKey: ["stats"] });
    },
  });
}

/** survey/eval 실행 트리거 — 성공 시 해당 idea의 job 목록 무효화. */
export function useRun(id: number) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: RunIn) => api.run(id, body),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["jobs", id] }),
  });
}

/** 상태를 바꾸는 유일한 훅 — 성공 시 관련 쿼리 무효화. */
export function useDecide(id: number) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: DecideIn) => api.decide(id, body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["idea", id] });
      qc.invalidateQueries({ queryKey: ["gate", id] });
      qc.invalidateQueries({ queryKey: ["ideas"] });
      qc.invalidateQueries({ queryKey: ["stats"] });
    },
  });
}
