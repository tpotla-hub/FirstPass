# firstpass

firstpass is a GitHub issue-triage assistant. When a new issue comes in, it compares it with the repository's history and drafts a maintainer-style first reply: what kind of issue it probably is (citing similar past issues), and a request for a sample file when one is needed. Each part is used only if a leak-free backtest says it is right often enough; otherwise firstpass stays silent. On [pymupdf/PyMuPDF](https://github.com/pymupdf/PyMuPDF) it runs in read-only **shadow mode** (it never posts there). As a GitHub App it can post one comment per issue on repositories that opt in.

## Demo

**Live test.** I installed firstpass as a GitHub App (`firstpass-bot`) on a sandbox repo, [tpotla-hub/FirstPass-Sandbox](https://github.com/tpotla-hub/FirstPass-Sandbox), using PyMuPDF's history as its knowledge base. It posted these comments within seconds of each issue being opened:

| Issue | What the bot commented |
|---|---|
| [#1](https://github.com/tpotla-hub/FirstPass-Sandbox/issues/1): `fitz.open()` raises RuntimeError on a password-protected PDF | "This may be expected behaviour rather than a bug" (3 similar PyMuPDF issues) and asked for a sample file. **Wrong call**: this led to the stricter `not a bug` rule below. |
| [#2](https://github.com/tpotla-hub/FirstPass-Sandbox/issues/2): support WebP output in `Pixmap.save()` | "This may be a feature request", citing pymupdf/PyMuPDF#1397. |
| [#3](https://github.com/tpotla-hub/FirstPass-Sandbox/issues/3): how to extract text from only pages 5–10 | "This may be a usage question", citing 2 similar PyMuPDF issues. |
| [#4](https://github.com/tpotla-hub/FirstPass-Sandbox/issues/4): encrypted PDF crash with `fitz.open()` (after the fix) | Only asked for a sample file to reproduce it; no issue type was confident enough to suggest. |

**Fix after #1.** Saying a real bug is "expected behaviour" is worse than not saying anything. Labels that dismiss a report (`not a bug`, `invalid`) now need precision ≥ 0.8 on the tuning issues, and a 90% lower confidence bound ≥ 0.6. `not a bug` moved from threshold 0.55 to 0.65, and `invalid` stays off. A test replays #1's scores against the shipped policy.

**How often it is right.** These numbers come from a backtest that only uses data from before each issue was filed. Thresholds were tuned on older issues and checked on the 84 PyMuPDF issues from the last 12 months: **0.68 of label suggestions were right (51 of 75)**, and firstpass would have commented on 77 of the 84. Asking for a sample file matched a maintainer's own request 28% of the time. Duplicate detection was too unreliable at PyMuPDF's real duplicate rate, so it is never suggested. Details: [docs/results.md](docs/results.md).

**Safety rails**
- **Comments only when the repo opts in:** each allowlisted repo defaults to `shadow` mode (store the draft, post nothing); it posts only in `suggest` mode. Repos not on the allowlist are ignored, and pymupdf/PyMuPDF can never be allowlisted.
- **One comment per issue:** checked in the database and against the issue's existing comments. Bot-opened issues are skipped.
- **No other actions:** labels appear only as text; it never applies them. It never closes, locks, assigns or edits. Its tokens only have issue permissions for one repo, and "create a comment" is the only write in the code.
- **Clearly a bot:** every comment ends with "<sub>Automated suggestions by firstpass; please ignore if not helpful.</sub>".
- **Spending limits:** webhooks must be signed, LLM spend is capped at $0.05/day, and any error means silence, not a guess.

**Installing it on your repo (maintainers)**
1. Build the knowledge base from your repo's history (read-only): set `TARGET_REPO=owner/name` and run the pipeline under [Setup](#setup) and [GitHub App](#github-app-firstpass-bot). This also tunes the label thresholds on your own issues.
2. Create a GitHub App with **Issues: read & write** and **Metadata: read** only, subscribe it to **Issues** events, and install it on just the repos you want.
3. Run the webhook server somewhere GitHub can reach (or locally with smee.io), with `ALLOWED_REPOS` set to your repo.
4. Leave the repo in `shadow` mode for a few weeks, compare the drafts with your own triage in the dashboard, then switch to `suggest` with `REPO_MODES=owner/name=suggest`.

Current limit: one knowledge base per deployment.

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
uv run python scripts/embed_issues.py        # local embeddings (BAAI/bge-small-en-v1.5) + full-text vectors
uv run python scripts/run_backtest.py        # leak-free backtest -> results/*.json, docs/results.md
```

### LLM predictors (budgeted)

Label classifier and duplicate reranker on `claude-haiku-5-5`. Put `ANTHROPIC_API_KEY` in `.env` (optional: `LLM_MODEL`, `LLM_BUDGET_USD`, default 3.00). Every call goes through `firstpass/llm.py`: responses are cached on disk (`data/llm_cache/`, git-ignored), every call is logged to the `llm_calls` table, and a call is refused if it could push recorded spend over the budget.

```bash
uv run python scripts/run_llm.py --dry-run    # build every prompt, print projected cost, call nothing
uv run python scripts/run_llm.py --pilot 20   # 20 label issues + 6 duplicate queries, print outputs
uv run python scripts/run_llm.py              # full eval -> results/llm_*.json, docs/results.md,
                                              #   docs/possible_unlabeled_dups.md
```

Re-running reads the cache and costs nothing.

### Analyzers, policy and replies

```bash
uv run python scripts/run_analyzers.py              # missing-info + fixed-in backtest ($0) -> results/analyzers.json
uv run python scripts/compose_replies.py --dry-run  # policy + composer cost projection
uv run python scripts/compose_replies.py            # results/policy.json, docs/sample_replies.md
```

`firstpass/policy.py` decides what goes into the single comment (only components that passed their backtest; nothing if none pass). The composer writes one sentence per planned item and each sentence is checked against the plan's facts.

Results so far: [docs/results.md](docs/results.md).

## Shadow mode and dashboard (run locally)

Shadow mode runs the full pipeline on new PyMuPDF issues as they arrive and stores the draft comment. It **never posts**: GitHub is only read (GET), and each draft is later scored against what the maintainers actually did.

```bash
# 1. Start Postgres (same container as above)
docker compose -f docker/docker-compose.yml up -d

# 2. Poll once, backfilling issues from the last 14 days
uv run python scripts/shadow.py --once --backfill-days 14

#    ...or keep polling every 10 minutes (Ctrl-C to stop)
uv run python scripts/shadow.py

# 3. Open the dashboard at http://localhost:8501
uv run streamlit run app/dashboard.py
```

How it works:
- **Polling:** each run asks GitHub only for issues updated since the last run. It sends `If-None-Match` / `If-Modified-Since`, so a quiet repo costs one request that does not count against the rate limit.
- **Predictions:** each new issue is predicted as of its creation time (search, labels, policy, composer) and stored in `shadow_predictions`.
- **Maintainer actions:** first reply, labels, and close reason are refreshed each run into `shadow_outcomes`.
- **Scoring:** a prediction is scored once a maintainer acts, or after 7 days, using the same rules as `docs/results.md`. Scores are stored in `shadow_scores`.
- **Daily LLM cap:** shadow LLM calls stop at $0.05 per UTC day (`--daily-cap`). If the cap is reached, the issue is skipped and retried the next day, not guessed.

The dashboard has four tabs: the live feed (draft next to what the maintainers did), running shadow precision vs the backtest, the backtest tables, and LLM cost.

![Shadow vs backtest](docs/img/dashboard_shadow.png)

![Backtest results](docs/img/dashboard_backtest.png)

![LLM cost](docs/img/dashboard_cost.png)

Raw API responses are cached in `data/raw/` (git-ignored; never committed). The fetcher only issues GET requests.

Project status, decisions and roadmap live in [docs/PROJECT_LOG.md](docs/PROJECT_LOG.md).

## GitHub App (firstpass-bot)

The same pipeline as shadow mode, run on `issues.opened` webhooks. In `suggest` mode it posts **one** comment per issue. Suggested labels appear only in the comment text; the app never applies labels, closes, locks, assigns or edits anything. Code: `firstpass/app/`.

Safety rails:
- **Allowlist:** `ALLOWED_REPOS`. Events from any other repo are ignored before anything runs. `pymupdf/PyMuPDF` can never be allowlisted; the config refuses to load.
- **Modes:** each repo has a mode in `REPO_MODES` (`owner/name=suggest`). The default is `shadow`, which stores the draft in `app_issues` and makes no GitHub call.
- **One comment per issue:** each issue is claimed in the database before anything runs, and the app checks the issue's comments for its own (bot login or a hidden marker) right before posting. Duplicate deliveries are dropped. Errors fail closed and are never retried.
- **Bots:** issues opened by bots, and pull requests, are skipped.
- **Least-privilege tokens:** each token is scoped to the one repo and `issues: write`. The only write call in the code is "create issue comment".
- **Webhook signatures:** every webhook must carry a valid `X-Hub-Signature-256`, or it gets a 401.
- **LLM cap:** $0.05/day (`APP_DAILY_CAP_USD`), counted separately from shadow mode. At the cap, the app stays silent.

**Knowledge base.** The app searches the history in Postgres (`KB_REPO`, which must equal `TARGET_REPO`). For testing, the sandbox repo uses PyMuPDF's history, and similar issues are cited as `pymupdf/PyMuPDF#N`. A real install on another repo would first run the history pipeline for that repo (`TARGET_REPO=owner/name`, then `fetch_history.py`, `build_label_truth.py`, `parse_issues.py`, `embed_issues.py`, `run_llm.py` and `compose_replies.py` for its own label thresholds), then set `KB_REPO` to it.

### Run locally with smee.io

GitHub can't reach localhost, so [smee.io](https://smee.io) forwards the webhooks. A smee channel is public: anyone with the URL can see the payloads (public issue data here), but they can't forge events without the webhook secret.

```bash
# once: create a channel at https://smee.io/new and put it in .env as SMEE_URL=...
uv run python -m firstpass.app.check    # verifies App ID, key, secret, permissions, installations (prints no secrets)
scripts/run_app.sh                      # Postgres + smee forwarding + server on 127.0.0.1:8000
```

What happened to each issue: `SELECT repo, issue_number, mode, status, comment_url FROM app_issues;`

## Limitations

- **We only see the current issue text.** The GitHub REST API returns an issue's current title and body, not the version at creation. If the author edited an issue later (for example, adding a traceback or a version after a maintainer asked), parsing, embeddings and the backtest see the edited text. Backtest numbers may be slightly optimistic because of this. Fixing it would need the GraphQL `userContentEdits` history; not planned for now.
- Ground truth labels are reconstructed from label events (see `docs/label_truth_report.md`); old renamed labels are mapped by a hand-checked alias table.
- The duplicate answer key is small (51 pairs; 43 testable, i.e. the original existed when the duplicate was filed), so duplicate metrics have wide error bars.
- Embeddings read at most 512 tokens; 9% of issues are longer and are truncated (title and the start of the body are kept).

