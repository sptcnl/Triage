import { useNavigate } from "react-router-dom";
import { useIdeas, useStats } from "../api/hooks";
import { CaseNumber } from "../components/CaseNumber";
import { Lineage } from "../components/Lineage";
import { RegisterForm } from "../components/RegisterForm";
import { Stamp } from "../components/Stamp";
import { StatusDot } from "../components/StatusDot";
import type { Verdict } from "../api/client";
import styles from "./CaseList.module.css";

export function CaseList() {
  const { data: ideas, isLoading, error } = useIdeas();
  const { data: stats } = useStats();
  const navigate = useNavigate();

  if (isLoading) return <p className={styles.hint}>서류철을 여는 중…</p>;
  if (error) return <p className={styles.hint}>API 연결 실패 — 서버(8007)가 켜져 있는지 확인하세요.</p>;

  return (
    <div>
      <RegisterForm />
      {stats && (
        <div className={styles.tray}>
          <span className={styles.trayItem}>접수 {stats.total_ideas}건</span>
          {Object.entries(stats.status_counts).map(([s, n]) => (
            <span key={s} className={styles.trayItem}>
              <StatusDot status={s} /> {s} {n}
            </span>
          ))}
        </div>
      )}
      <ul className={styles.list}>
        {ideas?.map((idea) => (
          <li key={idea.id}>
            {/* Lineage가 내부에 <a>를 가지므로 카드 자체는 div + onClick (a 중첩 금지) */}
            <div
              role="link"
              tabIndex={0}
              className={styles.card}
              onClick={() => navigate(`/case/${idea.id}`)}
              onKeyDown={(e) => e.key === "Enter" && navigate(`/case/${idea.id}`)}
            >
              <div className={styles.cardHead}>
                <CaseNumber id={idea.id} date={idea.created_at} />
                <span className={styles.meta}>
                  <StatusDot status={idea.status} /> {idea.status}
                  {idea.target && <span className={styles.target}>{idea.target}</span>}
                </span>
              </div>
              <div className={styles.titleRow}>
                <h3 className={styles.title}>{idea.title}</h3>
                {idea.verdict ? (
                  <Stamp verdict={idea.verdict as Verdict} size="sm" />
                ) : (
                  idea.gate_recommendation && (
                    <Stamp verdict={idea.gate_recommendation as Verdict} size="sm" provisional />
                  )
                )}
              </div>
              <div className={styles.cardFoot}>
                <span className={styles.axes}>
                  {idea.axes_done.length > 0 ? `평가 ${idea.axes_done.length}/4축` : "미평가"}
                </span>
                <Lineage ids={idea.lineage_hint.concat(idea.id).sort((a, b) => a - b)} current={idea.id} />
              </div>
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}
