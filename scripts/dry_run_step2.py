"""S2 없이 Survey STEP 2 (임베딩 필터 -> P3 facet 재순위)만 돌리는 드라이런.

사용: uv run python scripts/dry_run_step2.py [idea_id] [fixture_path]
기본: 아이디어 1, tests/fixtures/sar_papers.json

실 DB를 사용한다 (llm_calls 로깅 포함). fixture 논문은 실존 arXiv 논문이라
papers 테이블에 upsert되어도 무해하며, idea_papers/status는 건드리지 않는다.
"""

import logging
import sys
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from triage import config, db, embed, rerank, survey  # noqa: E402

idea_id = int(sys.argv[1]) if len(sys.argv) > 1 else 1
fixture = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "tests/fixtures/sar_papers.json"

conn = db.connect(config.db_path())
idea_row = conn.execute("SELECT * FROM ideas WHERE id = ?", (idea_id,)).fetchone()
if idea_row is None:
    sys.exit(f"아이디어 {idea_id} 없음")

papers = survey.load_fixture_papers(conn, fixture)
print(f"\n아이디어 {idea_id}: {idea_row['purpose'][:70]}...")
print(f"fixture 논문 {len(papers)}편\n")

print("=== STEP 2-1: SPECTER-2 임베딩 필터 (코사인 내림차순) ===")
filtered = embed.filter_top_n(survey.idea_text_for_embedding(idea_row), papers)
for i, (p, sim) in enumerate(filtered, 1):
    print(f"  {i:>2}. {sim:.3f}  [{p.year}] {p.title[:75]}")

print("\n=== STEP 2-2: P3 facet 재순위 (top-10) ===")
top = rerank.facet_rerank(conn, idea_row, [p for p, _ in filtered])
for i, p in enumerate(top, 1):
    print(f"  #{i:>2}  [{p.year}] {p.title[:75]}")

conn.close()
