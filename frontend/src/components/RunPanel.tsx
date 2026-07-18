import { useEffect, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useJobs, useRun } from "../api/hooks";
import type { Axis, IdeaDetail } from "../api/client";
import styles from "./RunPanel.module.css";

const AXES: Axis[] = ["feasibility", "soundness", "contribution", "novelty"];
// feasibility만 survey 불필요; 나머지 3축은 top-10 선행 필요
const NEEDS_SURVEY: Record<Axis, boolean> = {
  feasibility: false,
  soundness: true,
  contribution: true,
  novelty: true,
};

/** 파이프라인 실행 패널 — survey/eval을 job으로 트리거하고 진행 상태를 폴링한다. */
export function RunPanel({ idea }: { idea: IdeaDetail }) {
  const run = useRun(idea.id);
  const hasSurvey = idea.top_papers.length > 0;
  const doneAxes = new Set(Object.keys(idea.evaluations));

  const { data: jobs } = useJobs(idea.id, true);
  const active = jobs?.filter((j) => j.status === "queued" || j.status === "running") ?? [];
  const recent = jobs?.slice(0, 4) ?? [];

  // 진행 중 job이 있다가 없어지면(=완료) 상세·게이트를 새로 읽어 도장/축을 갱신
  const qc = useQueryClient();
  const prevActive = useRef(0);
  useEffect(() => {
    if (prevActive.current > 0 && active.length === 0) {
      qc.invalidateQueries({ queryKey: ["idea", idea.id] });
      qc.invalidateQueries({ queryKey: ["gate", idea.id] });
      qc.invalidateQueries({ queryKey: ["ideas"] });
    }
    prevActive.current = active.length;
  }, [active.length, idea.id, qc]);

  return (
    <section className={styles.panel}>
      <h3 className={styles.title}>파이프라인 실행</h3>
      <p className={styles.hint}>
        장기 실행 작업은 백그라운드 job으로 처리됩니다 (완료 시 Telegram 알림).
        S2 검색 의존 축(soundness/contribution/novelty)은 서베이가 선행돼야 합니다.
      </p>

      <div className={styles.row}>
        <button
          className={styles.runBtn}
          disabled={run.isPending || active.some((j) => j.kind === "survey")}
          onClick={() => run.mutate({ kind: "survey" })}
        >
          {hasSurvey ? "서베이 재실행" : "서베이 실행"}
          {hasSurvey && <span className={styles.check}> ✓ {idea.top_papers.length}편</span>}
        </button>
      </div>

      <div className={styles.axes}>
        {AXES.map((axis) => {
          const blocked = NEEDS_SURVEY[axis] && !hasSurvey;
          const running = active.some((j) => j.kind === `eval(${axis})`);
          return (
            <button
              key={axis}
              className={styles.axisBtn}
              disabled={blocked || running || run.isPending}
              title={blocked ? "서베이를 먼저 실행하세요" : undefined}
              onClick={() => run.mutate({ kind: "eval", axis })}
            >
              {axis}
              {doneAxes.has(axis) && <span className={styles.check}> ✓</span>}
              {running && <span className={styles.spin}> …</span>}
            </button>
          );
        })}
      </div>

      {run.error && <p className={styles.err}>{String(run.error.message)}</p>}

      {recent.length > 0 && (
        <div className={styles.jobs}>
          {recent.map((j) => (
            <div key={j.id} className={styles.job}>
              <span className={`${styles.jobStatus} ${styles[j.status] ?? ""}`}>{j.status}</span>
              <span className={styles.jobKind}>{j.kind}</span>
              {j.error && <span className={styles.jobErr}>{j.error}</span>}
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
