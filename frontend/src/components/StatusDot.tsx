import styles from "./StatusDot.module.css";

const STATUS_VAR: Record<string, string> = {
  draft: "var(--ink-faint)",
  surveyed: "var(--ink-soft)",
  evaluated: "var(--ink)",
  go: "var(--stamp-go)",
  pivot: "var(--stamp-pivot)",
  killed: "var(--stamp-kill)",
  done: "var(--stamp-go)",
};

/** 7px 원형 상태 표시. */
export function StatusDot({ status }: { status: string }) {
  return (
    <span
      className={styles.dot}
      style={{ background: STATUS_VAR[status] ?? "var(--ink-faint)" }}
      title={status}
    />
  );
}
