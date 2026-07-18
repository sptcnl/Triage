import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type DecideIn } from "./client";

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

export function useJobs(limit = 20) {
  return useQuery({ queryKey: ["jobs", limit], queryFn: () => api.jobs(limit) });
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
