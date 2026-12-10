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
| 2026-12-10 | **Label alias map** (`firstpass/labels.py`): `documentation bug`→`documentation issue`, `documentation`→`documentation issue`, `Announcement`→`announcement`, `has test`→`Has a test`, `v1.7`→dropped | The first three are GitHub renames: 100% of their issues now carry the new name with no labeled event for it (`infer_aliases` reproduces this automatically). `has test`/`Has a test` are two live labels with one meaning; the newer name wins. `v1.7` was a 2015 version label with no successor. |
| 2026-12-10 | **TRIAGE vs LIFECYCLE split** (`firstpass/label_classes.toml`). TRIAGE (12): bug, upstream bug, not a bug, enhancement, enhancement-upstream, question, documentation issue, building, security, announcement, invalid, junk mail. LIFECYCLE (10): example required, Waiting for information, fix developed, Fixed in next release, Has a test, Works in rebased, resolved, postpone, wontfix, duplicate | TRIAGE = what the issue is (knowable from the report); LIFECYCLE = where it is in its life (depends on later events). `not a bug` and `invalid` are judgments about the report, so TRIAGE. `example required`/`Waiting for information` are LIFECYCLE but feed the missing-info check later. Build fails on any unclassified label. |
| 2026-12-10 | **Label truth rule**: TRIAGE labels (after aliasing) added by a maintainer within 7 days of creation and still present at creation+7d (net state) → `label_truth` | "Added within 7 days" taken as net state so corrections (`bug` → `not a bug` on day 2) are not truth. Maintainer = derived `maintainers` table (label events carry no association). Median add delay for the 7 predictable labels is ≤0.7 days; 86–100% of adds happen within 7 days. |
| 2026-12-10 | Template auto-labels are NOT truth (pending owner decision) | All 993 non-maintainer label events are auto-labels from the old templates (`bug`/`enhancement`/`question`, actor = reporter, 0 s after creation). Excluding them follows the rule but drops implicit confirmations: counting auto-labels a maintainer left in place after engaging would raise `bug` 132→373, `enhancement` 103→337, `question` 96→274. |
| 2026-12-10 | Issue template history fetched from git (commits touching `.github/ISSUE_TEMPLATE`, blobs deduplicated; `issue_templates`) | ~400 issues (2019–2023) use an old Markdown template that no longer exists. 7 distinct structures; when headings tie, the version live at issue creation wins. Cost: ~160 GET calls. |
| 2026-12-10 | Parser reads current title+body only; `parse_version` stored per row | Comments are excluded (no leakage). REST only returns the current body, so author edits after creation do leak; we cannot see the original body without GraphQL `userContentEdits`. |
| 2026-12-10 | Error normalization: drop module prefix and MuPDF `code=N:`; lowercase; quoted paths/filenames → `<file>`; other quoted text kept unquoted; addresses → `<addr>`; `N 0 R` → `<obj>`; numbers → `<n>` | Keeps the substance (e.g. attribute names in AttributeError) and removes report-specific details. Crashes (segfault, 0xC0000005/0xC0000409, Fatal Python error) collapse to one `Crash: segmentation fault` string. |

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

### 2026-12-10 — Prompt 3: label truth and parse step

**Built**
- `firstpass/labels.py` (`LABEL_ALIASES`, `canonical`, `load_label_classes`, `infer_aliases`, `labels_at_triage`), `firstpass/label_classes.toml`.
- `scripts/build_label_truth.py` → tables `label_truth`, `label_truth_summary`; `docs/label_truth_report.md`.
- Template history: `Fetcher.fetch_template_history()` (step 5 of `fetch_history.py`), table `issue_templates` (77 blobs → 7 distinct structures).
- `firstpass/parse.py` (`parse_issue` + extractors: errors/normalization, traceback signature incl. IPython format, versions incl. form fields and old-template config bullets, code blocks, attachments, template match + section status, clean_text), `scripts/parse_issues.py` → `parsed_issues` (2,549 rows in ~2 s, parse_version 5), `scripts/parse_report.py` → `docs/parse_report.md`.
- Load now `TRUNCATE ... CASCADE`s (derived tables reference `issues`); `fetch_history.py` prints the rebuild commands.

**Results**
- Label truth: **1,004 / 2,549 issues (39.4%)** have ≥1 truth label; 1,026 rows. 7 predictable labels (≥15 examples): not a bug 455, upstream bug 135, bug 132, enhancement 103, question 96, documentation issue 46, invalid 33. Not predictable: enhancement-upstream 14, announcement 7, building 3, junk mail 1, security 1.
- Parse coverage: error string 16.6%, traceback 6.6%, PyMuPDF version 52.2% (form 736, text 321, fitz.__doc__ 205, config bullets 59), Python version 53.0%, OS 56.7%, attachment 40.3% (PDF 24.7%, image 22.2%), template detected 52.3% (82.7% in 2024).
- Required sections not filled: 4.2% of form issues vs 20–23% of old Markdown-template issues.
- **Exact error matching on the duplicate key: 6 of 48 pairs share an identical primary error, and all 6 are the generic `Crash: segmentation fault` (shared by ~70 issues). Specific errors: 0/48.** Only 12/48 pairs have an error on both sides; 1 near miss (same `cmscreatetransform(...) failed`, different colorspace bytes). The other 5 differing pairs are true duplicates with different symptoms. (The answer key has 51 pairs; 3 originals are not in the data, leaving 48.)

**Verified**
- `uv run pytest` → 87 passed (normalization equivalence cases, extractors, templates incl. tie-break, labels, regressions from spot checks).
- Spot check, 20 random issues (seed 20261210), 7 fields each (error, traceback, PyMuPDF version, Python version, OS, attachments, template) = 140 judgments. parse_version 2 got **133/140 (95%)**. Wrong: #808 `PyMuPDF v.1.12.05` missed; #2146 `Fatal Python error` + `0xC0000409` crash missed; #2691 old-template config bullets missed (PyMuPDF + Python version) and IPython traceback missed; #4439 form value `1.24.x or earlier` truncated to `1.24`, and old-style IPython traceback missed. All but the last are fixed in v3–v5 (sample is now 139/140, but it was the tuning set).
- Held-out check, 10 more random issues (seed 777), 70 judgments: **66/70 before the inline-span fix**. Wrong: #3549 MuPDF errors quoted inline in backticks (fixed in v5); #2444 feature template with only 1 heading kept → not detected; #205 a link to a docs PDF counted as a PDF attachment; #1749 pip `ERROR:` (hash mismatch) not captured (out of scope: not an exception line).
- Known limits: unfenced (indented) code is not counted as a code block; old IPython tracebacks (`path in func(args)`) not parsed; a title error and the same body error can differ by trailing text (e.g. "(version 1.19.4)") and count as two errors.
- Reports contain aggregates, label names and normalized error strings only; `git status` shows no `data/`.

## Open questions / next steps

- **Decision needed:** count template auto-labels that a maintainer left in place after engaging (bug 132→373, enhancement 103→337, question 96→274)? Strict rule kept until decided.
- Label truth covers 39% of issues; the backtest should evaluate on issues that have truth and report coverage separately, or treat "no triage label in 7 days" as its own outcome.
- Exact error matching is weak for duplicates (0/48 on specific errors). Duplicate retrieval needs text similarity; error strings are one feature, plus fuzzy/prefix error matching for near misses.
- Body edits after creation leak into parsing (REST has only the current body). Measure how often bodies were edited (`updated_at` vs comments?) or accept and document.
- Parser gaps: old IPython traceback format, 1-heading template use, docs-PDF links vs repro PDFs, pip/build `ERROR:` lines (relevant for `building`).
- Duplicate eval set: resolve the 16 flagged duplicates with no known original by hand?
- Commit-based fixes: 318 issues are referenced from commits (~320 GET calls to fetch messages).
- Incremental runs (`--since auto`) not yet exercised on real new data.
- Which local embedding model? Embed `clean_text`.
- Budget tracking: where to log LLM spend per call.
