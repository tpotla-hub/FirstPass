"""Export the read-only public dashboard snapshot.

  uv run python scripts/export_snapshot.py

Reads the local Postgres and results/*.json (through triagist.dashboard_data, the same code the local
dashboard uses), keeps only the allowlisted fields in triagist/snapshot.py, and writes
public_dashboard/data/snapshot.json. Fails without writing if anything outside the allowlist,
a body field or a key-like string would get in.
"""

from __future__ import annotations

import json

from triagist.config import PROJECT_ROOT
from triagist.dashboard_data import build_view
from triagist.snapshot import make_snapshot

OUT = PROJECT_ROOT / "public_dashboard" / "data" / "snapshot.json"


def main() -> None:
    snap = make_snapshot(build_view())
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(snap, indent=1, ensure_ascii=False) + "\n")
    print(f"wrote {OUT.relative_to(PROJECT_ROOT)}: {len(snap['issues'])} issues, "
          f"{len(snap['llm_calls'])} cost rows, generated {snap['snapshot_generated_at']}")


if __name__ == "__main__":
    main()
