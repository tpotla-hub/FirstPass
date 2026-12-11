"""Parse every issue's title + body into parsed_issues.

  uv run python scripts/parse_issues.py          # parse issues missing or on an older parse_version
  uv run python scripts/parse_issues.py --force  # reparse everything
"""

from __future__ import annotations

import argparse
import sys
import time

from firstpass.db import connect, init_db
from firstpass.parse import PARSE_VERSION, build_specs, parse_issue, store_parsed

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    init_db()
    t0 = time.time()
    with connect() as conn:
        specs = build_specs([dict(name=n, content=c, first_seen_at=f, last_seen_at=l) for n, c, f, l in
                             conn.execute("SELECT name, content, first_seen_at, last_seen_at "
                                          "FROM issue_templates")])
        print(f"template structures: {', '.join(s.name for s in specs)}")
        where = "" if args.force else (
            "WHERE NOT EXISTS (SELECT 1 FROM parsed_issues p WHERE p.issue_number = i.number "
            f"AND p.parse_version = {PARSE_VERSION})")
        issues = conn.execute(f"SELECT number, title, body, created_at FROM issues i {where}").fetchall()
        rows = []
        for number, title, body, created in issues:
            out = parse_issue(title, body, specs, created)
            out["issue_number"] = number
            rows.append(out)
        store_parsed(conn, rows)
    print(f"parsed {len(rows)} issues (parse_version {PARSE_VERSION}) in {time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
