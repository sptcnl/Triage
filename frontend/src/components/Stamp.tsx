import styles from "./Stamp.module.css";
import type { Verdict } from "../api/client";

const LABEL: Record<Verdict, string> = { go: "승인", pivot: "보류", kill: "기각" };
// verdict별 고정 회전각 (-6 ~ +6deg)
const ROTATE: Record<Verdict, number> = { go: -6, pivot: 3, kill: 6 };

interface Props {
  verdict: Verdict;
  size?: "sm" | "lg";
  /** lg 전용 — 마운트 시 찍힘 애니메이션 1회 (가도장에는 적용 안 함) */
  animate?: boolean;
  /** 가도장 — 게이트 권고(미확정). 점선 테두리 + 저채도, lg는 "권고" 표기 */
  provisional?: boolean;
}

/** 이중 테두리 러버스탬프. 외곽 1.5px + 내곽 0.5px 같은 색. */
export function Stamp({ verdict, size = "sm", animate = false, provisional = false }: Props) {
  const cls = [
    styles.stamp,
    styles[verdict],
    styles[size],
    provisional ? styles.provisional : "",
    size === "lg" && animate && !provisional ? styles.slam : "",
  ].join(" ");
  const label = provisional ? `게이트 권고 ${LABEL[verdict]} — 미확정` : LABEL[verdict];
  return (
    <span
      className={cls}
      style={{ rotate: `${ROTATE[verdict]}deg` }}
      role="img"
      aria-label={label}
      title={provisional ? label : undefined}
    >
      <span className={styles.inner}>
        {provisional && size === "lg" && <span className={styles.tag}>권고</span>}
        {LABEL[verdict]}
      </span>
    </span>
  );
}
