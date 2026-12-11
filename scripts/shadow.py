"""Shadow mode poller: predict and draft replies for new PyMuPDF issues, never post anything.

  uv run python scripts/shadow.py --once                    # one poll
  uv run python scripts/shadow.py --once --backfill-days 14 # also predict issues filed in the last 14 days
  uv run python scripts/shadow.py                           # poll every 10 minutes until stopped (Ctrl-C)

Read-only on GitHub (GET only, conditional requests). LLM spend is capped by LLM_BUDGET_USD and by a
daily cap of $0.05 (--daily-cap). Predictions use only data from before each issue was filed.
"""

from __future__ import annotations

import argparse
import json
import sys
import time

from firstpass.config import get_settings
from firstpass.db import connect, init_db
from firstpass.github_fetch import GitHubClient
from firstpass.llm import LLM
from firstpass.shadow import DAILY_CAP_USD, POLL_SECONDS, SHADOW_PURPOSE, Shadow


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="run one poll and exit")
    ap.add_argument("--interval", type=int, default=POLL_SECONDS, help="seconds between polls")
    ap.add_argument("--backfill-days", type=int, help="predict issues created in the last N days too")
    ap.add_argument("--daily-cap", type=float, default=DAILY_CAP_USD, help="hard LLM cap per UTC day (USD)")
    args = ap.parse_args()
    init_db()
    s = get_settings()
    client = GitHubClient(s.github_token, reserve=100)
    llm = LLM(daily_cap_usd=args.daily_cap, daily_cap_prefix=SHADOW_PURPOSE)
    try:
        with connect() as conn:
            sh = Shadow(conn, client, s.target_repo, llm)
            first = True
            while True:
                summary = sh.run_once(args.backfill_days if first else None)
                first = False
                print(json.dumps(summary), flush=True)
                if args.once:
                    break
                time.sleep(args.interval)
    except KeyboardInterrupt:
        print("stopped")
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
