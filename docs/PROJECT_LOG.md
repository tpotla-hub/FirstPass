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
| 2026-12-10 | Raw API cache (`data/raw/`, git-ignored) is the source of truth; each load TRUNCATEs and rebuilds all tables in one transaction | Idempotent and simple; the dataset is small (~2.5k issues, 12k comments), so a full reload takes seconds. No merge logic to get wrong. |
| 2026-12-10 | REST only, GET only (no GraphQL) | The "read-only, GET only" rule. Cost: GitHub's `closingIssuesReferences` (GraphQL) is unavailable, so fix links come from closed-event commit SHAs, PR text and cross-references. |
| 2026-12-10 | Repo-level comments endpoint instead of per-issue comments; per-issue timeline only for issues (not PRs) | ~125 calls for all 12k comments instead of ~2.5k. Timelines are the bulk of the cost (2,549 calls). |
| 2026-12-10 | Rate limits tracked per bucket (core vs search) | The first estimate run slept 65 s because the core reserve (300) was applied to the search bucket (30/min). |
| 2026-12-10 | Maintainers = OWNER/MEMBER/COLLABORATOR association, or anyone who labeled/closed an issue they did not open; bots excluded | Association alone misses people with private org membership or former maintainers. Result: 8 (7 collaborators + original author `rk700`). |
| 2026-12-10 | Duplicate signals from 4 sources (state_reason, marked_as_duplicate, maintainer/author "duplicate of #N" comment, `duplicate` label), every row kept | Sources disagree and cover different eras; the answer key is computed from their union. `marked_as_duplicate` and `state_reason` never name the original in the REST payload. |
| 2026-12-10 | For the `duplicate` label with no named original: take a `#N` (an existing issue, not the issue itself) from a maintainer comment within ±7 days of the label; prefer explicit "duplicate of", then the closest comment, then an older issue | Raises the answer key from 43 to 51 pairs. Recorded in `duplicate_links.target_evidence`. Spot check: 6/8 label-only pairs clearly right, 2 plausible but unconfirmed. |
| 2026-12-10 | "Fixed in release X" comes mainly from the changelog (GitHub release bodies + `changes.txt`), only discussion links excluded; PR-merge → next release as a third source | Fixes in PyMuPDF rarely go through PRs (47 issues with a fixing PR vs 542 with a changelog release). Where both exist they agree 94%. |
| 2026-12-10 | PR fix regex scans PR title + body, merged PRs only | Titles like "Fix for #1234" are common here; unmerged PRs fix nothing. |
| 2026-12-10 | Comments on PRs are not stored | Not needed for issue triage yet; keeps the `comments` FK to `issues` strict. |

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

### 2026-12-10 — Prompt 2: fetch PyMuPDF history

**Built**
- `firstpass/schema.sql` (applied idempotently by `init_db()`): `issues`, `pull_requests`, `comments`, `labels`, `issue_labels` (current snapshot), `label_events`, `timeline_events`, `duplicate_links` (+ `target_evidence`), `issue_fixes`, `releases`, `issue_releases`, `maintainers`, `repo_docs`.
- `firstpass/github_fetch.py`: GET-only `GitHubClient` (core/search rate-limit buckets, sleep until reset below a 300-call reserve, retry with backoff on 5xx, 403/429 secondary limits and network errors; 404 → None). Cached, resumable pagination (each page file stores its `next` URL; atomic writes). Timelines refetched only when the issue's `updated_at` changed. Docs via the contents API.
- `scripts/fetch_history.py`: prints a call estimate first (`--estimate-only` to stop there), then fetches issues+PRs, pulls, comments, labels, releases, docs, timelines; `--since <ts>|auto` for incremental pulls; `--load-only` to rebuild the DB from cache.
- `firstpass/load.py`: cache → Postgres (NUL bytes stripped) + derivations in one transaction.
- `firstpass/derive.py` (pure functions): `extract_duplicate_refs`, `extract_fix_refs`, `extract_issue_mentions`, `extract_release_fixed`, `parse_changes_txt`, `compute_maintainers`, `resolve_label_target`, `derive_duplicate_links`, `derive_issue_fixes`, `derive_issue_releases`.
- `scripts/data_report.py` → `docs/data_report.md` (aggregates only).
- Tests: `tests/test_derive.py` (regex extractors incl. negation/quote/code/discussion-link cases; duplicate, fix and release derivations on `tests/fixtures/mini_repo.json`, synthetic data), `tests/test_github_client.py` (GET-only, bucket tracking, 5xx retry, 404, Link parsing; mocked transport).

**Verified**
- Estimate printed before fetching: 2,760 calls; actual full pull: **2,749 GET calls in 23.5 min**, quota never below 2,280; one ReadTimeout retried automatically. Cache: 128 MB in `data/raw/`.
- Loaded: 2,549 issues (matches search count), 1,124 PRs (941 merged), 12,290 comments, 23 labels, 4,075 label events, 5,259 other timeline events, 176 releases, 8 docs.
- Derived: 113 duplicate rows over 67 issues → **51 issues with a known original (the answer key)**; 58 issue→PR fix rows (47 issues); 1,006 issue→release rows (542 issues released + 5 in "next").
- Label coverage 78.0% matches the Overview figure; `duplicate` label on 39 issues now (46 ever) matches.
- Manual spot check of the 8 label-only duplicate pairs (6 clearly correct, 2 unconfirmed); checked derived maintainer list by hand; checked the top non-maintainer commenters (none are maintainers).
- `uv run pytest` → 40 passed. `git status` shows no `data/` files; `docs/data_report.md` contains no issue titles/bodies.

**Odd things in the data**
- `state_reason=completed` is GitHub's default, not a decision: only 42 close events carry an explicit reason (36 not_planned, 6 duplicate). 'Closed' ≠ 'fixed'.
- Label renames: events keep old names (`documentation bug` 26 + `documentation` 9 → now `documentation issue`; `Announcement` → `announcement`). `has test` (13) and `Has a test` (23) are two labels for the same thing.
- Label churn: `bug` was applied to 647 issues but is on 400 now (often swapped for `not a bug` or `Fixed in next release`). "Final label" ≠ "first triage label"; the backtest must choose a horizon.
- Fixes bypass PRs: only 47 issues (1.9%) have a fixing PR, while 318 are referenced from commit messages and 542 appear in the changelog.
- 2024 had a volume spike (538 issues, vs ~250–330 in other recent years); 2026 median first-maintainer response rose to 13.1 h (vs ~1.5–3 h in every year since 2016).
- Issue form adoption: the bug-report form appears in 2023 (7%) and is used by ~70–78% of issues since 2024; earlier issues are free text.
- 3 named duplicate originals (#769, #869, #2109) are not in issues or PRs (probably deleted or converted to discussions).
- Old changelog entries link to discussions (`/discussions/N`), not issues; those are excluded.

## Open questions / next steps

- Label alias map for the backtest (old → current names; merge `has test` / `Has a test`?). Decide which labels to predict: the 17 with ≥15 issues, minus process labels like `resolved`, `fix developed`, `Has a test`?
- Label prediction target: label state at a fixed horizon after creation (e.g. first maintainer label within 7 days) rather than the final labels, because of churn.
- Duplicate eval set is small (51 pairs; 16 flagged duplicates with no known original). Resolve the 16 by hand? Also look for unlabeled duplicates in comments by non-maintainers.
- Commit-based fixes: 318 issues are referenced from commits. Fetching commit messages (GET /commits/{sha}) would add a "fixed by commit" source; estimate ~320 calls.
- Incremental runs (`--since auto`) are implemented but not yet exercised on real new data; try at the next weekly pull.
- Which local embedding model? (decide in Week 1/2 based on speed vs. quality.)
- Budget tracking: where to log LLM spend per call.
