import { useState } from "react";
import { useParams, Link } from "react-router-dom";
import { useDecide, useGate, useIdea } from "../api/hooks";
import { ApiError, type Verdict } from "../api/client";
import { AxisCard } from "../components/AxisCard";
import { CaseNumber } from "../components/CaseNumber";
import { Lineage } from "../components/Lineage";
import { RunPanel } from "../components/RunPanel";
import { Stamp } from "../components/Stamp";
import { StatusDot } from "../components/StatusDot";
import styles from "./CaseDetail.module.css";

const FACETS = [
  ["purpose", "무엇을 해결하는가"],
  ["mechanism", "어떤 접근인가"],
  ["evaluation", "어떻게 검증하는가"],
  ["application", "어디에 적용하는가"],
] as const;

export function CaseDetail() {
  const { id } = useParams();
  const ideaId = Number(id);
  const { data: idea, isLoading, error } = useIdea(ideaId);
  const { data: gate } = useGate(ideaId);

  if (isLoading) return <p className={styles.hint}>서류를 꺼내는 중…</p>;
  if (error || !idea) return <p className={styles.hint}>케이스를 찾을 수 없습니다. <Link to="/">서류철로</Link></p>;

  const feas = idea.evaluations["feasibility"]?.payload as { feasibility?: number } | undefined;
  const sound = idea.evaluations["soundness"]?.payload as { overall_soundness?: number } | undefined;
  const novelty = idea.evaluations["novelty"]?.payload as { verdict?: string } | undefined;
  const contrib = idea.evaluations["contribution"]?.payload as
    | { dimensions?: { strengths: unknown[]; weaknesses: unknown[] }[] }
    | undefined;
  const lastVerdict = idea.decisions.at(-1)?.verdict as Verdict | undefined;
  const lineage = [...new Set([...(gateLineage(idea.decisions.map((d) => d.reason)) ?? []), idea.id])].sort(
    (a, b) => a - b,
  );

  return (
    <div className={styles.page}>
      <div className={styles.head}>
        <div>
          <CaseNumber id={idea.id} date={idea.created_at} />
          <h2 className={styles.title}>{idea.problem ?? idea.raw_text}</h2>
          <div className={styles.metaRow}>
            <StatusDot status={idea.status} />
            <span>{idea.status}</span>
            {idea.target && <span className={styles.target}>{idea.target}</span>}
            <Lineage ids={lineage} current={idea.id} />
          </div>
        </div>
        {lastVerdict ? (
          <Stamp verdict={lastVerdict} size="lg" animate />
        ) : (
          gate && ["go", "pivot", "kill"].includes(gate.recommendation) && (
            <Stamp verdict={gate.recommendation as Verdict} size="lg" provisional />
          )
        )}
      </div>

      <section className={styles.section}>
        <h3 className={styles.sectionTitle}>4-FACET</h3>
        <dl className={styles.facets}>
          {FACETS.map(([key, hint]) => (
            <div key={key} className={styles.facet}>
              <dt>
                {key.toUpperCase()} <span className={styles.facetHint}>{hint}</span>
              </dt>
              <dd>{idea[key] ?? "—"}</dd>
            </div>
          ))}
        </dl>
      </section>

      <section className={styles.section}>
        <h3 className={styles.sectionTitle}>평가 4축</h3>
        <div className={styles.axes}>
          <AxisCard axis="feasibility" score={feas?.feasibility} detail={gate?.axes_summary["feasibility"] ?? undefined} />
          <AxisCard axis="soundness" score={sound?.overall_soundness} />
          <AxisCard axis="novelty" detail={novelty?.verdict ?? "미평가"} highlight={novelty?.verdict === "novel"} />
          <AxisCard
            axis="contribution"
            detail={
              contrib?.dimensions
                ? `S${contrib.dimensions.reduce((n, d) => n + d.strengths.length, 0)}/W${contrib.dimensions.reduce((n, d) => n + d.weaknesses.length, 0)}`
                : "미평가"
            }
          />
        </div>
        {gate && (
          <p className={styles.gateReason}>
            <b>게이트 권고 — {gate.recommendation.toUpperCase()}</b>: {gate.reason}
          </p>
        )}
      </section>

      {idea.top_papers.length > 0 && (
        <section className={styles.section}>
          <h3 className={styles.sectionTitle}>SURVEY TOP-{idea.top_papers.length}</h3>
          <ol className={styles.papers}>
            {idea.top_papers.map((p) => (
              <li key={p.facet_rank}>
                <span className={styles.paperRank}>#{p.facet_rank}</span>{" "}
                {p.url ? <a href={p.url} target="_blank" rel="noreferrer">{p.title}</a> : p.title}
                <span className={styles.paperMeta}> {p.year ?? "—"} · {p.source}</span>
              </li>
            ))}
          </ol>
        </section>
      )}

      {idea.decisions.length > 0 && (
        <section className={styles.section}>
          <h3 className={styles.sectionTitle}>결정 이력</h3>
          {idea.decisions.map((d, i) => (
            <div key={i} className={styles.decision}>
              <Stamp verdict={d.verdict as Verdict} size="sm" />
              <div>
                <div className={styles.decisionDate}>{d.decided_at}</div>
                <div>{d.reason}</div>
              </div>
            </div>
          ))}
        </section>
      )}

      {idea.scaffold_path && (
        <p className={styles.scaffold}>실험 골격: <code>{idea.scaffold_path}</code></p>
      )}

      <RunPanel idea={idea} />
      <DecidePanel ideaId={idea.id} />
    </div>
  );
}

function gateLineage(reasons: string[]): number[] {
  const ids = new Set<number>();
  for (const r of reasons) {
    for (const chain of r.match(/\d+(?:→\d+)+/g) ?? []) {
      chain.split("→").forEach((n) => ids.add(Number(n)));
    }
    for (const m of r.matchAll(/(\d+)\s*번/g)) ids.add(Number(m[1]));
  }
  return [...ids];
}

function DecidePanel({ ideaId }: { ideaId: number }) {
  const decide = useDecide(ideaId);
  const [verdict, setVerdict] = useState<Verdict>("kill");
  const [reason, setReason] = useState("");
  const [force, setForce] = useState(false);
  const blocked = decide.error instanceof ApiError && decide.error.status === 409;

  return (
    <section className={styles.decidePanel}>
      <h3 className={styles.sectionTitle}>확정 (사람의 판단)</h3>
      <div className={styles.decideRow}>
        {(["go", "pivot", "kill"] as const).map((v) => (
          <button
            key={v}
            className={`${styles.verdictBtn} ${verdict === v ? styles.verdictActive : ""}`}
            onClick={() => setVerdict(v)}
          >
            <Stamp verdict={v} size="sm" />
          </button>
        ))}
      </div>
      <textarea
        className={styles.reason}
        placeholder="판단 사유 (필수) — 근거 논문·kill question 반박 등"
        value={reason}
        onChange={(e) => setReason(e.target.value)}
        rows={3}
      />
      {blocked && (
        <label className={styles.forceRow}>
          <input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} />
          novelty/contribution 미평가 상태로 GO 강행 (force)
        </label>
      )}
      <div className={styles.decideActions}>
        <button
          className={styles.submit}
          disabled={!reason.trim() || decide.isPending}
          onClick={() => decide.mutate({ verdict, reason, force })}
        >
          확정 기록
        </button>
        {decide.isSuccess && <span className={styles.ok}>기록됨 — {decide.data.old_status} → {decide.data.new_status}</span>}
        {decide.error && !blocked && <span className={styles.err}>{String(decide.error.message)}</span>}
        {blocked && <span className={styles.err}>4축 미완 — force 체크 후 재시도 가능</span>}
      </div>
    </section>
  );
}
