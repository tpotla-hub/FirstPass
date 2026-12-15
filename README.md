# Triagist

Triagist reads each new GitHub issue, compares it with the repo's past issues, and drafts the first reply a maintainer would write: what kind of issue it probably is, a few similar past issues, and a request for a sample file when one is needed. It is for maintainers who want help with first replies but don't want a noisy bot. It only says something when a backtest on the repo's own history shows it is right often enough. Otherwise it stays quiet.

**[Live dashboard](https://triagist.streamlit.app)**: a read-only snapshot of shadow mode on PyMuPDF, the backtest and the LLM cost.

![triagist-bot's comment on a sandbox feature request](docs/img/sandbox_comment.png)

## Why I built it

A lot of a maintainer's time goes into the same first replies: "is this a bug or a question?", "can you attach the PDF?", "this looks like #1234". Most triage bots answer every issue and are often wrong, so people learn to ignore them. I wanted a bot that has to earn the right to speak. Every part of its comment has to pass a backtest on real history first, and anything that fails stays switched off. I built it against [pymupdf/PyMuPDF](https://github.com/pymupdf/PyMuPDF), which has years of labelled issues to test on. Triagist never posts there. It only reads.

## How it works

1. **History.** Download the repo's issues, comments and label events (GET requests only) into Postgres.
2. **Search.** For a new issue, find similar past issues with local embeddings plus keyword search. Only issues that existed before the new one are searched.
3. **Labels.** An LLM (`claude-haiku-5-5`) reads the issue and its 10 nearest neighbours and scores each label.
4. **Missing info.** A parser checks what the report is missing. Only the sample-file ask turned out to match what maintainers actually ask for.
5. **Policy.** `results/policy.json` says which parts passed their backtest and at what threshold. Everything else is dropped.
6. **One comment.** The composer writes one sentence per planned item, each sentence is checked against its facts, and code adds a fixed footer. If nothing passed, nothing is posted.

## Results

### Backtest

Every prediction uses only data from before the issue was created. Thresholds were tuned on older issues, then checked on the 84 PyMuPDF issues from the last 12 months:

- **51 of 75 suggested labels were right (0.68).** Triagist would have commented on 77 of the 84 issues.
- The LLM labeller beats the best free baseline (kNN over similar issues) on macro F1: **0.48 vs 0.35** over 1,558 issues since 2019.
- On the 54 issues filed after the model's training cutoff, it still scores 0.46 vs 0.36, so the gain doesn't look like memorization.
- The sample-file ask matched a maintainer's own request **28%** of the time (159 of 565), 1.6 times the base rate.

Full tables, per-label numbers and caveats: [docs/results.md](docs/results.md).

### Shadow mode on PyMuPDF

Shadow mode runs the whole pipeline on new PyMuPDF issues as they arrive, stores the draft, and later scores it against what the maintainers did. As of 2026-12-15 it has watched 14 issues:

| | Shadow | Backtest |
|---|---|---|
| Suggested labels that were right | 3/5 (60%) | 51/75 (68%) |
| Sample-file asks the maintainer also made | 1/5 (20%) | 159/565 (28%) |
| Issues that get a comment | 12/14 (86%) | 77/84 (92%) |

That's far too few issues to read much into yet. Expect 15 to 20 points of noise until a few dozen are scored.

![Shadow vs backtest tab](docs/img/dashboard_shadow.png)

![Backtest results tab](docs/img/dashboard_backtest.png)

![Cost tab](docs/img/dashboard_cost.png)

### Live sandbox test

I installed the GitHub App (`triagist-bot`) on a sandbox repo, [tpotla-hub/Triagist-Sandbox](https://github.com/tpotla-hub/Triagist-Sandbox), with PyMuPDF's history as its knowledge base. It replied within seconds of each issue being opened:

| Issue | What the bot said |
|---|---|
| [#1](https://github.com/tpotla-hub/Triagist-Sandbox/issues/1): `fitz.open()` raises RuntimeError on a password-protected PDF | "This may be expected behaviour rather than a bug" and asked for a sample file. Wrong, see below. |
| [#2](https://github.com/tpotla-hub/Triagist-Sandbox/issues/2): support WebP output in `Pixmap.save()` | "This may be a feature request", citing pymupdf/PyMuPDF#1397. |
| [#3](https://github.com/tpotla-hub/Triagist-Sandbox/issues/3): how to extract text from only pages 5 to 10 | "This may be a usage question", citing 2 similar PyMuPDF issues. |
| [#4](https://github.com/tpotla-hub/Triagist-Sandbox/issues/4): encrypted PDF crash with `fitz.open()` (after the fix) | Only asked for a sample file. No issue type was confident enough to suggest. |
| [#8](https://github.com/tpotla-hub/Triagist-Sandbox/issues/8): support exporting annotations to JSON | "This may be a feature request", citing pymupdf/PyMuPDF#2411. |

## What didn't work

**Duplicate detection.** It's turned off. The right original is in the top 5 search results for only 23 of 43 known duplicates. The LLM is good at ranking those candidates, but it can't tell duplicates from non-duplicates: it raised a false alarm on 17 of 43 issues that had no duplicate. Only 2.6% of PyMuPDF issues are duplicates, so at that rate about 2% of its suggestions would be right. Triagist still computes duplicates in shadow mode but never posts them.

**Missing version, OS and traceback.** The parser finds these missing in 15 to 40% of bug reports, but maintainers ask for them in under 1% of cases. Flagging them would just be noise. Only the sample-file ask survived.

**"Not a bug" on sandbox issue #1.** The bot told the reporter that a real crash "may be expected behaviour rather than a bug". Telling someone their bug isn't a bug is worse than saying nothing. So now labels that dismiss a report (`not a bug`, `invalid`) need precision of at least 0.8 on the tuning issues and a 90% lower confidence bound of at least 0.6. `not a bug` moved from threshold 0.55 to 0.65, and `invalid` stays off. A test replays #1's scores against the shipped policy. When I filed a similar crash as #4, the bot only asked for a sample file.

## Safety rails

- **Allowlist and modes.** The App ignores any repo not in `ALLOWED_REPOS`. Each allowed repo defaults to `shadow` mode (store the draft, post nothing) and posts only in `suggest` mode. `pymupdf/PyMuPDF` can never be allowlisted: the config refuses to load.
- **One comment per issue.** The issue is claimed in the database first, and the App checks the existing comments right before posting. Pull requests and bot-opened issues are skipped.
- **No other actions.** Labels only appear as text. It never applies labels, closes, locks, assigns or edits. Its token is scoped to one repo, and "create issue comment" is the only write in the code.
- **Signed webhooks.** Anything without a valid `X-Hub-Signature-256` gets a 401.
- **Spending caps.** LLM spend is capped at $0.05 a day. Errors mean silence, never a guess.
- **Clearly a bot.** Every comment ends with "Automated suggestions by Triagist; please ignore if not helpful."

## Try it yourself

You bring your own GitHub App and LLM key. Secrets are read only from your environment or `.env`, and the server refuses to start until every required setting is filled in.

You need Docker, Python 3.11+ with [uv](https://docs.astral.sh/uv/), and admin access to the repo you want to triage. Node.js is only needed for local testing with smee.io.

### 1. Install

```bash
git clone https://github.com/tpotla-hub/Triagist.git triagist && cd triagist
cp .env.example .env                                # replace every <placeholder>
uv sync
docker compose -f docker/docker-compose.yml up -d   # Postgres 16 + pgvector on port 5433
```

### 2. Add your keys

- **GitHub token (read-only).** Settings → Developer settings → Personal access tokens → Fine-grained tokens. Give it read-only access to public repos, or to Issues and Metadata on a private repo. Set `GITHUB_TOKEN=...` and `TARGET_REPO=owner/name` in `.env`.
- **Anthropic API key.** Create one at [console.anthropic.com](https://console.anthropic.com/settings/keys) and set `ANTHROPIC_API_KEY=...`. Calls are billed to your account, so set a monthly limit in the Console too. Triagist adds its own caps: `LLM_BUDGET_USD` for the whole setup (default $3.00) and `APP_DAILY_CAP_USD` per day for the App.

Check the setup:

```bash
uv run python scripts/check_setup.py   # PASS/FAIL for .env, Postgres, pgvector, GitHub token
uv run pytest
```

### 3. Build the knowledge base

This reads your repo's history and tunes the thresholds for it. It costs about $0.0005 of LLM per past issue.

```bash
uv run python scripts/fetch_history.py --estimate-only   # API-call estimate, fetches nothing
uv run python scripts/fetch_history.py                   # full pull, resumable
uv run python scripts/build_label_truth.py
uv run python scripts/parse_issues.py
uv run python scripts/embed_issues.py                    # local embeddings, no API cost
uv run python scripts/run_backtest.py                    # baselines -> docs/results.md
uv run python scripts/run_llm.py --dry-run               # prints the projected cost, calls nothing
uv run python scripts/run_llm.py
uv run python scripts/run_analyzers.py
uv run python scripts/compose_replies.py                 # writes results/policy.json
```

`results/policy.json` lists which labels and asks are reliable enough for your repo. A label that isn't reliable on your history is never suggested. Later, `fetch_history.py --since auto` pulls only what changed. A reload empties the derived tables, so re-run the steps after it.

Every LLM call goes through `triagist/llm.py`: responses are cached in `data/llm_cache/`, each call is logged to the `llm_calls` table, and a call that could go over the budget is refused. Re-running reads the cache and costs nothing.

### 4. Shadow mode and the dashboard

Shadow mode drafts a comment for each new issue and never posts. Run it for a few weeks to see how the drafts compare with what your maintainers do.

```bash
uv run python scripts/shadow.py --once --backfill-days 14   # one poll, plus the last 14 days
uv run python scripts/shadow.py                             # poll every 10 minutes (Ctrl-C to stop)
uv run streamlit run app/dashboard.py                       # http://localhost:8501
```

A quiet repo costs one conditional GitHub request per poll, which doesn't count against the rate limit. Each draft is scored once a maintainer acts, or after 7 days. Shadow LLM calls stop at $0.05 per UTC day (`--daily-cap`), and a skipped issue is retried the next day.

**Refresh the public dashboard.** The [live dashboard](https://triagist.streamlit.app) runs `public_dashboard/app.py` on Streamlit Community Cloud. It reads only `public_dashboard/data/snapshot.json`, so it needs no database, secrets or `.env`. To update it, export a new snapshot, then commit and push:

```bash
uv run python scripts/export_snapshot.py   # Postgres + results/*.json -> public_dashboard/data/snapshot.json
git add public_dashboard/data/snapshot.json && git commit -m "Refresh dashboard snapshot" && git push
```

The export keeps only an explicit allowlist of fields (`triagist/snapshot.py`): issue numbers, titles, links, dates, draft replies, labels, asks, scores and cost totals. It never includes issue bodies, comments, errors, tokens or paths, and it refuses to write if anything else gets in. To try the public app locally:

```bash
uv run --no-project --with-requirements public_dashboard/requirements.txt streamlit run public_dashboard/app.py
```

### 5. Create your GitHub App

1. Settings → Developer settings → GitHub Apps → New GitHub App (or the same under your organization's settings).
2. **Name:** anything unique, for example `yourproject-triagist`. **Homepage URL:** your repo.
3. **Webhook URL:** your server's public address plus `/webhook`. For a local test, use a smee.io channel (step 7).
4. **Webhook secret:** generate it straight into `.env` and your clipboard without showing it, then paste it into the form:
   ```bash
   S=$(openssl rand -hex 32); printf '\nGITHUB_WEBHOOK_SECRET=%s\n' "$S" >> .env; printf %s "$S" | pbcopy; unset S
   ```
   On Linux, use `xclip -selection clipboard` instead of `pbcopy`. Then delete the `GITHUB_WEBHOOK_SECRET=<placeholder>` line from `.env`.
5. **Repository permissions:** Issues: Read and write. Metadata: Read-only. Nothing else.
6. **Subscribe to events:** Issues. **Where can it be installed:** Only on this account.
7. Create it and copy the **App ID** into `.env` as `GITHUB_APP_ID`.
8. Generate a private key and move it out of the repo:
   ```bash
   mkdir -p ~/.config/triagist && mv ~/Downloads/*.private-key.pem ~/.config/triagist/app.pem && chmod 600 ~/.config/triagist/app.pem
   ```
   Set `GITHUB_APP_PRIVATE_KEY_PATH=~/.config/triagist/app.pem`.
9. Install the App on your account, choose **Only select repositories**, and pick just your repo.

### 6. Allowlist your repo in shadow mode

```
ALLOWED_REPOS=owner/name
REPO_MODES=owner/name=shadow        # store drafts only, post nothing
KB_REPO=owner/name                  # same as TARGET_REPO
```

### 7. Check and run

```bash
uv run python -m triagist.app.check   # must end with OK; prints no secrets
```

For local testing, GitHub can't reach localhost, so [smee.io](https://smee.io) forwards the webhooks. Create a channel at [smee.io/new](https://smee.io/new), use its URL as the App's webhook URL, and set `SMEE_URL=...` in `.env`. A smee channel is public: anyone with the URL can see the payloads, but they can't forge events without your webhook secret.

```bash
scripts/run_app.sh   # Postgres + smee forwarding + server on 127.0.0.1:8000
```

On a real server behind HTTPS:

```bash
uv run uvicorn --factory triagist.app.server:create_app --host 0.0.0.0 --port 8000
```

To see what happened to each issue: `SELECT repo, issue_number, mode, status, comment_url FROM app_issues;`

When you're happy with the drafts, set `REPO_MODES=owner/name=suggest` and restart. From then on Triagist posts at most one comment per new issue.

## Cost

Every LLM call is logged with its tokens and cost in `llm_calls`. The model is `claude-haiku-5-5`, with prices per million tokens set in `triagist/config.py` from Anthropic's pricing page:

| | Input | Cache read | Cache write | Output |
|---|---|---|---|---|
| Price per 1M tokens | $0.10 | $0.01 | $0.125 | $0.50 |

**Per new issue.** Up to two LLM calls. Average tokens per call over the App's 8 calls of each kind:

| Call | Input | Cache read | Cache write | Output | Cost |
|---|---|---|---|---|---|
| Labels (every issue) | 2,303 | 855 | 513 | 387 | **$0.00050** |
| Composer (only when posting) | 115 | 97 | 678 | 78 | **$0.00014** |
| **One issue with a comment** | | | | | **$0.00064** |

Across all 7 sandbox issues the average was **$0.00062 per issue**, and the most expensive was $0.00080. Shadow mode on PyMuPDF averages $0.00066 per issue. Embeddings run locally, and GitHub's API is free within its rate limits.

**One-time setup on PyMuPDF's history:**

| Step | Calls | Cost |
|---|---|---|
| Label classifier on 1,558 past issues | 1,623 | $0.648 |
| Duplicate scoring (2 rounds on 86 queries) | 172 | $0.083 |
| Sample replies (composer) | 109 | $0.009 |
| **Total** | 1,904 | **$0.74** |

Everything spent on the project so far, including development, shadow mode and the App, is **$0.75**.

**Monthly estimate for PyMuPDF.** It got 34 and 31 new issues in October and November 2026, so assume 30 a month:

| | Math | Per month | Per year |
|---|---|---|---|
| Expected | 30 × $0.00062 | **$0.019** | $0.22 |
| Every issue as expensive as the worst seen | 30 × $0.00080 | $0.024 | $0.29 |
| Hard ceiling (daily cap hit every day) | $0.05 × 30 days | $1.50 | $18 |

The $0.05 daily cap covers about 60 issues a day, so it only matters if something goes wrong. Hosting the server and Postgres (about 60 MB for PyMuPDF's history) is extra and depends on where you run it.

## Limitations and next steps

- **Current text only.** GitHub's REST API returns an issue's current text, not the text at creation. If a reporter added a traceback after a maintainer asked, the backtest sees it, so the numbers may be slightly optimistic.
- **Small samples.** The duplicate answer key has 43 testable pairs, the post-cutoff slice has 54 issues, and shadow mode has 14. All have wide error bars.
- **Reconstructed labels.** Ground-truth labels come from label events, and old renamed labels are mapped by a hand-checked alias table.
- **Long issues are truncated.** Embeddings read at most 512 tokens, which cuts 9% of issues.
- **`bug` is suggested too often**, including on reports maintainers close as `not a bug` or `wontfix`. `not a bug` didn't fire on any held-out issue, so its real precision is unmeasured.
- **Next:** run shadow mode continuously until about 50 issues are scored, find a stronger duplicate signal (matching tracebacks, the same reporter, maintainer cross-links), host the App instead of running it on a laptop through smee, and support knowledge bases for more than one repo.

Project decisions and the step-by-step log are in [docs/PROJECT_LOG.md](docs/PROJECT_LOG.md).
