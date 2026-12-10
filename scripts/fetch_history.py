"""Pull the target repo's history into data/raw/ (GET only), then load it into Postgres.

  uv run python scripts/fetch_history.py                  # full pull (resumes from cache)
  uv run python scripts/fetch_history.py --estimate-only  # print the API-call estimate and stop
  uv run python scripts/fetch_history.py --since 2026-12-01T00:00:00Z   # incremental
  uv run python scripts/fetch_history.py --since auto     # incremental from newest cached updated_at
  uv run python scripts/fetch_history.py --load-only      # rebuild DB from cache, no network
"""

from __future__ import annotations

import argparse
import math
import sys
import time

from firstpass.config import get_settings
from firstpass.db import connect, init_db
from firstpass.github_fetch import RAW_DIR, Fetcher, GitHubClient, iter_cached_pages
from firstpass.load import load_and_derive


def auto_since() -> str | None:
    newest = max((i["updated_at"] for page in iter_cached_pages("issues") for i in page), default=None)
    if newest is None:
        print("no cached issues yet; doing a full pull")
    return newest


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", help="ISO timestamp (updated_at) for an incremental pull, or 'auto'")
    ap.add_argument("--estimate-only", action="store_true")
    ap.add_argument("--load-only", action="store_true")
    ap.add_argument("--reserve", type=int, default=300,
                    help="pause until the hourly reset when fewer calls than this remain")
    args = ap.parse_args()
    s = get_settings()

    if not args.load_only:
        since = auto_since() if args.since == "auto" else args.since
        client = GitHubClient(s.github_token, reserve=args.reserve)
        f = Fetcher(client, s.target_repo)
        t0 = time.time()

        est = f.rough_estimate()
        n_issues, n_prs = est.pop("_issues"), est.pop("_prs")
        print(f"{s.target_repo}: {n_issues} issues, {n_prs} PRs (search API, total history)")
        print("Rough API-call estimate for a full, uncached pull:")
        for k, v in est.items():
            print(f"  {k:28s} {v:6d}")
        print(f"  {'TOTAL':28s} {sum(est.values()):6d}   (limit 5000/hour; reserve {args.reserve})")
        if since:
            print(f"Incremental mode: only items updated since {since}")
        if args.estimate_only:
            return 0

        print("\n[1/6] issues + PRs list")
        items = f.fetch_issues(since)
        issues = [i for i in items if "pull_request" not in i]
        stale = [i for i in issues if not f.timeline_is_fresh(i)]
        n_comments = sum(i.get("comments", 0) for i in items)
        refined = (math.ceil(n_comments / 100) + math.ceil(n_prs / 100) + len(stale) + 15)
        print(f"  {len(issues)} issues / {len(items) - len(issues)} PRs in this pull; "
              f"{len(stale)} timelines to (re)fetch.")
        print(f"  Refined estimate for the remaining steps: ~{refined} calls "
              f"(uncached; cached pages cost 0). Quota now: {client.rate.remaining}")

        print("[2/6] pulls (merge info)")
        f.fetch_pulls(since)
        print("[3/6] comments")
        f.fetch_comments(since)
        print("[4/6] labels, releases")
        f.fetch_simple("labels", since)
        f.fetch_simple("releases", since)
        print("[5/6] docs + issue template history")
        print("  " + ", ".join(f.fetch_docs()))
        print(f"  template versions downloaded: {f.fetch_template_history()}")
        print(f"[6/6] timelines: {len(stale)}")
        for k, issue in enumerate(stale, 1):
            f.fetch_timeline(issue)
            if k % 200 == 0 or k == len(stale):
                print(f"  {k}/{len(stale)} (quota left {client.rate.remaining})", flush=True)
        client.close()
        print(f"Fetch done: {client.rate.calls} API calls in {time.time() - t0:.0f}s, "
              f"cache at {RAW_DIR}")

    print("\nLoading cache into Postgres + deriving ...")
    init_db()
    with connect() as conn:
        counts = load_and_derive(conn, s.target_repo)
    for k, v in counts.items():
        print(f"  {k:16s} {v}")
    print("\nDerived tables were emptied by the reload; now run:\n"
          "  uv run python scripts/build_label_truth.py && uv run python scripts/parse_issues.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
