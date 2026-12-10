# firstpass: project log

Living document. Updated after every task, before committing.

## Overview

firstpass is a GitHub issue-triage bot. For each new issue on a target repo it produces a maintainer-facing "first pass":

- suggested labels
- likely duplicates (with links)
- missing information (version, OS, repro file, minimal code, ...)
- a draft reply grounded in cited sources (past issues, docs, changelog)

**Target repo: [pymupdf/PyMuPDF](https://github.com/pymupdf/PyMuPDF).** Why:

- ~2,549 issues of history to learn from, with steady inflow (~7 new issues/week)
- 78% of issues are labeled, so labels are usable as ground truth
- Meaningful, triage-relevant labels such as `fixed in next release` and `upstream bug`
- 39 issues labeled as duplicates, giving a small but real duplicate-detection eval set
- No existing triage bot on the repo

## Constraints

- **$5 total LLM budget** for the whole project. Prefer local/free tools (local embeddings, heuristics, small models); spend LLM calls only where they clearly add value, and track spend.
- **Read-only on the target repo.** Never post, comment, close, or label there. Output goes to our own DB/dashboard only (shadow mode).
- **Leak-free backtest.** When evaluating on a historical issue, the system may only see data that existed *before* that issue was created (no later comments, labels, edits, or issues).

## Roadmap

- **Week 1:** data pull (issues, comments, labels, events), parsing/normalization, label prediction, leak-free backtest harness.
- **Week 2:** duplicate detection with hybrid retrieval (BM25 + embeddings) + rerank, missing-info check, comparison table of approaches.
- **Week 3:** draft replies, policy layer (what may be suggested, confidence thresholds), Streamlit dashboard, shadow mode on live issues.
- **Week 4:** maintainer outreach, README case study with results.

## Decisions log

| Date | Decision | Why |
|---|---|---|
| 2026-12-10 | Python 3.11+, managed with uv | Strong ecosystem for retrieval/ML; uv is fast and reproducible (lockfile). |
| 2026-12-10 | Postgres 16 + pgvector (Docker, `pgvector/pgvector:pg16`) | One store for relational issue data, full-text search, and vectors; enables hybrid retrieval in SQL. |
| 2026-12-10 | Target repo: pymupdf/PyMuPDF | Large labeled history, useful labels, duplicate labels for eval, steady inflow, no existing bot (see Overview). |
| 2026-12-10 | Local embeddings (no paid embedding API) | Fits the $5 budget; embedding ~2.5k issues locally is cheap and repeatable. |
| 2026-12-10 | Claude co-author attribution off (`.claude/settings.json` → `attribution.commit/pr = ""`) | Commits and PRs are authored by the project owner alone. |
| 2026-12-10 | Docker Postgres published on host port **5433** (not 5432) | A pre-existing local Postgres already listens on localhost:5432 and intercepted connections ("role firstpass does not exist"). Moving the container avoids touching the user's existing install. |
| 2026-12-10 | Remote `origin` = github.com/tpotla-hub/firstpass; local history built on top of its `main` (MIT LICENSE) | Keep the existing GitHub history; no conflicts since GitHub only had LICENSE. |
| 2026-12-10 | Flat package layout (`firstpass/`), pytest in a uv `dev` dependency group | Layout as specified; keeps test tooling out of runtime deps. |

## Step log

### 2026-12-10 — Prompt 1: setup

**Built**
- Git repo (`main`), `.gitignore` (ignores `.env`, Python artifacts, `.venv`, `data/`, `.claude/settings.local.json`).
- `.claude/settings.json` disabling Claude attribution on commits and PRs.
- `pyproject.toml` (uv, Python ≥3.11) with deps: psycopg[binary], pgvector, httpx, python-dotenv, pydantic; pytest (dev group). `uv.lock` committed.
- `firstpass/config.py`: pydantic `Settings` loaded from `.env` (GITHUB_TOKEN, DATABASE_URL, TARGET_REPO, default `pymupdf/PyMuPDF`, validated as `owner/name`). Real env vars override `.env`.
- `firstpass/db.py`: `connect()` (registers pgvector adapter) and idempotent `init_db()` (`CREATE EXTENSION IF NOT EXISTS vector`). No tables yet.
- `docker/docker-compose.yml`: `pgvector/pgvector:pg16`, named volume `pgdata`, host port 5433 → container 5432, healthcheck.
- `scripts/check_setup.py`: PASS/FAIL for .env, Postgres, pgvector, GitHub token (`GET /rate_limit`, prints remaining quota).
- `tests/test_config.py`: 4 tests on config loading with a fake env file.
- `README.md`, this log.

**Verified**
- `uv sync` resolved on Python 3.11.14; `uv run pytest` → 4 passed.
- `check_setup.py` without `.env` → clean FAIL message, exit code 1.
- `docker compose up -d` → container `firstpass-db` healthy (OrbStack).
- First `check_setup.py` run: Postgres FAIL ("role firstpass does not exist") because a local Postgres (PID 912) owns localhost:5432. Fixed by publishing the container on 5433 and updating `DATABASE_URL` in `.env.example` and `.env`.
- Second run: all 4 PASS: .env loads; Postgres 16.16; pgvector 1.0.0 (test distance query OK); GitHub token authenticated, core quota 5000/5000.

## Open questions / next steps

- Prompt 2: design the schema (issues, comments, labels, label events, timeline, embeddings), with timestamps that make the "as of issue creation" cutoff easy to enforce.
- Which local embedding model? (e.g. a small sentence-transformers model; decide in Week 1/2 based on speed vs. quality.)
- How to recover historical label state at issue creation time (issue events API) for a leak-free label-prediction backtest.
- Budget tracking: where to log LLM spend per call.
