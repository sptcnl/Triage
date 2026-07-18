import styles from "./AxisCard.module.css";

interface Props {
  axis: string;
  /** 점수형 (1~5) — 20px 수치 + 2px 헤어라인 게이지 */
  score?: number;
  /** 한 줄 디테일 (novelty·contribution형, 점수형의 부가 설명에도 사용) */
  detail?: string;
  /** novelty=novel일 때만 true — 수치·디테일을 --stamp-go 색으로 */
  highlight?: boolean;
}

/** 메트릭 카드 — 11px 레터스페이싱 라벨 / 20px 수치 / 헤어라인 게이지. */
export function AxisCard({ axis, score, detail, highlight = false }: Props) {
  return (
    <div className={styles.card}>
      <div className={styles.label}>{axis.toUpperCase()}</div>
      {score !== undefined ? (
        <>
          <div className={`${styles.value} ${highlight ? styles.good : ""}`}>
            {score}
            <span className={styles.outOf}>/5</span>
          </div>
          <div className={styles.gauge}>
            <div className={styles.gaugeFill} style={{ width: `${(score / 5) * 100}%` }} />
          </div>
          {detail && <div className={styles.detail}>{detail}</div>}
        </>
      ) : (
        <div className={`${styles.detailOnly} ${highlight ? styles.good : ""}`}>{detail ?? "—"}</div>
      )}
    </div>
  );
}
