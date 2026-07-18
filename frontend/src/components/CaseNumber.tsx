import styles from "./CaseNumber.module.css";

interface Props {
  id: number;
  /** ISO-ish 문자열 (예: "2026-07-17 13:29:10") — 주어지면 " — 2026.07.17" 표기 */
  date?: string;
}

export function formatCaseNo(id: number): string {
  return `CASE Nº ${String(id).padStart(3, "0")}`;
}

/** "CASE Nº 008 — 2026.07.17" 모노 포맷터. */
export function CaseNumber({ id, date }: Props) {
  const day = date ? ` — ${date.slice(0, 10).replaceAll("-", ".")}` : "";
  return (
    <span className={styles.caseNo}>
      {formatCaseNo(id)}
      {day}
    </span>
  );
}
