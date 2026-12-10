# firstpass

firstpass is a GitHub issue-triage assistant. It reads new issues on a target repository (currently [pymupdf/PyMuPDF](https://github.com/pymupdf/PyMuPDF)), compares them with the repo's history, and gives maintainers a first pass: suggested labels, likely duplicates, missing information, and a draft reply grounded in cited sources. It runs in read-only **shadow mode**: it never posts, labels or closes anything on the target repo.

## Setup

Requirements: Python 3.11+, [uv](https://docs.astral.sh/uv/), Docker.

Postgres is published on host port **5433** (to avoid clashing with a local Postgres on 5432).

```bash
# 1. Start Postgres 16 + pgvector
docker compose -f docker/docker-compose.yml up -d

# 2. Configure
cp .env.example .env        # then put your GitHub token in GITHUB_TOKEN

# 3. Install deps and verify
uv sync
uv run python scripts/check_setup.py
uv run pytest
```

`check_setup.py` prints PASS/FAIL for: `.env` loading, Postgres connection, pgvector extension, and GitHub token (via `GET /rate_limit`).

## Pull the history (read-only)

```bash
uv run python scripts/fetch_history.py --estimate-only   # API-call estimate, no fetching
uv run python scripts/fetch_history.py                   # full pull (~2.8k GET calls, resumable)
uv run python scripts/fetch_history.py --since auto      # incremental: only items updated since last pull
uv run python scripts/fetch_history.py --load-only       # rebuild the DB from the local cache
uv run python scripts/data_report.py                     # writes docs/data_report.md
```

Then build the derived tables (a reload empties them, so re-run these after `fetch_history.py`):

```bash
uv run python scripts/build_label_truth.py   # label_truth + docs/label_truth_report.md
uv run python scripts/parse_issues.py        # parsed_issues (only issues on an older parse_version)
uv run python scripts/parse_report.py        # docs/parse_report.md
```

Raw API responses are cached in `data/raw/` (git-ignored; never committed). The fetcher only issues GET requests.

Project status, decisions and roadmap live in [docs/PROJECT_LOG.md](docs/PROJECT_LOG.md).
