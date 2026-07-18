import styles from "./Stamp.module.css";
import type { Verdict } from "../api/client";

const LABEL: Record<Verdict, string> = { go: "승인", pivot: "보류", kill: "기각" };
// verdict별 고정 회전각 (-6 ~ +6deg)
const ROTATE: Record<Verdict, number> = { go: -6, pivot: 3, kill: 6 };

interface Props {
  verdict: Verdict;
  size?: "sm" | "lg";
  /** lg 전용 — 마운트 시 찍힘 애니메이션 1회 */
  animate?: boolean;
}

/** 이중 테두리 러버스탬프. 외곽 1.5px + 내곽 0.5px 같은 색. */
export function Stamp({ verdict, size = "sm", animate = false }: Props) {
  const cls = [
    styles.stamp,
    styles[verdict],
    styles[size],
    size === "lg" && animate ? styles.slam : "",
  ].join(" ");
  return (
    <span className={cls} style={{ rotate: `${ROTATE[verdict]}deg` }} role="img" aria-label={LABEL[verdict]}>
      <span className={styles.inner}>{LABEL[verdict]}</span>
    </span>
  );
}
