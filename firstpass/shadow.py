"""Shadow mode: watch new PyMuPDF issues, predict, draft a reply, never post; then score
the prediction against what the maintainers actually did.

Read-only: every GitHub call goes through GitHubClient.get (GET only). Nothing is ever written to
the target repository.

One poll (`Shadow.run_once`):
1. GET the issues list sorted by update time since the last poll, with If-None-Match /
   If-Modified-Since (a 304 costs no rate limit). PRs are skipped.
2. For each new or updated issue: upsert it, GET its timeline (labels and comments), re-parse
   and re-embed it locally.
3. For each issue created on or after `predict_from` without a prediction yet: run the
   pipeline (hybrid search, LLM labels, analyzers, policy, composer) with
   as_of = the issue's creation time, so only data from before the issue is used. Store the
   draft in shadow_predictions. LLM calls obey the project budget and a daily cap.
4. Refresh shadow_outcomes (what maintainers did) and shadow_scores for every prediction.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.types.json import Jsonb

from firstpass.analyzers import asked_fields, predict_missing, suggest_fixed
from firstpass.backtest import MERGE
from firstpass.config import PROJECT_ROOT
from firstpass.derive import MAINTAINER_ASSOC, is_bot
from firstpass.github_fetch import next_link
from firstpass.labels import canonical, labels_at_triage, load_label_classes
from firstpass.llm import LLM, BudgetExceeded, LLMError
from firstpass.llm_tasks import FOOTER, ComposeOutput, LabelOutput, compose_request, label_request
from firstpass.parse import build_specs, parse_issue, store_parsed
from firstpass.policy import decide, label_evidence
from firstpass.retrieve import search

PIPELINE_VERSION = "v1 (Haiku labels k=10 + analyzers + policy.json + per-item composer)"
DAILY_CAP_USD = 0.05
POLL_SECONDS = 600
TRUTH_DAYS = 7
LIVE_WINDOW = timedelta(hours=24)       # predicted within a day of creation -> "live", else "backfill"
POLICY_FILE = PROJECT_ROOT / "results" / "policy.json"

FTS_SQL = """
UPDATE issue_embeddings e SET fts =
    setweight(to_tsvector('english', i.title), 'A')
 || setweight(to_tsvector('english', coalesce((
        SELECT string_agg(x->>'normalized', ' ') FROM jsonb_array_elements(p.error_lines) x), '')), 'B')
 || setweight(to_tsvector('english', p.clean_text), 'D')
FROM issues i JOIN parsed_issues p ON p.issue_number = i.number
WHERE e.issue_number = i.number AND i.number = ANY(%s)
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ts(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


SHADOW_PURPOSE = "shadow_"


def tag(req):
    """Mark a request as shadow mode (counts against the daily cap; not part of the cache key)."""
    req.purpose = SHADOW_PURPOSE + req.purpose
    return req


def gh_time(d: datetime) -> str:
    """GitHub's ISO format (UTC, seconds, Z)."""
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def login(u: dict | None) -> str | None:
    return (u or {}).get("login")


# --------------------------------------------------------------------------
# Scoring (pure; same definitions as the backtest)
# --------------------------------------------------------------------------

def score_prediction(plan: dict, created: datetime, outcome: dict | None, now: datetime) -> dict | None:
    """Score once a maintainer acted or 7 days passed; None if not due yet. Labels use the
    loose truth rule at creation + 7 d with `upstream bug` merged into `bug` (as the policy
    suggests them); asks are right if the maintainer's first reply asked for the same field."""
    acted = bool(outcome and outcome.get("first_action_at"))
    final = now >= created + timedelta(days=TRUTH_DAYS)
    if not acted and not final:
        return None
    truth = {MERGE.get(l, l) for l in (outcome or {}).get("triage_labels") or []}
    sugg = [l["label"] for l in plan.get("labels", [])]
    # As in the backtest, labels are only scored on issues that have label truth: a maintainer set a
    # type label within 7 days. Until then (or if they never do) the suggestion is "unscored".
    has_truth = bool(truth)
    labels = {l: dict(tp=int(l in truth), fp=int(l not in truth)) for l in sugg} if has_truth else {}
    missed = sorted(truth - set(sugg))
    asked = set((outcome or {}).get("asked") or [])
    asks = [m["field"] for m in plan.get("missing", [])]
    return dict(final=final, reason="maintainer_acted" if acted else "seven_days",
                details=dict(posted=bool(plan.get("post")), suggested=sugg, truth=sorted(truth), labels=labels,
                             has_truth=has_truth,
                             label_tp=sum(v["tp"] for v in labels.values()),
                             label_fp=sum(v["fp"] for v in labels.values()), label_fn=len(missed),
                             missed=missed, asks=asks, asked=sorted(asked),
                             ask_hits=sum(1 for a in asks if a in asked),
                             maintainer_replied=bool(outcome and outcome.get("first_reply_at"))))


def summarize(scores: list[dict]) -> dict:
    """Running shadow-mode metrics over scored predictions (dicts with `details`)."""
    d = [s["details"] for s in scores]
    tp = sum(x["label_tp"] for x in d)
    fp = sum(x["label_fp"] for x in d)
    fn = sum(x["label_fn"] for x in d)
    asks = sum(len(x["asks"]) for x in d)
    hits = sum(x["ask_hits"] for x in d)
    return dict(n=len(d), final=sum(1 for s in scores if s["final"]), posted=sum(1 for x in d if x["posted"]),
                with_truth=sum(1 for x in d if x.get("has_truth")),
                labels_suggested=tp + fp, labels_right=tp,
                label_precision=round(tp / (tp + fp), 4) if tp + fp else None,
                label_recall=round(tp / (tp + fn), 4) if tp + fn else None,
                asks=asks, ask_hits=hits, ask_precision=round(hits / asks, 4) if asks else None)


# --------------------------------------------------------------------------
# Poller
# --------------------------------------------------------------------------

class Shadow:
    def __init__(self, conn: psycopg.Connection, client, repo: str, llm: LLM | None = None, log=print):
        self.conn, self.client, self.repo, self.log = conn, client, repo, log
        self.llm = llm
        self.base = f"/repos/{repo}"

    # -- state -------------------------------------------------------------

    def state(self, key: str, default=None):
        r = self.conn.execute("SELECT value FROM shadow_state WHERE key = %s", (key,)).fetchone()
        return r[0] if r else default

    def set_state(self, key: str, value) -> None:
        self.conn.execute("""INSERT INTO shadow_state (key, value) VALUES (%s, %s)
                             ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
                          (key, Jsonb(value)))
        self.conn.commit()

    # -- GitHub (GET only) ---------------------------------------------------

    def poll_issues(self) -> list[dict]:
        """Issues updated since the last poll. The `since` value only moves when something new
        arrives, so an unchanged repo gives the same URL and a free 304."""
        st = self.state("issues_list", {})
        since = st.get("since")
        if since is None:      # first run: catch up from the newest update already in the database
            last = self.conn.execute("SELECT max(updated_at) FROM issues").fetchone()[0]
            since = gh_time(last or utcnow() - timedelta(days=1))
        params = dict(state="all", sort="updated", direction="asc", per_page=100, since=since)
        headers = {}
        if st.get("etag") and st.get("since") == since:
            headers["If-None-Match"] = st["etag"]
        if st.get("last_modified") and st.get("since") == since:
            headers["If-Modified-Since"] = st["last_modified"]
        resp = self.client.get(f"{self.base}/issues", params=params, headers=headers or None)
        calls = 1
        if resp is not None and resp.status_code == 304:
            self.set_state("issues_list", dict(st, since=since, last_poll=utcnow().isoformat(), last_status=304))
            return []
        items = []
        first = resp
        while resp is not None:
            items += resp.json()
            nxt = next_link(resp)
            resp = self.client.get(nxt) if nxt else None
            calls += bool(nxt)
        new_since = gh_time(max([ts(since)] + [ts(i["updated_at"]) for i in items]))
        self.set_state("issues_list", dict(
            since=new_since, etag=first.headers.get("etag") if first is not None else None,
            last_modified=first.headers.get("last-modified") if first is not None else None,
            last_poll=utcnow().isoformat(), last_status=first.status_code if first is not None else None,
            calls=calls))
        return [i for i in items if "pull_request" not in i]

    def upsert_issue(self, i: dict) -> None:
        self.conn.execute("""
            INSERT INTO issues (number, title, body, state, state_reason, author, author_association,
                                created_at, updated_at, closed_at, comment_count)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (number) DO UPDATE SET title = EXCLUDED.title, body = EXCLUDED.body, state = EXCLUDED.state,
              state_reason = EXCLUDED.state_reason, updated_at = EXCLUDED.updated_at,
              closed_at = EXCLUDED.closed_at, comment_count = EXCLUDED.comment_count""",
            (i["number"], (i["title"] or "").replace("\x00", ""), (i.get("body") or "").replace("\x00", "") or None,
             i["state"], i.get("state_reason"), login(i.get("user")), i.get("author_association"),
             ts(i["created_at"]), ts(i["updated_at"]), ts(i.get("closed_at")), i.get("comments", 0)))

    def refresh_timeline(self, n: int) -> None:
        """Labels and comments of one issue from its timeline (GET, paginated)."""
        resp = self.client.get(f"{self.base}/issues/{n}/timeline", params=dict(per_page=100))
        events = []
        while resp is not None:
            events += resp.json()
            nxt = next_link(resp)
            resp = self.client.get(nxt) if nxt else None
        with self.conn.cursor() as cur:
            for ev in events:
                kind = ev.get("event")
                if kind in ("labeled", "unlabeled") and ev.get("id"):
                    cur.execute("""INSERT INTO label_events (id, issue_number, label, action, actor, created_at)
                                   VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING""",
                                (ev["id"], n, ev["label"]["name"], kind, login(ev.get("actor")), ts(ev["created_at"])))
                elif kind == "commented" and ev.get("id"):
                    cur.execute("""INSERT INTO comments (id, issue_number, author, author_association, body,
                                                         created_at, updated_at)
                                   VALUES (%s, %s, %s, %s, %s, %s, %s)
                                   ON CONFLICT (id) DO UPDATE SET body = EXCLUDED.body, updated_at = EXCLUDED.updated_at""",
                                (ev["id"], n, login(ev.get("user") or ev.get("actor")), ev.get("author_association"),
                                 (ev.get("body") or "").replace("\x00", ""), ts(ev["created_at"]),
                                 ts(ev.get("updated_at"))))
        self.conn.commit()

    def ensure_issue(self, n: int) -> None:
        """Re-fetch a predicted issue that a full history reload removed."""
        if self.conn.execute("SELECT 1 FROM issues WHERE number = %s", (n,)).fetchone():
            return
        resp = self.client.get(f"{self.base}/issues/{n}")
        if resp is not None and "pull_request" not in resp.json():
            self.upsert_issue(resp.json())
            self.conn.commit()
            self.refresh_timeline(n)

    # -- local processing ----------------------------------------------------

    def parse_and_embed(self, numbers: list[int]) -> None:
        if not numbers:
            return
        specs = build_specs([dict(name=a, content=b, first_seen_at=c, last_seen_at=d) for a, b, c, d in
                             self.conn.execute("SELECT name, content, first_seen_at, last_seen_at FROM issue_templates")])
        rows = self.conn.execute("SELECT number, title, body, created_at FROM issues WHERE number = ANY(%s)",
                                 (numbers,)).fetchall()
        parsed = []
        for n, title, body, created in rows:
            out = parse_issue(title, body, specs, created)
            out["issue_number"] = n
            parsed.append(out)
        store_parsed(self.conn, parsed)
        from firstpass.embed import MODEL_NAME, embed_texts, max_tokens, token_lengths   # torch: load lazily
        texts = [p["clean_text"] for p in parsed]
        vecs = embed_texts(texts)
        lens = token_lengths(texts)
        limit = max_tokens()
        with self.conn.transaction(), self.conn.cursor() as cur:
            cur.executemany("""
                INSERT INTO issue_embeddings (issue_number, model, parse_version, embedding, truncated)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (issue_number) DO UPDATE SET model = EXCLUDED.model, parse_version = EXCLUDED.parse_version,
                  embedding = EXCLUDED.embedding, truncated = EXCLUDED.truncated, embedded_at = now()""",
                [(p["issue_number"], MODEL_NAME, p["parse_version"], v, ln > limit)
                 for p, v, ln in zip(parsed, vecs, lens)])
            cur.execute(FTS_SQL, ([p["issue_number"] for p in parsed],))

    # -- prediction ----------------------------------------------------------

    def predictable(self) -> list[str]:
        return [r[0] for r in self.conn.execute(
            "SELECT label FROM label_truth_stats WHERE rule = 'loose' AND predictable ORDER BY label")]

    def predict(self, n: int, cfg: dict, predictable: list[str]) -> dict | None:
        """Run the pipeline for one issue as of its creation time and store the result.
        Returns None (nothing stored, retried next poll) if the LLM budget/daily cap refuses."""
        number, title, created = self.conn.execute(
            "SELECT number, title, created_at FROM issues WHERE number = %s", (n,)).fetchone()
        p = self.conn.execute("""SELECT pymupdf_version, python_version, os, has_attachment, has_pdf,
                                        code_block_count, primary_error, traceback_signature, template, clean_text
                                 FROM parsed_issues WHERE issue_number = %s""", (n,)).fetchone()
        cols = ("pymupdf_version", "python_version", "os", "has_attachment", "has_pdf", "code_block_count",
                "primary_error", "traceback_signature", "template", "clean_text")
        parsed = dict(zip(cols, p))
        now = utcnow()
        nb = search(self.conn, n, k=10, mode="hybrid", as_of=created)
        cost, err, reply = 0.0, None, None
        try:
            r = self.llm.call(tag(label_request(self.conn, n, nb, predictable)), LabelOutput)
            cost += r.billed_usd
        except BudgetExceeded as e:
            self.log(f"  #{n}: skipped, {e}")
            return None
        except LLMError as e:
            r, err = None, f"labels: {e}"
        scores = r.parsed.scores() if r else {}
        fix = suggest_fixed(nb[:5], parsed["pymupdf_version"])
        plan = decide(cfg, n, label_scores=scores, label_evidence=label_evidence(r.parsed.labels, nb) if r else {},
                      missing_fields=predict_missing(parsed, title), template=parsed["template"], fix=fix,
                      duplicate_candidates=[c.number for c in nb[:5]])
        if plan.post and r is not None:
            req = tag(compose_request(plan, title, self.repo, None))
            try:
                c = self.llm.call(req, ComposeOutput)
                cost += c.billed_usd
                reply = c.parsed.text(req.context["order"]) + FOOTER
            except BudgetExceeded as e:
                self.log(f"  #{n}: composer skipped, {e}")
                return None
            except LLMError as e:
                err = f"composer: {e}"          # fail closed: nothing would be posted
        row = dict(issue_number=n, pipeline_version=PIPELINE_VERSION,
                   mode="live" if now - created <= LIVE_WINDOW else "backfill", as_of=created,
                   issue_created_at=created, title=title, label_scores=Jsonb(scores), plan=Jsonb(plan.as_dict()),
                   draft_reply=reply, post=bool(reply), neighbours=[c.number for c in nb], cost_usd=cost, error=err)
        cols_ = list(row)
        self.conn.execute(f"INSERT INTO shadow_predictions ({', '.join(cols_)}) VALUES "
                          f"({', '.join(['%s'] * len(cols_))}) ON CONFLICT (issue_number, pipeline_version) DO NOTHING",
                          [row[c] for c in cols_])
        self.conn.commit()
        return row

    # -- outcomes and scores -------------------------------------------------

    def maintainers(self) -> set[str]:
        m = {r[0] for r in self.conn.execute("SELECT login FROM maintainers")}
        m |= {r[0] for r in self.conn.execute(
            "SELECT DISTINCT author FROM comments WHERE author_association = ANY(%s)", (list(MAINTAINER_ASSOC),))}
        return {x for x in m if x and not is_bot(x)}

    def refresh_outcome(self, n: int, maint: set[str], classes: dict[str, str],
                        predictable: list[str] | None = None) -> dict | None:
        row = self.conn.execute("""SELECT number, author, created_at, state, state_reason, closed_at
                                   FROM issues WHERE number = %s""", (n,)).fetchone()
        if not row:
            return None
        issue = dict(zip(("number", "author", "created_at", "state", "state_reason", "closed_at"), row))
        events = [dict(id=i, label=l, action=a, actor=act, created_at=c) for i, l, a, act, c in self.conn.execute(
            "SELECT id, label, action, actor, created_at FROM label_events WHERE issue_number = %s ORDER BY created_at",
            (n,))]
        comments = self.conn.execute("""SELECT id, author, body, created_at FROM comments
                                        WHERE issue_number = %s ORDER BY created_at""", (n,)).fetchall()
        mc = [c for c in comments if c[1] in maint and c[1] != issue["author"]]
        first = mc[0] if mc else None
        horizon = issue["created_at"] + timedelta(days=TRUTH_DAYS)
        truth = labels_at_triage(issue, events, maint, classes, rule="loose",
                                 maintainer_comment_times=[c[3] for c in mc if c[3] <= horizon])
        mlabels = [e for e in events if e["action"] == "labeled" and e["actor"] in maint]
        times = [t for t in ([first[3]] if first else []) + [e["created_at"] for e in mlabels[:1]] +
                 ([issue["closed_at"]] if issue["closed_at"] else []) if t]
        asked = asked_fields(first[2]) if first else set()
        if any(canonical(e["label"]) == "example required" and e["created_at"] <= horizon for e in mlabels):
            asked.add("reproduction")
        out = dict(issue_number=n, first_action_at=min(times) if times else None,
                   first_reply_at=first[3] if first else None, first_reply_id=first[0] if first else None,
                   # label truth as in the backtest: predictable TRIAGE labels only
                   asked=sorted(asked), triage_labels=sorted(l for l in truth if predictable is None or l in predictable),
                   labels_added=sorted({canonical(e["label"]) or e["label"] for e in mlabels}),
                   state=issue["state"], state_reason=issue["state_reason"], closed_at=issue["closed_at"])
        cols = list(out)
        self.conn.execute(f"INSERT INTO shadow_outcomes ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) "
                          f"ON CONFLICT (issue_number) DO UPDATE SET "
                          + ", ".join(f"{c} = EXCLUDED.{c}" for c in cols[1:]) + ", refreshed_at = now()",
                          [out[c] for c in cols])
        return out

    def refresh_scores(self) -> int:
        maint = self.maintainers()
        classes = load_label_classes()
        predictable = self.predictable()
        now = utcnow()
        n_scored = 0
        preds = self.conn.execute("""SELECT p.id, p.issue_number, p.issue_created_at, p.plan
                                     FROM shadow_predictions p LEFT JOIN shadow_scores s ON s.prediction_id = p.id
                                     WHERE p.pipeline_version = %s AND (s.final IS NULL OR NOT s.final)""",
                                  (PIPELINE_VERSION,)).fetchall()
        for pid, n, created, plan in preds:
            out = self.refresh_outcome(n, maint, classes, predictable)
            sc = score_prediction(plan, created, out, now)
            if sc is None:
                continue
            self.conn.execute("""INSERT INTO shadow_scores (prediction_id, issue_number, final, reason, details)
                                 VALUES (%s, %s, %s, %s, %s)
                                 ON CONFLICT (prediction_id) DO UPDATE SET final = EXCLUDED.final,
                                   reason = EXCLUDED.reason, details = EXCLUDED.details, scored_at = now()""",
                              (pid, n, sc["final"], sc["reason"], Jsonb(sc["details"])))
            n_scored += 1
        self.conn.commit()
        return n_scored

    # -- one poll ------------------------------------------------------------

    def run_once(self, backfill_days: int | None = None) -> dict:
        t0 = utcnow()
        if self.state("predict_from") is None or backfill_days is not None:
            start = t0 - timedelta(days=backfill_days or 0)
            cur = self.state("predict_from")
            if cur is None or start.isoformat() < cur:
                self.set_state("predict_from", start.isoformat())
        predict_from = datetime.fromisoformat(self.state("predict_from"))
        for n, in self.conn.execute("SELECT issue_number FROM shadow_predictions").fetchall():
            self.ensure_issue(n)
        items = self.poll_issues()
        for it in items:
            self.upsert_issue(it)
        self.conn.commit()
        for it in items:
            self.refresh_timeline(it["number"])
        self.parse_and_embed([it["number"] for it in items])
        todo = [r[0] for r in self.conn.execute("""
            SELECT i.number FROM issues i
            WHERE i.created_at >= %s AND NOT EXISTS (
                SELECT 1 FROM shadow_predictions p WHERE p.issue_number = i.number AND p.pipeline_version = %s)
              AND EXISTS (SELECT 1 FROM parsed_issues x WHERE x.issue_number = i.number)
            ORDER BY i.created_at""", (predict_from, PIPELINE_VERSION))]
        made = []
        if todo:
            cfg = json.loads(POLICY_FILE.read_text())
            predictable = self.predictable()
            for n in todo:
                row = self.predict(n, cfg, predictable)
                if row is None:
                    break                       # budget or daily cap reached: try again next poll
                made.append(n)
                self.log(f"  #{n}: {'draft reply' if row['post'] else 'nothing to post'}"
                         f"{' (' + row['error'] + ')' if row['error'] else ''}, ${float(row['cost_usd']):.5f}")
        scored = self.refresh_scores()
        summary = dict(at=t0.isoformat(), updated_issues=len(items), predicted=made, pending=len(todo) - len(made),
                       scored=scored, github_calls=self.client.rate.calls,
                       github_remaining=self.client.rate.remaining,
                       llm_spent_today=round(self.llm.spent_today(), 4) if self.llm else None)
        self.set_state("last_run", summary)
        return summary
