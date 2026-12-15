# triagist: project log

Living document. Updated after every task, before committing.

## Overview

Triagist is a GitHub issue-triage bot. For each new issue on a target repo it produces a maintainer-facing "first pass":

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
| 2026-12-10 | Docker Postgres published on host port **5433** (not 5432) | A pre-existing local Postgres already listens on localhost:5432 and intercepted connections ("role Triagist does not exist"). Moving the container avoids touching the user's existing install. |
| 2026-12-10 | Remote `origin` = github.com/tpotla-hub/firstpass; local history built on top of its `main` (MIT LICENSE) | Keep the existing GitHub history; no conflicts since GitHub only had LICENSE. |
| 2026-12-10 | Flat package layout (`triagist/`), pytest in a uv `dev` dependency group | Layout as specified; keeps test tooling out of runtime deps. |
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
| 2026-12-10 | **Label alias map** (`triagist/labels.py`): `documentation bug`→`documentation issue`, `documentation`→`documentation issue`, `Announcement`→`announcement`, `has test`→`Has a test`, `v1.7`→dropped | The first three are GitHub renames: 100% of their issues now carry the new name with no labeled event for it (`infer_aliases` reproduces this automatically). `has test`/`Has a test` are two live labels with one meaning; the newer name wins. `v1.7` was a 2015 version label with no successor. |
| 2026-12-10 | **TRIAGE vs LIFECYCLE split** (`triagist/label_classes.toml`). TRIAGE (12): bug, upstream bug, not a bug, enhancement, enhancement-upstream, question, documentation issue, building, security, announcement, invalid, junk mail. LIFECYCLE (10): example required, Waiting for information, fix developed, Fixed in next release, Has a test, Works in rebased, resolved, postpone, wontfix, duplicate | TRIAGE = what the issue is (knowable from the report); LIFECYCLE = where it is in its life (depends on later events). `not a bug` and `invalid` are judgments about the report, so TRIAGE. `example required`/`Waiting for information` are LIFECYCLE but feed the missing-info check later. Build fails on any unclassified label. |
| 2026-12-10 | **Label truth rule**: TRIAGE labels (after aliasing) added by a maintainer within 7 days of creation and still present at creation+7d (net state) → `label_truth` | "Added within 7 days" taken as net state so corrections (`bug` → `not a bug` on day 2) are not truth. Maintainer = derived `maintainers` table (label events carry no association). Median add delay for the 7 predictable labels is ≤0.7 days; 86–100% of adds happen within 7 days. |
| 2026-12-10 | ~~Template auto-labels are NOT truth (pending)~~ superseded below by the loose rule | Kept for history. |
| 2026-12-10 | Issue template history fetched from git (commits touching `.github/ISSUE_TEMPLATE`, blobs deduplicated; `issue_templates`) | ~400 issues (2019–2023) use an old Markdown template that no longer exists. 7 distinct structures; when headings tie, the version live at issue creation wins. Cost: ~160 GET calls. |
| 2026-12-10 | Parser reads current title+body only; `parse_version` stored per row | Comments are excluded (no leakage). REST only returns the current body, so author edits after creation do leak; we cannot see the original body without GraphQL `userContentEdits`. |
| 2026-12-10 | Error normalization: drop module prefix and MuPDF `code=N:`; lowercase; quoted paths/filenames → `<file>`; other quoted text kept unquoted; addresses → `<addr>`; `N 0 R` → `<obj>`; numbers → `<n>` | Keeps the substance (e.g. attribute names in AttributeError) and removes report-specific details. Crashes (segfault, 0xC0000005/0xC0000409, Fatal Python error) collapse to one `Crash: segmentation fault` string. |
| 2026-12-10 | **Label truth rule v2 = `loose` (default)**: v1 (`strict`) plus template auto-labels (applied by the reporter ≤60 s after creation) that were still on the issue at day 7, if a maintainer commented within the 7-day window | Owner decision after Prompt 3. The comment must fall inside the window so truth at day 7 uses only day-7 knowledge. Loose ⊇ strict: `label_truth` stores loose rows with `source` (`maintainer` / `template_confirmed`); strict = `source='maintainer'`. Both rules stay runnable (`run_backtest.py --rule strict`). Coverage: loose 1,634 issues (64.1%), strict 1,004 (39.4%). |
| 2026-12-10 | **Rule versions recorded**: v1 strict (Prompt 3): maintainer-added TRIAGE labels, net state at creation + 7 d. v2 loose (Prompt 4): v1 + confirmed template auto-labels | So results can always be tied to the truth definition they used (`config.rule` in each results JSON). |
| 2026-12-10 | **Body edits accepted as a known limitation** | REST returns only the current title/body; edits after creation leak into parsing, embeddings and the backtest. Documented in README "Limitations". No fix now (would need GraphQL `userContentEdits`). |
| 2026-12-10 | Embedding model `BAAI/bge-small-en-v1.5` (384-d, 33M params, 512 tokens), local on Apple MPS, no instruction prefix | Strongest English embedder under ~50M params; alternatives (all-MiniLM-L6-v2: weaker, 256 tokens; gte-small: similar; e5-small-v2: needs prefixes; nomic-embed-text-v1.5: 8k context but 4× larger and remote code) were not clearly better. Issue-to-issue search is symmetric, so no query prefix. 2,549 issues in 109 s; 9% truncated at 512 tokens. |
| 2026-12-10 | Embed `clean_text` (which already starts with the title) | "title + clean_text" without repeating the title. |
| 2026-12-10 | Keyword search = BM25 computed in SQL over the `tsvector` (title weight 3, errors 2, body 1; k1=1.2, b=0.75; up to 64 rarest query terms), not `ts_rank` | `ts_rank` has no IDF, so common words ("pdf", "page") dominate. Document frequencies and average length are computed over the issues eligible at `as_of`, so even corpus statistics do not see the future. |
| 2026-12-10 | Hybrid = reciprocal rank fusion (k=60) over vector and keyword top-100 | Standard, parameter-light; no score calibration needed. |
| 2026-12-10 | **Leakage rule lives inside `retrieve.search`**: candidates `created_at < as_of` (strict), query excluded, candidate facts (labels, open/closed, duplicate links, fixing PRs, releases) replayed from timestamped events as of `as_of`; a duplicate's original is known only once the comment naming it exists; a final assertion raises on any violation | Callers cannot get it wrong. Tested with a synthetic corpus whose future issue is an exact copy of the query (`tests/test_retrieve.py`). |
| 2026-12-10 | Backtests use exact vector scan; live search uses HNSW with `hnsw.iterative_scan = strict_order` | Deterministic results for evaluation. Checked: HNSW top-10 identical to exact on 30/30 random queries. |
| 2026-12-10 | Backtest windows: test = issues created in [snapshot − 365 d, snapshot − 7 d) with ≥1 predictable truth label; validation = the 365 days before (threshold tuning only); seed 42 | Last 7 days excluded because their truth is not final. Labels evaluated only on issues that have truth; coverage reported separately. |
| 2026-12-10 | kNN: similarity-weighted vote of neighbours' TRIAGE labels as of the query's creation; unlabeled neighbours do not vote; threshold tuned on validation macro F1 (0.10–0.90) | Leak-free tuning. Added kNN-vector and kNN-keyword variants next to the requested kNN-hybrid (same cost, shows what each retriever contributes). |
| 2026-12-10 | Duplicate eval: all known pairs where the original was created before the duplicate (43 of 48), not only the 12-month window | Only 48 pairs exist; 5 point from an older issue to a newer canonical one and cannot be retrieved at creation time. |
| 2026-12-11 | `.claude/` untracked and git-ignored (file kept locally) | Local tool settings, not project code. Attribution stays off via the local `.claude/settings.json`; the no-co-author rule is also in `CLAUDE.md`. |
| 2026-12-11 | **Rolling-origin label eval** replaces the 12-month window: every issue with truth created in [2019-01-01, snapshot − 7 d) is a test case, predicted from data before its `created_at`; pre-2019 truth issues (52) are warm-up only. Scored predictors get a threshold per calendar year, tuned on issues whose truth was final before Jan 1 of that year (macro F1, ties → lower threshold). Slices: all / recent (last 365 d) / post_cutoff (≥ 2026-07-01) | n grows from 84 to 1,558 (loose) / 928 (strict); per-year re-tuning keeps tuning leak-free. |
| 2026-12-11 | LLM model `claude-haiku-5-5`, prices in `config.LLM_PRICES` (≤100K-token prompts: $0.10 in, $0.125 5-min cache write, $0.01 cache read, $0.50 out per MTok; long-prompt tier above 100K), from Anthropic's models/pricing docs on 2026-12-10 | Cheapest current Claude model; prices are looked up, not guessed. |
| 2026-12-11 | One gateway `triagist/llm.py`: disk cache keyed by sha256 of the full request (model + system + user + schema + params) in `data/llm_cache/`; every API attempt logged to `llm_calls` (tokens, cost, latency, ok/error); **hard budget** `LLM_BUDGET_USD` (default 3.00) checked before each call against recorded spend + in-flight reservations + this call's worst case (estimated input × 1.5 at the higher of input/cache-write price + max_tokens output) | A call that could overshoot is refused before it is sent; concurrent workers cannot race past the budget. |
| 2026-12-11 | Structured output via `output_config.format` json_schema + pydantic validation; one retry on invalid JSON or max_tokens; invalid output is billed and logged but never cached. Effort `low`, adaptive thinking left at the model default; no sampling params (rejected by the model) | Valid JSON by construction; the retry covers truncation. |
| 2026-12-11 | Fixed system prompt (label descriptions / duplicate rules) sent as a cached system block (`cache_control: ephemeral`) | Labels prompt ≈ 930 tokens, above the 512-token cache minimum; dry run projects $0.73 with caching vs $0.87 without. |
| 2026-12-11 | Prompts hide issue numbers (neighbours S1.., candidates C1..) | The model may have seen pre-July-2026 PyMuPDF issues in training; numbers would invite recall instead of reasoning. Post-cutoff slice (n=54) is the only memorization-free comparison. |
| 2026-12-11 | LLM label scores are evaluated under both truth rules from one set of calls | Prompts do not depend on the truth rule, so strict needs no extra calls. |
| 2026-12-11 | Label metrics also reported with `upstream bug` merged into `bug` (truth and predictions; score = max of the two; thresholds re-tuned on the merged view); stored as `merged` in each predictor's results | Owner request: the two are often a post-investigation judgment; shows how much error is only that confusion. |
| 2026-12-11 | Duplicate recall reported against all known duplicates (43) and against those whose original is in the hybrid top 5 (23) | Separates retrieval misses from rerank misses. |
| 2026-12-11 | High-confidence (same_root_cause ≥ 0.8) LLM "false alarms" written to `docs/possible_unlabeled_dups.md` for manual review: issue/candidate numbers, dates and the model's one-line reason only | Some may be real duplicates nobody labelled; no raw issue text committed. |
| 2026-12-11 | Missing-info truth = maintainer's first comment asks for the field (prose only: code blocks, inline code, quotes and email-quoted threads stripped) or a maintainer adds `example required` within 7 days; population = issues 2019+ with a maintainer comment within 30 days, feature-request template excluded | As specified; stripping code avoids counting maintainer sample code (`print(fitz.__doc__)`) as an ask. |
| 2026-12-11 | Sample-file rule = no PDF attached AND the text refers to a specific file ("this PDF", "my document") | Best of five rules tried (precision 0.28 vs 0.17–0.20); maintainers ask for the file, not for code. |
| 2026-12-11 | Fixed-in truth = a maintainer comment (30 days) naming a release *published before the issue* ("fixed in", "does not occur with", "upgrade to", release link), or a generic "upgrade to the latest"; sentences about next/future releases skipped | "Fixed in 1.24.10" usually announces the fix for this issue, which is not what the suggestion predicts. |
| 2026-12-11 | Fixed-in rule = most similar of the hybrid top 5 (as of creation) whose fix release is newer than the reporter's version; variant without a known version also reported | Leak-free via `facts_as_of` (only releases published before the issue). |
| 2026-12-11 | **Policy** (`triagist/policy.py`): labels need precision ≥ 0.6 and ≥ 10 correct at their threshold, tuned on issues before snapshot − 365 d and checked on the last year; `upstream bug` folded into `bug`; at most one issue-type label; missing-info fields need precision ≥ 0.25 and a bug-like report; fixed-in needs ≥ 0.6; duplicates never; nothing passes → no comment | Unmerged labels gave held-out precision 0.47 (`bug` drift: 0.29); merged 0.66, one-type 0.68. The 0.25 bar for asks is my choice (the request said "include missing-info asks"): field asks with precision ≈ 0 would put five requests on almost every issue. |
| 2026-12-11 | Per-issue LLM label scores stored in `results/llm_labels_*.json` (`scores`: numbers only) | Needed to tune policy thresholds on a time split. |
| 2026-12-11 | **Composer**: the model returns a greeting + one sentence per plan item (L/A/F ids); each sentence validated against its own item's issue numbers, versions and links; questions only in ask items and each ask must name its field; no maintainer/follow-up talk or "label applied" claims; code assembles and adds a fixed footer; invalid twice → post nothing | The free-text version passed a whole-comment fact check but invented asks and claimed actions. |
| 2026-12-11 | `docs/sample_replies.md` shows the maintainer's reply as a link plus derived facts (asked fields, labels added, outcome); the quoted text goes to `data/sample_replies_full.md` (git-ignored) | Standing rule: no raw issue text in git. |
| 2026-12-11 | Duplicate rerank prompt v2: per-candidate 0–1 probability that "a maintainer would close one pointing to the other" (looser than same root cause), replacing the 3-way verdict | v1 rated 16 of 23 reachable originals only `related`; the categorical output also gave no usable score. |
| 2026-12-11 | Duplicate thresholds chosen by leave-one-out over all 86 queries (5-fold stratified as a check), maximising F1 on the training folds (ties → higher precision, then higher threshold); report pooled held-out metrics, in-sample curve only for reference | 43 pairs is too few for a separate tuning split; v1 reported the in-sample best. |
| 2026-12-11 | Blend score = w·LLM probability + (1−w)·(6 − hybrid rank)/5, w ∈ {0.25, 0.5, 0.75} chosen inside each fold | Cheap combination with retrieval rank, as requested. |
| 2026-12-11 | **Silent-by-default duplicate policy**: suggest duplicates only if held-out precision at the real duplicate rate (2.6%; issues/month from the last 12 months) is ≥ 0.5. Also report a conservative estimate (95% Wilson upper bound on the false-alarm rate) | A wrong "duplicate of #N" costs reporter and maintainer time; most suggestions must be right. Current result: 0.02 → silent. |
| 2026-12-11 | Review list `docs/possible_unlabeled_dups.md` is cumulative: rows from earlier runs and hand-filled verdicts are kept on regenerate | So a prompt change does not drop pairs awaiting review. |
| 2026-12-11 | Duplicate rerank eval: the 43 testable duplicates + 43 random non-duplicate issues (no duplicate link, label or state_reason) as negatives; a flag counts only if it points at the known original; precision also re-weighted to the real duplicate base rate; best threshold chosen on the same set (disclosed as optimistic) | Precision needs negatives; the 50/50 mix overstates precision, so the base-rate version is reported too. |
- Shadow mode predicts as of `created_at`, not poll time, so live numbers are comparable to the backtest and later comments can't leak in.
- Shadow labels are only scored on issues where a maintainer set a predictable TRIAGE label (as in the backtest). Issues with no type label count as "unscored", not as false positives. Non-predictable labels (`junk mail`, `wontfix`) are shown but not used as truth.
- The daily cap counts only `shadow_*` purposes; eval/backfill spend on the same day doesn't block shadow mode. The prefix is not part of the cache key, so cached answers are reused.
- `shadow_predictions.cost_usd` = billed cost when the prediction was first computed (cache hits are free afterwards).
- The GitHub App is the only code that writes to GitHub, and only issue comments on allowlisted `suggest` repos. PyMuPDF stays read-only (blocked in config and in the write client).
- The knowledge base is a single repo (`KB_REPO` must equal `TARGET_REPO`); for the sandbox it is PyMuPDF's history and cited issues are written `pymupdf/PyMuPDF#N` so GitHub links them correctly.
- The app has its own daily cap (`app_*`) so it can't starve shadow mode, and vice versa.
- One comment per issue, ever: a claim that survives crashes beats retrying (a missed comment is cheaper than a duplicate).

## Step log

### 2026-12-10 — Prompt 1: setup

**Built**
- Git repo (`main`), `.gitignore` (ignores `.env`, Python artifacts, `.venv`, `data/`, `.claude/settings.local.json`).
- `.claude/settings.json` disabling Claude attribution on commits and PRs.
- `pyproject.toml` (uv, Python ≥3.11) with deps: psycopg[binary], pgvector, httpx, python-dotenv, pydantic; pytest (dev group). `uv.lock` committed.
- `triagist/config.py`: pydantic `Settings` loaded from `.env` (GITHUB_TOKEN, DATABASE_URL, TARGET_REPO, default `pymupdf/PyMuPDF`, validated as `owner/name`). Real env vars override `.env`.
- `triagist/db.py`: `connect()` (registers pgvector adapter) and idempotent `init_db()` (`CREATE EXTENSION IF NOT EXISTS vector`). No tables yet.
- `docker/docker-compose.yml`: `pgvector/pgvector:pg16`, named volume `pgdata`, host port 5433 → container 5432, healthcheck.
- `scripts/check_setup.py`: PASS/FAIL for .env, Postgres, pgvector, GitHub token (`GET /rate_limit`, prints remaining quota).
- `tests/test_config.py`: 4 tests on config loading with a fake env file.
- `README.md`, this log.

**Verified**
- `uv sync` resolved on Python 3.11.14; `uv run pytest` → 4 passed.
- `check_setup.py` without `.env` → clean FAIL message, exit code 1.
- `docker compose up -d` → container `firstpass-db` healthy (OrbStack).
- First `check_setup.py` run: Postgres FAIL ("role Triagist does not exist") because a local Postgres (PID 912) owns localhost:5432. Fixed by publishing the container on 5433 and updating `DATABASE_URL` in `.env.example` and `.env`.
- Second run: all 4 PASS: .env loads; Postgres 16.16; pgvector 1.0.0 (test distance query OK); GitHub token authenticated, core quota 5000/5000.

### 2026-12-10 — Prompt 2: fetch PyMuPDF history

**Built**
- `triagist/schema.sql` (applied idempotently by `init_db()`): `issues`, `pull_requests`, `comments`, `labels`, `issue_labels` (current snapshot), `label_events`, `timeline_events`, `duplicate_links` (+ `target_evidence`), `issue_fixes`, `releases`, `issue_releases`, `maintainers`, `repo_docs`.
- `triagist/github_fetch.py`: GET-only `GitHubClient` (core/search rate-limit buckets, sleep until reset below a 300-call reserve, retry with backoff on 5xx, 403/429 secondary limits and network errors; 404 → None). Cached, resumable pagination (each page file stores its `next` URL; atomic writes). Timelines refetched only when the issue's `updated_at` changed. Docs via the contents API.
- `scripts/fetch_history.py`: prints a call estimate first (`--estimate-only` to stop there), then fetches issues+PRs, pulls, comments, labels, releases, docs, timelines; `--since <ts>|auto` for incremental pulls; `--load-only` to rebuild the DB from cache.
- `triagist/load.py`: cache → Postgres (NUL bytes stripped) + derivations in one transaction.
- `triagist/derive.py` (pure functions): `extract_duplicate_refs`, `extract_fix_refs`, `extract_issue_mentions`, `extract_release_fixed`, `parse_changes_txt`, `compute_maintainers`, `resolve_label_target`, `derive_duplicate_links`, `derive_issue_fixes`, `derive_issue_releases`.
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
- `triagist/labels.py` (`LABEL_ALIASES`, `canonical`, `load_label_classes`, `infer_aliases`, `labels_at_triage`), `triagist/label_classes.toml`.
- `scripts/build_label_truth.py` → tables `label_truth`, `label_truth_summary`; `docs/label_truth_report.md`.
- Template history: `Fetcher.fetch_template_history()` (step 5 of `fetch_history.py`), table `issue_templates` (77 blobs → 7 distinct structures).
- `triagist/parse.py` (`parse_issue` + extractors: errors/normalization, traceback signature incl. IPython format, versions incl. form fields and old-template config bullets, code blocks, attachments, template match + section status, clean_text), `scripts/parse_issues.py` → `parsed_issues` (2,549 rows in ~2 s, parse_version 5), `scripts/parse_report.py` → `docs/parse_report.md`.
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

### 2026-12-10 — Prompt 4: retrieval and leak-free backtest

**Built**
- Label truth v2: `labels_at_triage(rule="loose"|"strict")`, `is_auto_label`, `labels_as_of` in `triagist/labels.py`; `label_truth.source`; `label_truth_stats` (per label × rule) replaces `label_truth_summary`; `build_label_truth.py` reports both rules.
- `triagist/embed.py`, `scripts/embed_issues.py`: `issue_embeddings` (vector(384) + HNSW cosine index, `fts` tsvector + GIN, model, parse_version, truncated flag). Dependency: `sentence-transformers` (torch 2.15, local).
- `triagist/retrieve.py`: `search(conn, issue, k, as_of, mode=vector|keyword|hybrid|error)`, `query_for_text` for new issues, `facts_as_of`, `state_as_of`, `rrf`.
- `triagist/backtest.py` + `scripts/run_backtest.py`: predictors template-only, majority-class, kNN (hybrid/vector/keyword); duplicate recall@k/MRR for vector/keyword/hybrid/exact-error; `results/backtest_{loose,strict}.json`; `docs/results.md` (hand-written notes block preserved on regenerate).
- README: pipeline steps, Limitations section (current-text-only, small duplicate key, truncation).

**Results** (details and caveats in `docs/results.md`)
- Labels, loose rule, n=84 test issues (of 170 in the window): macro F1 template-only 0.09, majority 0.05, **kNN-hybrid 0.30**, kNN-vector 0.29, kNN-keyword 0.28 (threshold 0.15 from 161 validation issues). Strict rule, n=75: kNN-hybrid 0.28. Best label: `upstream bug` F1 0.67 (29). Supports for `question` (1), `invalid` (2), `documentation issue` (4) are too small to measure.
- Duplicates, n=43 testable pairs: hybrid recall@1 0.33 (14), @5 0.53 (23), @10 0.58 (25), @20 0.65 (28), MRR 0.42; vector MRR 0.37; keyword 0.39; exact error 5/43 at any k.

**Verified**
- `uv run pytest` → 102 passed, 0 skipped. Leakage tests (`tests/test_retrieve.py`, against a throwaway schema in the local Postgres): future issue that is an exact clone of the query is never returned (all 4 modes); query itself and an issue created exactly at `as_of` excluded; future label swap, future fix PR/release, and a duplicate original named only in a later comment are all hidden; the same facts appear once `as_of` passes them (the test checks itself).
- Found and fixed while testing: (1) a duplicate signal known before `as_of` was dropped entirely when its original was named later (now: `is_duplicate` true, original hidden); (2) `test_config` leaked fake `DATABASE_URL` from `load_dotenv` into later tests, which silently skipped the leakage tests in the full suite (now restored; 0 skips).
- Backtest leakage assertion (in `search`) never fired across ~1,000 queries. HNSW vs exact: identical top-10 on 30/30 queries.
- Cost: $0 (local model, local Postgres). Results JSON contain numbers, label names and issue numbers only.

### 2026-12-11 — Rolling-origin eval and LLM gateway

**Built**
- `triagist/backtest.py`: rolling-origin label eval (per-year thresholds, threshold curve, slices all/recent/post_cutoff), duplicate-rerank metrics (`dup_flag_metrics`, negatives sampler, base rate), similarity-threshold baseline.
- `triagist/llm.py`: budgeted, cached, logged LLM gateway with dry-run cost projection; `llm_calls` table in `schema.sql`; `LLM_MODEL`/`LLM_BUDGET_USD` settings in `config.py`; `ANTHROPIC_API_KEY` in `.env.example`; dependency `anthropic`.
- `triagist/llm_tasks.py`: label-classifier and duplicate-rerank prompts, JSON schemas and pydantic output models.
- `scripts/run_llm.py`: `--dry-run`, `--pilot N`, `--sample N` (stratified by year), `--tasks`, `--workers`; writes `results/llm_labels_{loose,strict}.json`, `results/llm_duplicates.json`.
- `scripts/run_backtest.py`: `docs/results.md` generator now merges baseline and LLM results (slice tables, per-label P/R/F1, threshold curves, duplicate rerank, cost/latency).
- `tests/test_llm.py` (8 tests, fake client, throwaway schema): cost math, cache hit, retry, no caching of invalid output, hard budget, dry run.

**Results**
- Labels, loose rule, n=1,558 (2019+): macro F1 kNN-hybrid **0.35** (recent n=84: 0.34; post-cutoff n=54: 0.36), kNN-keyword 0.35, kNN-vector 0.33, template-only 0.32 (recent 0.09), majority 0.14. Strict rule, n=928: kNN 0.27–0.28, template-only 0.00.
- LLM dry run (full eval: 1,610 label prompts incl. warm-up, 86 duplicate prompts): projected **$0.73** ($0.87 without prompt caching), worst case $2.75, budget $3.00.

**Verified**
- `uv run pytest` → 110 passed. `public.llm_calls` empty after tests.
- LLM spend so far: **$0.00** (no API calls made; `ANTHROPIC_API_KEY` not yet in `.env`).

### 2026-12-11 — LLM labels and duplicate rerank: pilot and full run

**Pilot** (20 label issues + 6 duplicate queries): projected $0.0121, actual **$0.0123**. All 26 outputs valid JSON, no retries. Real system-prompt size ~1,370 tokens (estimate 934); output tokens lower than estimated (labels ~300 vs 400, dups ~470 vs 700), so the errors roughly cancelled.

**Full run**: 1,670 new calls (1,610 label prompts incl. 52 warm-up, 86 duplicate prompts; pilot reused from cache), 0 errors, 450 s with 8 workers, **$0.6721**. Total recorded LLM spend **$0.6843** of $3.00. The script crashed after the calls while writing `docs/results.md` (the report generator had been changed mid-run); re-run from cache for $0.

**Built**
- `backtest.py`: `merged_data` / `merged_scores` (`upstream bug` → `bug`), `evaluate_scores(..., merged=True)`; duplicate `n_reachable` / `recall_reachable`.
- `run_llm.py`: `docs/possible_unlabeled_dups.md` review list (≥ 0.8 same_root_cause outside the answer key).
- `run_backtest.py`: merged-view table, recall columns for all known and reachable duplicates.
- Baselines re-run ($0) for the merged view. Test added (111 total).
- README: LLM setup and `run_llm.py` commands; `docs/results.md` notes rewritten.

**Results** (loose rule unless noted; details in `docs/results.md`)
- Labels macro F1, n=1,558: **LLM 0.48** vs kNN-hybrid 0.35, template-only 0.32, majority 0.14. Recent (n=84): 0.54 vs 0.34. Post-cutoff (n=54): **0.46 vs 0.36**. Strict (n=928): 0.43 vs 0.27.
- Merged `bug`/`upstream bug`: LLM 0.50, kNN-hybrid 0.36; merged `bug` F1 0.68 vs 0.57.
- Duplicates: LLM best threshold 0.6 → precision 0.31 (4/13), recall 4/43 (4/23 reachable), 5/43 false alarms. Similarity top-1 ≥ 0.80: 14/57, recall 14/43 (14/23), 19 false alarms. LLM rates 16 of 23 reachable originals only `related`; it ranks the original first in 15/23.
- Cost: $0.00040 per issue (labels, 2.1 s mean), $0.00051 (dups, 2.7 s).
- Review list: 5 pairs (3 on random "non-duplicates", 2 alternative originals).

### 2026-12-11 — Duplicate rerank v2: probabilities, cross-validated thresholds, silent policy

**Built**
- `llm_tasks.py`: duplicate prompt v2 (probability + reason per candidate; purpose `dup_prob`).
- `backtest.py`: scorers `llm_best` / `blend_best` / `cosine_best`, `cv_dup` (LOO and k-fold, threshold and blend weight fit on training folds), `issues_per_month`, `duplicate_policy` (point + conservative); generic `_dup_metrics`.
- `run_llm.py` / `run_backtest.py`: new duplicate tables (held-out metrics, 5-fold check, policy table, decision line), cumulative review list.
- Tests: 114 (CV does not use the held-out query, policy arithmetic, probability validation).

**Run**: dry run projected $0.0437; actual **$0.0394** (86 calls, 0 errors, 25 s). Total LLM spend **$0.7237** of $3.00.

**Results** (held-out, LOO)
- LLM probability: precision 0.38 (14/37), recall 14/43 (14/23 reachable), 17/43 false alarms; threshold 0.35 on every fold. 5-fold: P 0.32, R 0.33.
- Blend: 0.27 (11/41), 11/43, 22 false alarms (w 0.75 chosen in most folds). Cosine top-1 ≥ 0.80: 0.25 (14/57), 14/43, 19 false alarms.
- LLM ranks the original first in 20/23 reachable (v1: 15). Policy: ~6 suggestions/month, ~0.1 right, precision at real rate 0.02 → **silent**.

### 2026-12-11 — Missing-info and fixed-in analyzers, policy layer, reply composer

**Built**
- `triagist/analyzers.py`: `predict_missing`, `needs_file`, `asked_fields` (truth), `fixed_truth`, `suggest_fixed`, `vkey`; `scripts/run_analyzers.py` → `results/analyzers.json` ($0).
- `triagist/policy.py`: `build_config` (per-label thresholds on a time split, merged bug labels, component switches from backtest precision), `decide` → `Plan`.
- `triagist/llm_tasks.py`: per-item composer prompt, `ComposeOutput` validation and assembly, `FOOTER`.
- `scripts/compose_replies.py`: policy config (`results/policy.json`), held-out policy simulation, 30 recent issues → `results/replies.json`, `docs/sample_replies.md`, `data/sample_replies_full.md`.
- `run_backtest.write_doc`: missing-info, fixed-in, policy and composer sections; cost rows for the replies.
- Tests: 129 (`tests/test_analyzers.py`: truth patterns, release-before-issue rule, policy merging and silence, composer rejects invented issues/versions/asks/actions).

**Runs**: analyzers $0 (~4 min). Composer dry run $0.0142 projected; three composer passes while fixing the prompt (free text → footer fix → per-item); total LLM spend now **$0.7386**.

**Results**
- Missing info (n=2,030 bug reports): sample file P 0.28 R 0.45 (352 asks); version/Python/OS/error P ≤ 0.01 (2–14 asks each).
- Fixed-in (n=2,128; 35 truth): P 0.03 (2/65) with reporter version; 0.01 (7/511) without. Off.
- Policy on 84 held-out recent issues: comments on 79; label suggestions right 53/78 (0.68).
- 30 sample replies: 28 composed, 2 silent, 0 failed validation; ~$0.0001 per composed comment.

### 2026-12-11 — Shadow mode and dashboard

**Built**
- Reply wording: footer is now "<sub>Automated suggestions by Triagist; please ignore if not helpful.</sub>"; the issue type is phrased tentatively ("This may be a bug report"). Sample replies regenerated ($0.0020).
- `triagist/shadow.py` + `scripts/shadow.py`: poller (every 10 min, or `--once`).
  - Lists issues with `since=` + `If-None-Match`/`If-Modified-Since` (304 = no rate-limit cost). Refreshes the timeline of updated issues, then parses and embeds.
  - Predicts each new issue with the full pipeline as of its `created_at`. Stores the plan and draft in `shadow_predictions`; nothing is posted.
- `shadow_outcomes`: first maintainer reply (+ what it asked for), TRIAGE labels within 7 days, labels added, state/close reason.
- `shadow_scores`: scored once a maintainer acts, or after 7 days (provisional until day 7, then final). Same rules as results.md: merged `upstream bug`→`bug`; an ask counts if the first maintainer reply asked for it.
- `triagist/llm.py`: optional daily cap scoped by purpose prefix. Shadow calls are tagged `shadow_*` and capped at $0.05/UTC day; at the cap, prediction stops for that issue (fail closed, retried next run).
- `GitHubClient.get` accepts conditional headers and returns 304s.
- `app/dashboard.py` (Streamlit, light theme): status pills, KPI row, and four tabs: live feed (draft next to maintainer actions with ✓/✗ per suggestion), shadow vs backtest, backtest tables from `results/*.json`, and cost (budget and daily-cap bars, spend by day and purpose).
- README: how to run shadow mode locally, with the shadow, backtest and cost screenshots. Screenshots in `docs/img/` (tabs without issue text only; the live-feed screenshot has issue titles and stays in `data/img/`).
- Tests: 134 (`tests/test_shadow.py`: scoring windows, label truth rules, summary, poller with ETag/304 against a fake GET-only client).

**First run** (backfill 14 days): 11 issues predicted, 9 with a draft, 2 silent. Shadow LLM cost $0.0023 (~$0.0006/issue). 2 GitHub calls per poll; re-polls return 304.

**Running shadow numbers** (10 scored, 4 final; very small): label precision 1/2, ask precision 1/4 (backtest 0.28), comments on 9/10 (backtest 79/84). Only 3/10 issues got a type label from a maintainer within the window.

### 2026-12-13 — GitHub App (triagist-bot)

**Built**
- `triagist/app/`:
  - `server.py`: FastAPI, `POST /webhook` and `GET /healthz`, run with `uvicorn --factory`.
  - `handler.py`: the safety rails.
  - `pipeline.py`: the shadow pipeline for issues that are not in the knowledge-base DB.
  - `github_app.py`: App JWT, installation tokens, comment client.
  - `config.py`: settings from `.env`.
  - `check.py`: setup checker that prints no secrets.
- Rails:
  - HMAC-SHA256 signature check (401 otherwise); the server refuses to start without a secret.
  - `ALLOWED_REPOS` allowlist, checked before anything runs; pymupdf/PyMuPDF can never be allowlisted (config error).
  - Per-repo `REPO_MODES` (default `shadow`: store only, no GitHub call).
  - No double comment: delivery-id dedupe, a DB claim per (repo, issue) before the pipeline, and an existing-comment check (bot login or hidden `<!-- firstpass -->` marker) right before posting.
  - Bot-opened issues and PRs are skipped. Errors and the LLM cap fail closed and are never retried.
- Least privilege:
  - Installation tokens are minted per event, scoped to one repo and `issues: write`.
  - The only write call is "create issue comment", and it refuses non-allowlisted or non-suggest repos itself. A test checks that the app code contains no PATCH/PUT/DELETE, labels, lock or assignee paths.
- LLM: purposes `app_*`, own $0.05/day cap (`APP_DAILY_CAP_USD`), separate from shadow's.
- `llm_tasks.label_request_for`: label prompt from an issue dict. `label_request` now delegates to it; label prompt cache keys checked identical before/after for 3 shadow issues, so shadow mode is unchanged.
- `app_deliveries` and `app_issues` tables. Installed-repo issues are kept out of `issues` (the knowledge base), so issue numbers can't collide.
- `scripts/run_app.sh` (Postgres, config check, smee.io forwarding, server); README section; `.env.example`; `*.pem` git-ignored; CLAUDE.md rule for the app's single write path.
- Tests: 153 (`tests/test_app.py`, 19: signature, allowlist, protected repo, write guard, no double comment, redelivery, existing comment, bots/PRs, error fail-closed, shadow/suggest/silent modes, ref qualifying).

**Live test** on tpotla-hub/Triagist-Sandbox (App installed on that repo only; check OK: permissions issues:write + metadata:read, events [issues]):
- #1, a password-protected PDF bug: "This may be expected behaviour rather than a bug" (3 similar PyMuPDF issues) + sample-file request. The `not a bug` call is debatable.
- #2, WebP output feature request: "This may be a feature request" (1 similar).
- #3, a page-range text question: "This may be a usage question" (2 similar).
- Exactly one bot comment per issue, no labels, issues still open. Cost $0.0016 for the 3 (+$0.0007 smoke test).

### 2026-12-13 — Stricter bar for "not a bug"

**Why**: sandbox #1 (crash opening a password-protected PDF, a real bug) got "This may be expected behaviour rather than a bug". `not a bug` passed the policy at 0.55 with tuning precision 0.62 (130/209), right at the 0.6 bar, and was right 2/4 on held-out issues.

**Change** (`triagist/policy.py`): labels that dismiss a report (`DISMISSIVE` = not a bug, invalid) need tuning precision >= 0.8 **and** a 90% Wilson lower bound >= 0.6 (plus >= 10 correct); otherwise they are never suggested. Chosen on the tuning issues only; the held-out set is only reported. Tuning table for `not a bug`: 0.55 → 0.62, 0.60 → 0.65, **0.65 → 0.83 (38/46, lower bound 0.72)**, 0.75 → 0.84 (21/25). `invalid` never reaches it (already off).

**Before → after** (held out = 84 issues from the last 12 months):

| Label | Threshold | Tuning precision | Held-out right/suggested |
|---|---|---|---|
| bug | 0.40 → 0.40 | 0.62 → 0.62 | 38/59 → 38/59 |
| documentation issue | 0.85 → 0.85 | 0.65 → 0.65 | 2/2 → 2/2 |
| enhancement | 0.30 → 0.30 | 0.61 → 0.61 | 14/20 → 14/20 |
| invalid | off → off | – | – |
| not a bug | 0.55 → **0.65** | 0.62 → **0.83** | 2/4 → 0/0 |
| question | 0.55 → 0.55 | 0.62 → 0.62 | 1/1 → 1/1 |
| **all** | | | 53/78 (0.68) → 51/75 (0.68); comments on 79 → 77 of 84 |

No recent issue scores >= 0.65 for `not a bug` (3% of tuning issues do), so in practice it is rarely said now. Re-run cost $0.0039 (sample replies regenerated). Tests: 155 (stricter-bar rule, threshold selection, and the sandbox #1 scores against the shipped `results/policy.json`).

### 2026-12-13 — Sandbox re-test and README demo

**Re-test**: sandbox [#4](https://github.com/tpotla-hub/Triagist-Sandbox/issues/4) (encrypted PDF crash, like #1), with the stricter `not a bug` policy loaded (app restarted: the pipeline caches policy.json at the first event):
- exactly one bot comment, asking for a sample file;
- no "expected behaviour", no `not a bug`; no issue type suggested;
- scores: not a bug 0.45, upstream bug 0.35, bug 0.2.

`not a bug` scored below even the old 0.55 threshold, so #4 alone doesn't exercise the fix. The fix is covered by the test that replays #1's scores (0.6) against `results/policy.json`.

Sandbox #5–#7 (redaction rects on rotated pages, DocMDP signatures with saveIncr, get_text garbage/hang) were also opened and each got one comment. The bot called #6 (an invalidated signature) a feature request, which is debatable.

**Stopped**: webhook server, smee forwarder, Streamlit dashboard, Postgres container (`docker compose stop`; data volume kept). A separately started `scripts/shadow.py` loop (under caffeinate, not started from this session) was left running.

**README**: new intro (no longer claims it never posts or suggests duplicates) and a "Demo" section: the 4 sandbox issues and the bot's comments, held-out precision 0.68 (51/75), safety rails, maintainer install steps.

### 2026-12-13 — Bring your own keys, install guide, cost

**Audit** (script reads the real `.env` values and prints key names and counts only):
- Checked the working tree and all 15 commits, including commit messages, for: Anthropic key, GitHub token, App ID, webhook secret, private-key path and key body, smee channel. **No matches.**
- Generic patterns (`sk-ant-`, `ghp_`, `github_pat_`, PEM headers, smee channel URLs): none.
- Never committed: `.env`, `data/`, `*.pem`. `.claude/settings.json` was in the first commit (it only holds empty attribution settings) before `.claude/` was untracked.
- `DATABASE_URL` in `.env.example` is the local docker-compose default, not a secret.
- Account references left on purpose: the README demo links and the project log (public sandbox), `pyproject.toml` author name and email, and git commit metadata.
- Removed: the sandbox repo from `.env.example` and from test fixtures (now `example-org/...`).

**Fail at startup**: `AppConfig.problems()` / `require_complete()`; `create_app` refuses to start and lists every problem at once:
- missing `ANTHROPIC_API_KEY`, `DATABASE_URL`, `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY_PATH` or `GITHUB_WEBHOOK_SECRET`;
- non-numeric App ID; key file missing or not a PEM; secret shorter than 16 characters;
- empty `ALLOWED_REPOS`; `.env.example` placeholders left in.

The message never contains secret values. The app no longer needs `GITHUB_TOKEN` (it read TARGET_REPO via `get_settings`). Before, a missing Anthropic key only showed up at the first issue, as a silent pipeline error. `triagist.app.check` uses the same checks.

**`.env.example`**: `<placeholder>` values only, grouped by purpose; a test enforces that.

**README**: "Install on your repo" (own PAT, own Anthropic key, own App with minimal permissions, knowledge base, shadow first, then suggest) and "Cost" (measured from `llm_calls`):
- labels call $0.00050 + composer $0.00014 = $0.00064 per commented issue; measured average $0.00062 over the 7 sandbox issues;
- 4 demo issues $0.0023;
- full evaluation $0.74 (one-time, ~$0.0005 per past issue);
- 30 issues/month (Oct/Nov 2026: 34, 31; 12-month average ~15) → $0.019/month, $0.22/year; hard ceiling $1.50/month from the daily cap.

Tests: 160.

### 2026-12-13 — CLAUDE.md is local only

`CLAUDE.md` (working rules for Claude Code) removed from the repository with `git rm --cached` and added to `.gitignore`; the file stays on the owner's machine and still applies locally. It remains in past commits (dd3ec8a … 8baf771); history not rewritten. It holds no secrets.

### 2026-12-13 — Renamed firstpass → Triagist

**Name check** (anonymous/read-only GETs): `triagist` free on PyPI (`triagist`, `triagist-bot`) and as a GitHub App name (`triagist`, `triagist-bot`); no GitHub repository named `triagist` (two unrelated ones contain it: `khujta-triagista`, 0★; `triagist-mobile-app`, 1★, 2023). A GitHub *account* named `triagist` exists. `triagent` was rejected first: taken on PyPI by a Claude-powered Azure DevOps CLI, and a GitHub App "TriAgent" exists.

**Rename**:
- Package `firstpass/` → `triagist/` (`git mv`); imports, `python -m triagist.app.check`, `uvicorn --factory triagist.app.server:create_app`; pyproject name `triagist`.
- "Triagist" in prose (README, docs, docstrings, dashboard, error messages, CLAUDE.md). Earlier log entries now use the new name too, except the original-remote row.
- Footer: "Automated suggestions by Triagist; please ignore if not helpful."; User-Agents `triagist-bot` / `triagist-readonly-fetcher`; logger `triagist.app`.

**Kept on purpose** (behaviour and local setup unchanged):
- Docker Compose project, container `firstpass-db`, Postgres user/password/database `firstpass`, and so the default `DATABASE_URL`: renaming the Compose project would start an empty volume.
- The real sandbox repo name `tpotla-hub/FirstPass-Sandbox`.
- Hidden comment marker: new comments carry `<!-- triagist -->`; `<!-- firstpass -->` is still recognised (`LEGACY_MARKERS`), so the 7 existing sandbox comments still block a second comment. Test added.

**Behaviour check**:
- Label prompts byte-identical (cache keys for 3 shadow issues unchanged); `results/policy.json` byte-identical; held-out policy unchanged (51/75 = 0.68, comments on 77/84). `PIPELINE_VERSION` unchanged, so shadow predictions still match.
- The composer system prompt names the product, so its cache keys changed. The 30 sample replies were regenerated ($0.0025): all 30 plans identical, 15 replies word-for-word identical, 11 differ only in the greeting, 4 only in the sample-file phrasing; 0 validation failures.
- Tests: 161.

### Step: point at the renamed sandbox repo (2026-12-13)

The owner renamed the sandbox repo `tpotla-hub/FirstPass-Sandbox` to `tpotla-hub/Triagist-Sandbox` (the old name now returns a 301 redirect), the GitHub App to `triagist-bot` and the local folder to `Triagist`.
- README demo links and the two live-test entries in this log now point at `tpotla-hub/Triagist-Sandbox`. The "Kept on purpose" note in the rename step above is left as it was, since it records that step.
- Local setup (not committed): `.venv` rebuilt with `uv sync` for the new folder path; `origin` is `https://github.com/tpotla-hub/Triagist.git`; `.env` `ALLOWED_REPOS` / `REPO_MODES` name `tpotla-hub/Triagist-Sandbox` (suggest mode).

### Step: README rewrite and fresh screenshots (2026-12-15)

No code changes.
- README reordered: what it is (with the sandbox comment), why, how it works, results (backtest, shadow, sandbox), what didn't work, safety rails, one merged setup section, cost, limitations and next steps. The old "Install on your repo", "Setup", "Pull the history", "Shadow mode" and "GitHub App" sections were merged into "Try it yourself".
- Screenshots retaken after `shadow.py --once`: headless Chromium (Playwright 1.65.2, run outside the project env so no dependency was added) at 1440px, toolbar/Deploy menu hidden, blank space trimmed. New `docs/img/sandbox_comment.png` from Triagist-Sandbox #2, cropped to the issue and the bot's comment.
- Shadow numbers in the README as of this step: 14 issues watched, labels right 3/5, sample-file asks 1/5, comments on 12/14, $0.00066 per shadow issue.
- The sandbox comments #1 to #7 were posted before the rename, so their footer still says "firstpass" (editing them is not allowed). The owner opened sandbox #8 (feature request, annotations to JSON) with the App running via `scripts/run_app.sh`; triagist-bot replied "This may be a feature request" citing pymupdf/PyMuPDF#2411, with the Triagist footer. `docs/img/sandbox_comment.png` is taken from #8, and #8 is in the README's sandbox table. App server and smee stopped afterwards.

### Step: read-only public dashboard snapshot (2026-12-15)

A free public version of the dashboard for Streamlit Community Cloud that needs no database, secrets, `.env` or `triagist` package.
- `public_dashboard/triagist_view.py`: the page (CSS, header, four tabs) moved out of `app/dashboard.py` into a module that imports only streamlit and pandas. Both apps call `render(view, live=...)`. `live=False` drops the last-poll, requests-left, last-list-request and LLM-today pills, the "Shadow mode today" metric and the daily-cap bar, and shows maintainer reply dates instead of "N h ago".
- `triagist/dashboard_data.py`: `build_view()` runs the same queries the dashboard ran and returns a plain dict. `app/dashboard.py` is now a thin wrapper (cache ttl 60 s for everything; results/*.json used to be cached 300 s).
- Local dashboard unchanged: before/after text of all four tabs identical except "last poll N min ago"; screenshots differ in 4 pixels by at most 3 levels (antialiasing).
- `triagist/snapshot.py`: explicit field allowlist (`SCHEMA`), `pick()` keeps only listed fields, `violations()` rejects unlisted fields, any key containing "body", and key-like strings or local paths (`sk-`, `ghp_`, `github_pat_`, `gh[osu]_`, `BEGIN ... PRIVATE KEY`, `/Users/`, `/home/`, `.pem`, `.env`) even inside allowed fields. `make_snapshot()` raises instead of writing. Errors, bodies, comments, poll state and today's spend are not on the list.
- `scripts/export_snapshot.py` writes `public_dashboard/data/snapshot.json` (17 issues, 19 cost rows, about 33 KB) with `snapshot_generated_at`.
- `public_dashboard/app.py` + `requirements.txt` (streamlit==1.68.0, pandas==3.1.2). Header: "Read-only snapshot, last updated <date>. Triagist never posts on PyMuPDF." plus a repo link.
- Isolation check: `uv run --no-project --with-requirements ...` from the repo root still layers on top of the project `.venv` and can import `triagist`, so it does not prove isolation. Checked instead by copying `public_dashboard/` to an empty folder and running it with `uv run --isolated` (no triagist, psycopg or dotenv importable) under a Python audit hook while loading all four tabs: the only project files opened were app.py, triagist_view.py and snapshot.json; no `.env`; no connection to 5432/5433 (the only two were Streamlit's own address lookups).
- Tests: `tests/test_snapshot.py` (committed snapshot clean, unlisted fields dropped, key-like strings rejected, body/unknown fields flagged, public files import only streamlit/pandas, requirements pinned). 171 tests.
- README: "Live dashboard" link (placeholder https://triagist.streamlit.app) and a "Refresh the public dashboard" note.

**Decisions:**
- The snapshot commits issue titles and draft replies (owner's explicit request), which goes beyond the "no raw issue text" rule; bodies and comments stay out.
- Older shadow drafts (before the rename) end with the "firstpass" footer. The export swaps it for the current Triagist footer in `snapshot.json` only; the database keeps the drafts as stored (11 still have the old footer).
- Working rule updated (CLAUDE.md, local only): issue titles and Triagist's own drafts may be committed in `public_dashboard/data/snapshot.json`; issue bodies and comments never.

**Open questions:**
- Replace the placeholder URL once the app is deployed (main file `public_dashboard/app.py`).
- Refreshing is manual (export, commit, push). A scheduled job could do it, but it would need Postgres access.

## Open questions / next steps

- Label metrics are noisy: 84 test issues, several labels with <5 examples. Options: widen the test window to 24 months (costs validation data), or report bootstrap confidence intervals.
- kNN predicts a label for every issue at threshold 0.15 (macro precision ~0.2). For the product: show the top label with its score and abstain below a confidence bar; measure precision at fixed coverage instead of F1.
- Half of recent issues get no triage label within 7 days; consider "no label" as an outcome, or evaluate "would a maintainer agree" differently.
- Duplicates (Week 2): rerank the hybrid top-20 (cross-encoder, local) to lift recall@1 (14/43). Fuzzy error matching for near misses.
- Missing-info check (Week 2): use `required_missing`, version/OS/attachment fields, and the LIFECYCLE labels `example required` / `Waiting for information` as truth.
- Embedding truncation (9% > 512 tokens): try embedding title + first error + first paragraph, or chunking, if long issues retrieve poorly.
- Duplicate eval set: resolve the 16 flagged duplicates with no known original by hand?
- Commit-based fixes: 318 issues referenced from commits (~320 GET calls).
- Incremental runs (`--since auto`) not yet exercised on real new data.
- Duplicates stay silent until false alarms on non-duplicates drop well below 1% (now ~40%). Candidate signals: exact error/traceback match, same reporter re-filing, maintainer cross-links; then re-run the policy check. A larger negative set (e.g. 200) would also tighten the false-alarm estimate (one query = 2.3 points now).
- Owner review of `docs/possible_unlabeled_dups.md`; confirmed pairs go into the answer key.
- LLM over-predicts `upstream bug` (285 predicted vs 135 true). Consider per-label thresholds, or presenting `bug`/`upstream bug` as one suggestion.
- `bug` is suggested on most reports, including ones maintainers close as `not a bug` / `wontfix`. Test whether the LLM can be calibrated for `not a bug` (held-out recall 2/19), or show the issue type only when confident.
- Sample-file ask fires on 565/2,030 reports with precision 0.28; maintainers may find it noisy. Consider asking only when the report also has no code, or measuring whether reporters' answers speed up triage.
- Should version/OS asks come back as a template-completeness nudge (not a maintainer-style ask)? Needs a different success measure than "maintainer asked".
- Budget: $0.74 of $5 spent (LLM guard $3.00).
- Is the post-cutoff slice (n=54) big enough to tell LLM vs kNN apart? Report bootstrap intervals for it.
- Shadow mode: run the poller continuously (launchd/cron or a small VM) so numbers build up; revisit after ~50 scored issues.
- In shadow, maintainers rarely set a type label (3/10), so label precision accumulates slowly. Should "closed as not planned / wontfix" count as a signal against `bug`/`enhancement`?
- Dashboard hosting: Streamlit Community Cloud would need a hosted Postgres or a JSON export of the shadow tables (no issue bodies).
- GitHub App: host it (small VM or Fly.io + managed Postgres) instead of smee + laptop; smee is for testing only.
- App on a non-PyMuPDF repo: needs per-repo knowledge bases (repo column in `issues` and the derived tables) and per-repo policy thresholds; a fresh repo has no history, so start in shadow mode until it has some.
- `not a bug` now needs 0.65 (tuning 0.83) and fired on 0 of 84 held-out issues: its held-out precision is unmeasured. Watch it in shadow mode; if it never fires, consider dropping it from the comment entirely.
- Sandbox #4's comment said "so we can reproduce it", speaking as a maintainer; the composer's forbidden-phrase check should catch first-person-plural maintainer talk ("we", "our team").
