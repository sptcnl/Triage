import { useState } from "react";
import { AxisCard } from "../components/AxisCard";
import { CaseNumber } from "../components/CaseNumber";
import { Lineage } from "../components/Lineage";
import { Stamp } from "../components/Stamp";
import { StatusDot } from "../components/StatusDot";
import styles from "./DevComponents.module.css";

const STATUSES = ["draft", "surveyed", "evaluated", "go", "pivot", "killed", "done"];

/** 컴포넌트 스토리 — 라이트/다크는 헤더의 테마 토글로 확인. */
export function DevComponents() {
  const [slamKey, setSlamKey] = useState(0);

  return (
    <div className={styles.page}>
      <Story title="Stamp" note="이중 테두리 러버스탬프 · verdict별 고정 회전각 · lg는 찍힘 애니메이션">
        <div className={styles.row}>
          <Stamp verdict="go" size="sm" />
          <Stamp verdict="pivot" size="sm" />
          <Stamp verdict="kill" size="sm" />
        </div>
        <div className={styles.row} key={slamKey}>
          <Stamp verdict="go" size="lg" animate />
          <Stamp verdict="pivot" size="lg" animate />
          <Stamp verdict="kill" size="lg" animate />
        </div>
        <button className={styles.replay} onClick={() => setSlamKey((k) => k + 1)}>
          찍힘 다시 보기
        </button>
        <div className={styles.row} style={{ marginTop: 14 }}>
          <Stamp verdict="go" size="sm" provisional />
          <Stamp verdict="pivot" size="sm" provisional />
          <Stamp verdict="kill" size="lg" provisional />
        </div>
      </Story>

      <Story title="CaseNumber" note="모노 · letter-spacing 1.5px · 날짜는 선택">
        <div className={styles.col}>
          <CaseNumber id={8} date="2026-07-17 17:20:14" />
          <CaseNumber id={131} />
        </div>
      </Story>

      <Story title="AxisCard" note="점수형(게이지) / 디테일형 · novelty=novel만 초록">
        <div className={styles.grid}>
          <AxisCard axis="feasibility" score={3} detail="임계 3" />
          <AxisCard axis="soundness" score={4} />
          <AxisCard axis="novelty" detail="novel" highlight />
          <AxisCard axis="novelty" detail="not_novel" />
          <AxisCard axis="contribution" detail="S13/W9" />
        </div>
      </Story>

      <Story title="Lineage" note="현재 케이스만 잉크색 · 번호 클릭 시 케이스로 이동">
        <Lineage ids={[2, 6, 7, 8]} current={8} />
      </Story>

      <Story title="StatusDot" note="7px 원형 · status → 색 매핑">
        <div className={styles.row}>
          {STATUSES.map((s) => (
            <span key={s} className={styles.dotItem}>
              <StatusDot status={s} /> {s}
            </span>
          ))}
        </div>
      </Story>
    </div>
  );
}

function Story({ title, note, children }: { title: string; note: string; children: React.ReactNode }) {
  return (
    <section className={styles.story}>
      <div className={styles.storyHead}>
        <span className={styles.storyTitle}>{title}</span>
        <span className={styles.storyNote}>{note}</span>
      </div>
      {children}
    </section>
  );
}
