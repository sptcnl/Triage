import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useRegister } from "../api/hooks";
import styles from "./RegisterForm.module.css";

/** 접수 트레이 — 새 아이디어 자유 텍스트를 넣으면 P1이 구조화해 draft 등록. */
export function RegisterForm() {
  const [open, setOpen] = useState(false);
  const [rawText, setRawText] = useState("");
  const [target, setTarget] = useState("");
  const [seeds, setSeeds] = useState("");
  const register = useRegister();
  const navigate = useNavigate();

  const submit = () => {
    register.mutate(
      {
        raw_text: rawText,
        target: target.trim() || undefined,
        seed_papers: seeds.split(",").map((s) => s.trim()).filter(Boolean),
      },
      { onSuccess: (r) => navigate(`/case/${r.id}`) },
    );
  };

  if (!open) {
    return (
      <button className={styles.openBtn} onClick={() => setOpen(true)}>
        + 새 아이디어 접수
      </button>
    );
  }

  return (
    <div className={styles.form}>
      <div className={styles.formHead}>새 아이디어 접수 (P1 구조화 후 draft 등록)</div>
      <textarea
        className={styles.textarea}
        placeholder="아이디어 자유 텍스트 — 문제의식·방법·검증 계획이 드러날수록 구조화 품질이 좋습니다."
        value={rawText}
        onChange={(e) => setRawText(e.target.value)}
        rows={5}
      />
      <div className={styles.metaRow}>
        <input
          className={styles.input}
          placeholder="target (예: 포트폴리오)"
          value={target}
          onChange={(e) => setTarget(e.target.value)}
        />
        <input
          className={styles.input}
          placeholder="seed papers (쉼표 구분, 선택)"
          value={seeds}
          onChange={(e) => setSeeds(e.target.value)}
        />
      </div>
      <div className={styles.actions}>
        <button className={styles.submit} disabled={!rawText.trim() || register.isPending}
          onClick={submit}>
          {register.isPending ? "P1 구조화 중…" : "접수"}
        </button>
        <button className={styles.cancel} onClick={() => setOpen(false)}>취소</button>
        {register.error && <span className={styles.err}>{String(register.error.message)}</span>}
      </div>
    </div>
  );
}
