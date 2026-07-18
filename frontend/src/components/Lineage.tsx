import { Link } from "react-router-dom";
import styles from "./Lineage.module.css";

interface Props {
  ids: number[];
  current: number;
}

/** 계보 — "Nº002 → 006 → 007 → 008". current만 잉크색, 클릭 시 해당 케이스로. */
export function Lineage({ ids, current }: Props) {
  if (ids.length === 0) return null;
  return (
    <span className={styles.lineage}>
      {ids.map((id, i) => (
        <span key={id}>
          {i > 0 && <span className={styles.arrow}> → </span>}
          <Link
            to={`/case/${id}`}
            className={id === current ? styles.current : styles.other}
            onClick={(e) => e.stopPropagation()}
          >
            {i === 0 ? "Nº" : ""}
            {String(id).padStart(3, "0")}
          </Link>
        </span>
      ))}
    </span>
  );
}
