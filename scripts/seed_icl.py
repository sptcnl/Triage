"""INC 공개 저장소의 expert-labeled 예시로 novelty_examples를 시딩한다.

데이터: github.com/simra-shahid/idea_novelty_checker
       data/benchmark_data/train-with-reasoning.csv
포맷: idea, paper0..9_{title,abstract,url}, class(novel|not novel), reasoning

규칙 (DESIGN.md §3 규칙 2 / INC Table 1):
- (idea, papers, class, reasoning) 풀세트가 안 갖춰진 행은 스킵 — 부분 포함은 성능을 깎는다.
  (논문 티플이 8/10편 미만인 행도 스킵)
- novel/not_novel 균형 삽입 (기본 8개 = 4/4).
- 저장소 접근 실패 시 scripts/icl_fallback.json(같은 CSV에서 추출해둔 풀세트 2개)으로 폴백.

사용: uv run python scripts/seed_icl.py [--limit 8] [--csv 로컬경로]
"""

import argparse
import csv
import io
import json
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from triage import config, db  # noqa: E402

CSV_URL = (
    "https://raw.githubusercontent.com/simra-shahid/idea_novelty_checker/"
    "main/data/benchmark_data/train-with-reasoning.csv"
)
FALLBACK = Path(__file__).parent / "icl_fallback.json"
MIN_PAPERS = 8


def row_to_example(row: dict) -> dict | None:
    """CSV 행 -> 풀세트 예시. 풀세트가 아니면 None."""
    label = row.get("class", "").strip().replace(" ", "_")
    idea = row.get("idea", "").strip()
    reasoning = row.get("reasoning", "").strip()
    papers = []
    for j in range(10):
        title = row.get(f"paper{j}_title", "").strip()
        abstract = row.get(f"paper{j}_abstract", "").strip()
        if title and abstract:
            papers.append({"title": title, "abstract": abstract})
    if label not in ("novel", "not_novel") or not idea or not reasoning:
        return None
    if len(papers) < MIN_PAPERS:
        return None
    return {"idea_text": idea, "papers": papers, "label": label, "reasoning": reasoning}


def load_examples(csv_path: str | None) -> list[dict]:
    if csv_path:
        text = Path(csv_path).read_text(encoding="utf-8")
    else:
        try:
            resp = httpx.get(CSV_URL, timeout=30, follow_redirects=True)
            resp.raise_for_status()
            text = resp.text
        except Exception as e:
            print(f"저장소 접근 실패({e}) — 폴백 {FALLBACK.name} 사용 (풀세트 2개).")
            print("부족분은 promote로 내 판정 사례를 축적해 채울 것 (README 한계 참고).")
            return json.loads(FALLBACK.read_text(encoding="utf-8"))

    rows = list(csv.DictReader(io.StringIO(text)))
    examples = [e for e in (row_to_example(r) for r in rows) if e]
    skipped = len(rows) - len(examples)
    if skipped:
        print(f"풀세트 미달로 {skipped}행 스킵 (논문 <{MIN_PAPERS}편 또는 필드 결측).")
    return examples


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=8, help="삽입할 총 예시 수 (기본 8)")
    parser.add_argument("--csv", help="로컬 CSV 경로 (다운로드 대신)")
    args = parser.parse_args()

    examples = load_examples(args.csv)
    novel = [e for e in examples if e["label"] == "novel"]
    not_novel = [e for e in examples if e["label"] == "not_novel"]
    print(f"사용 가능: novel {len(novel)} / not_novel {len(not_novel)}")

    # 균형: 절반씩, 한쪽이 모자라면 다른 쪽으로 채움
    half = args.limit // 2
    picked = not_novel[: args.limit - half] + novel[:half]
    deficit = args.limit - len(picked)
    if deficit > 0:
        pool = novel[half:] + not_novel[args.limit - half:]
        picked += pool[:deficit]

    conn = db.connect(config.db_path())
    inserted = skipped_dup = 0
    try:
        for e in picked:
            dup = conn.execute(
                "SELECT 1 FROM novelty_examples WHERE idea_text = ?", (e["idea_text"],)
            ).fetchone()
            if dup:
                skipped_dup += 1
                continue
            with conn:
                conn.execute(
                    "INSERT INTO novelty_examples (idea_text, papers_json, label, reasoning) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        e["idea_text"],
                        json.dumps(e["papers"], ensure_ascii=False),
                        e["label"],
                        e["reasoning"],
                    ),
                )
            inserted += 1
        total = conn.execute("SELECT count(*) FROM novelty_examples").fetchone()[0]
    finally:
        conn.close()

    print(f"삽입 {inserted}개 (중복 스킵 {skipped_dup}), novelty_examples 총 {total}개.")
    print("확인: uv run triage novelty-examples list")


if __name__ == "__main__":
    main()
