"""작업 큐 + Telegram 알림 e2e 검증 — sleep 5초 더미 작업.

사용: uv run python scripts/test_notify.py
큐에 test 작업을 넣고(분리 프로세스 스폰) queued→running→done 전이를 폴링으로 확인한다.
TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID가 .env에 있으면 완료 알림이 오고, 없으면 스킵 로그만 남는다.
"""

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from triage import config, db, jobs  # noqa: E402

telegram_ok = bool(config.get_secret("telegram_bot_token") and config.get_secret("telegram_chat_id"))
print(f"Telegram 설정: {'있음 — 완료 알림이 갈 것' if telegram_ok else '없음 — 알림은 스킵됨 (에러 없이 동작해야 정상)'}")

job_id = jobs.enqueue("test", None, {"seconds": 5})
print(f"작업 {job_id} 등록 (sleep 5s). 상태 전이 폴링:")

conn = db.connect(config.db_path())
seen = None
for _ in range(60):
    status = conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()["status"]
    if status != seen:
        print(f"  -> {status}")
        seen = status
    if status in ("done", "failed"):
        break
    time.sleep(0.5)
row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
conn.close()

if row["status"] == "done":
    print(f"성공: 작업 {job_id} 완료 (finished_at={row['finished_at']}).")
    print("Telegram을 설정했다면 '[Triage] job test 완료 — sleep 5s 완료' 수신 확인.")
    sys.exit(0)
print(f"실패: status={row['status']}, error={row['error']}")
print("분리 프로세스 로그는 jobs.log 참고.")
sys.exit(1)
