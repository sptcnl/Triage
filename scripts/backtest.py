"""과거 아이디어 소급 백테스트 — 시스템 권고 vs 실제 결론 일치율 측정 (DESIGN.md §6 Phase 4).

입력: scripts/backtest_ideas.yaml (아이디어 텍스트 + 실제 결론 go|pivot|kill)
각 아이디어에 add -> survey -> eval×4 -> gate를 자동 실행하고,
reports/backtest_YYYYMMDD.md 에 일치율 / confusion matrix / 축별 점수 분포를 쓴다
(README에 그대로 붙일 수 있는 마크다운).

사용: uv run python scripts/backtest.py [--input scripts/backtest_ideas.yaml] [--limit N] [--yes]
- 실행 전 예상 LLM 콜 수/비용을 출력하고 y/n 확인 (--yes로 생략)
- 아이디어는 실 DB에 target='backtest'로 등록되어 기록으로 남는다
"""

import argparse
import json
import sys
import traceback
from collections import Counter
from datetime import datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from triage import config, db, evaluate, gate, intake, survey  # noqa: E402

VERDICTS = ("go", "pivot", "kill")
PREDICTED_COLS = ("go", "pivot", "kill", "pending", "error")

# 아이디어당 대략적 LLM 콜 수 (아이디어 1·2·8 실측 기반 추정)
CALLS_PER_IDEA = {
    "cheap":  1 + 7 + 1 + 4 + 6 + 30,  # P2, P3 윈도우 ~7, P4, P4b ~4, P6r ~6, P6b ~30
    "strong": 6,                        # P1, P5, P6a, P6c, P7, P8
}
COST_PER_IDEA_USD = (0.35, 0.90)  # 관측 범위 기반 추정 (S2 무료)


def load_ideas(path: Path) -> list[dict]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    ideas = data.get("ideas") or []
    if not ideas:
        raise ValueError(f"{path}에 ideas가 없습니다.")
    for i, item in enumerate(ideas):
        if not item.get("text", "").strip():
            raise ValueError(f"ideas[{i}]: text가 비어 있음")
        if item.get("actual") not in VERDICTS:
            raise ValueError(f"ideas[{i}]: actual은 go|pivot|kill 중 하나여야 함: {item.get('actual')!r}")
        if "예시" in item.get("label", "") or "교체" in item.get("text", ""):
            raise ValueError(
                f"ideas[{i}]가 아직 템플릿 예시입니다 — scripts/backtest_ideas.yaml을 "
                "실제 과거 아이디어로 채우세요."
            )
    return ideas


def confirm(n: int) -> bool:
    cheap, strong = CALLS_PER_IDEA["cheap"], CALLS_PER_IDEA["strong"]
    lo, hi = COST_PER_IDEA_USD
    print(f"백테스트 대상: {n}개 아이디어")
    print(f"예상 LLM 콜: 아이디어당 ~{cheap + strong}회 (cheap ~{cheap}, strong ~{strong}) "
          f"-> 총 ~{(cheap + strong) * n}회")
    print(f"예상 비용: ${lo * n:.2f} ~ ${hi * n:.2f} (+ S2 API는 무료)")
    print(f"예상 시간: 아이디어당 5~10분 -> 총 {n * 5}~{n * 10}분")
    answer = input("계속할까요? [y/N] ").strip().lower()
    return answer == "y"


def run_one(conn, item: dict) -> dict:
    """add -> survey -> eval×4 -> gate. 실패해도 행은 남긴다."""
    row = {"label": item.get("label") or item["text"][:30], "actual": item["actual"],
           "predicted": "error", "idea_id": None, "scores": {}, "reason": ""}
    try:
        seeds = [s.strip() for s in item.get("seed_papers", "").split(",") if s.strip()]
        idea_id, _, _ = intake.add_idea(conn, item["text"], seeds, target="backtest")
        row["idea_id"] = idea_id
        survey.run_survey(conn, idea_id)
        for axis in evaluate.AXES:
            evaluate.run_eval(conn, idea_id, axis)
        verdict, message = gate.recommend(conn, idea_id)
        row["predicted"] = verdict
        row["reason"] = message[:200]
        row["scores"] = _axis_scores(conn, idea_id)
    except Exception as e:
        row["reason"] = f"{type(e).__name__}: {e}"
        traceback.print_exc()
    return row


def _axis_scores(conn, idea_id: int) -> dict:
    scores = {}
    for axis, ev in evaluate.latest_evaluations(conn, idea_id).items():
        p = json.loads(ev["payload_json"])
        if axis == "feasibility":
            scores["feasibility"] = p["feasibility"]
        elif axis == "soundness":
            scores["soundness"] = p["overall_soundness"]
        elif axis == "novelty":
            scores["novelty"] = p["verdict"]
        elif axis == "contribution":
            scores["contribution_sw"] = "S{}/W{}".format(
                sum(len(d["strengths"]) for d in p["dimensions"]),
                sum(len(d["weaknesses"]) for d in p["dimensions"]),
            )
    return scores


def build_report(rows: list[dict], generated_at: str) -> str:
    n = len(rows)
    matched = sum(1 for r in rows if r["predicted"] == r["actual"])
    rate = matched / n * 100 if n else 0.0

    lines = [
        "## Backtest: 시스템 권고 vs 실제 결론",
        "",
        f"결론을 이미 아는 과거 아이디어 {n}개에 파이프라인(add → survey → 4축 평가 → gate)을 "
        f"소급 적용한 결과입니다. 생성: {generated_at}",
        "",
        f"**일치율: {matched}/{n} ({rate:.0f}%)** — 권고는 top-10 retrieval 기준이며 "
        "최종 판단은 사람이라는 전제 하의 참고 지표입니다.",
        "",
        "### Confusion matrix (행=실제, 열=시스템 권고)",
        "",
        "| 실제 \\ 권고 | " + " | ".join(PREDICTED_COLS) + " |",
        "|---|" + "---|" * len(PREDICTED_COLS),
    ]
    matrix = Counter((r["actual"], r["predicted"]) for r in rows)
    for actual in VERDICTS:
        cells = [str(matrix.get((actual, p), 0)) for p in PREDICTED_COLS]
        lines.append(f"| **{actual}** | " + " | ".join(cells) + " |")

    lines += [
        "",
        "### 아이디어별 결과",
        "",
        "| 아이디어 | 실제 | 권고 | feas | sound | novelty | contrib S/W |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        s = r["scores"]
        mark = "✅" if r["predicted"] == r["actual"] else "❌"
        lines.append(
            f"| {r['label']} | {r['actual']} | {r['predicted']} {mark} "
            f"| {s.get('feasibility', '-')} | {s.get('soundness', '-')} "
            f"| {s.get('novelty', '-')} | {s.get('contribution_sw', '-')} |"
        )

    feas = [r["scores"]["feasibility"] for r in rows if "feasibility" in r["scores"]]
    sound = [r["scores"]["soundness"] for r in rows if "soundness" in r["scores"]]
    novelty_counts = Counter(r["scores"].get("novelty") for r in rows if r["scores"].get("novelty"))
    lines += [
        "",
        "### 축별 분포",
        "",
        f"- feasibility: {sorted(feas)} (평균 {sum(feas) / len(feas):.1f})" if feas else "- feasibility: 없음",
        f"- soundness: {sorted(sound)} (평균 {sum(sound) / len(sound):.1f})" if sound else "- soundness: 없음",
        f"- novelty: " + ", ".join(f"{k} {v}" for k, v in novelty_counts.items()) if novelty_counts else "- novelty: 없음",
        "",
        "오류/보류 행의 사유:",
    ]
    problem_rows = [r for r in rows if r["predicted"] in ("error", "pending")]
    if problem_rows:
        lines += [f"- {r['label']}: {r['reason']}" for r in problem_rows]
    else:
        lines.append("- 없음")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default=str(ROOT / "scripts" / "backtest_ideas.yaml"))
    parser.add_argument("--limit", type=int, help="앞에서 N개만 실행")
    parser.add_argument("--yes", action="store_true", help="비용 확인 생략")
    args = parser.parse_args()

    ideas = load_ideas(Path(args.input))
    if args.limit:
        ideas = ideas[: args.limit]
    if not args.yes and not confirm(len(ideas)):
        print("중단됨.")
        sys.exit(1)

    conn = db.connect(config.db_path())
    rows = []
    try:
        for i, item in enumerate(ideas, 1):
            label = item.get("label") or item["text"][:30]
            print(f"\n[{i}/{len(ideas)}] {label} ...", flush=True)
            row = run_one(conn, item)
            print(f"  -> 실제={row['actual']}, 권고={row['predicted']}", flush=True)
            rows.append(row)
    finally:
        conn.close()

    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M")
    report = build_report(rows, generated_at)
    out_dir = ROOT / "reports"
    out_dir.mkdir(exist_ok=True)
    out_path = out_dir / f"backtest_{datetime.now().strftime('%Y%m%d')}.md"
    out_path.write_text(report, encoding="utf-8", newline="\n")
    print(f"\n리포트 저장: {out_path}")
    print(report)


if __name__ == "__main__":
    main()
