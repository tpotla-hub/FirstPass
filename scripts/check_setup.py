"""Sanity-check the local setup. Run: uv run python scripts/check_setup.py"""

from __future__ import annotations

import sys

import httpx

from firstpass.config import DEFAULT_ENV_FILE, Settings, load_settings
from firstpass.db import connect, init_db

results: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str) -> None:
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")


def check_env() -> Settings | None:
    if not DEFAULT_ENV_FILE.exists():
        record(".env loads", False, f"{DEFAULT_ENV_FILE} not found (copy .env.example)")
        return None
    try:
        s = load_settings()
    except Exception as e:  # pydantic ValidationError lists missing keys
        record(".env loads", False, str(e).splitlines()[0] + " ... " + str(e).splitlines()[-1])
        return None
    record(".env loads", True, f"TARGET_REPO={s.target_repo}")
    return s


def check_postgres(s: Settings) -> bool:
    try:
        with connect(s.database_url, vector=False) as conn:
            version = conn.execute("SHOW server_version").fetchone()[0]
        record("Postgres connects", True, f"server {version}")
        return True
    except Exception as e:
        record("Postgres connects", False, f"{type(e).__name__}: {e}".strip())
        return False


def check_pgvector(s: Settings) -> None:
    try:
        init_db(s.database_url)
        with connect(s.database_url) as conn:
            row = conn.execute(
                "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
            ).fetchone()
            dist = conn.execute("SELECT '[1,2,3]'::vector <-> '[1,2,4]'::vector").fetchone()[0]
        if row is None:
            record("pgvector enabled", False, "extension not found after init_db()")
        else:
            record("pgvector enabled", True, f"vector {row[0]} (test distance={dist:.1f})")
    except Exception as e:
        record("pgvector enabled", False, f"{type(e).__name__}: {e}".strip())


def check_github(s: Settings) -> None:
    try:
        r = httpx.get(
            "https://api.github.com/rate_limit",
            headers={
                "Authorization": f"Bearer {s.github_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "firstpass-setup-check",
            },
            timeout=15,
        )
    except httpx.HTTPError as e:
        record("GitHub token works", False, f"{type(e).__name__}: {e}")
        return
    if r.status_code != 200:
        record("GitHub token works", False, f"HTTP {r.status_code}: {r.text[:200]}")
        return
    core = r.json()["resources"]["core"]
    # Unauthenticated limit is 60/h; authenticated is 5000/h.
    if core["limit"] <= 60:
        record("GitHub token works", False, f"token not applied (limit={core['limit']})")
        return
    record("GitHub token works", True, f"core quota {core['remaining']}/{core['limit']} remaining")


def main() -> int:
    s = check_env()
    if s is not None:
        if check_postgres(s):
            check_pgvector(s)
        else:
            record("pgvector enabled", False, "skipped: Postgres unreachable")
        check_github(s)
    failed = [n for n, ok, _ in results if not ok]
    print("\nAll checks passed." if not failed else f"\n{len(failed)} check(s) failed: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
