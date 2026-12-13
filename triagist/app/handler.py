"""What the app does with one `issues.opened` event. All the safety rails live here.

1. Repo not in ALLOWED_REPOS (or protected) -> ignored, nothing stored, no GitHub or LLM call.
2. Opened by a bot, or a pull request -> ignored.
3. Claim (repo, number) in app_issues with INSERT ... ON CONFLICT DO NOTHING. If the row
   already exists (a redelivery, a second server, an earlier run in any mode) -> skipped. A
   crash after the claim leaves the row behind, so the issue is never retried: at most one
   comment, ever.
4. Run the pipeline (LLM calls under the app's own daily cap). Budget refused -> nothing posted.
5. Mode `shadow` (default) -> store the draft only. Mode `suggest` and the policy found
   something -> GET the issue's comments; if the app already commented (bot login or hidden
   marker), store `already_commented`; else POST one comment.
"""

from __future__ import annotations

from datetime import datetime
from typing import Callable

import psycopg
from psycopg.types.json import Jsonb

from triagist.app.config import AppConfig
from triagist.app.pipeline import LEGACY_MARKERS, MARKER, Draft


def is_bot_user(u: dict | None) -> bool:
    u = u or {}
    return u.get("type") == "Bot" or (u.get("login") or "").endswith("[bot]")


def ours(comment: dict, bot_login: str | None) -> bool:
    body = comment.get("body") or ""
    return any(m in body for m in (MARKER, *LEGACY_MARKERS)) or bool(
        bot_login and (comment.get("user") or {}).get("login", "").lower() == bot_login.lower())


class Handler:
    def __init__(self, cfg: AppConfig, *, connect: Callable[[], psycopg.Connection], github, pipeline,
                 bot_login: str | None = None, log=print):
        self.cfg, self.connect, self.github, self.pipeline = cfg, connect, github, pipeline
        self.bot_login, self.log = bot_login, log

    # -- persistence -----------------------------------------------------------

    @staticmethod
    def record_delivery(conn, delivery: str | None, event: str, action: str | None, repo: str | None,
                        number: int | None) -> bool:
        """False if this delivery id was seen before (GitHub redelivery)."""
        if not delivery:
            return True
        cur = conn.execute("""INSERT INTO app_deliveries (delivery_id, event, action, repo, issue_number)
                              VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                           (delivery, event, action, repo, number))
        conn.commit()
        return cur.rowcount == 1

    @staticmethod
    def set_outcome(conn, delivery: str | None, outcome: str) -> None:
        if delivery:
            conn.execute("UPDATE app_deliveries SET outcome = %s WHERE delivery_id = %s", (outcome, delivery))
            conn.commit()

    @staticmethod
    def claim(conn, repo: str, number: int, mode: str, title: str, created: datetime) -> bool:
        cur = conn.execute("""INSERT INTO app_issues (repo, issue_number, mode, status, title, issue_created_at)
                              VALUES (%s, %s, %s, 'claimed', %s, %s) ON CONFLICT DO NOTHING""",
                           (repo.lower(), number, mode, title, created))
        conn.commit()
        return cur.rowcount == 1

    @staticmethod
    def finish(conn, repo: str, number: int, status: str, draft: Draft | None = None, **extra) -> None:
        vals = dict(status=status, **extra)
        if draft is not None:
            vals.update(pipeline_version=draft.pipeline_version, label_scores=Jsonb(draft.label_scores),
                        plan=Jsonb(draft.plan), draft_reply=draft.reply, neighbours=draft.neighbours,
                        cost_usd=draft.cost_usd, error=draft.error)
        sets = ", ".join(f"{k} = %s" for k in vals)
        conn.execute(f"UPDATE app_issues SET {sets}, updated_at = now() WHERE repo = %s AND issue_number = %s",
                     [*vals.values(), repo.lower(), number])
        conn.commit()

    # -- the event ---------------------------------------------------------------

    def handle_issue_opened(self, payload: dict, delivery: str | None = None) -> str:
        repo = payload["repository"]["full_name"]
        issue = payload["issue"]
        n = issue["number"]
        with self.connect() as conn:
            outcome = self._handle(conn, payload, repo, issue, n, delivery)
            self.set_outcome(conn, delivery, outcome)
        self.log(f"{repo}#{n}: {outcome}")
        return outcome

    def _handle(self, conn, payload, repo, issue, n, delivery) -> str:
        if not self.cfg.allowed(repo):
            return "ignored: repo not allowed"
        if not self.record_delivery(conn, delivery, "issues", payload.get("action"), repo, n):
            return "ignored: duplicate delivery"
        if "pull_request" in issue:
            return "ignored: pull request"
        if is_bot_user(issue.get("user")):
            return "ignored: opened by a bot"
        mode = self.cfg.mode(repo)
        created = datetime.fromisoformat(issue["created_at"].replace("Z", "+00:00"))
        if not self.claim(conn, repo, n, mode, issue.get("title"), created):
            return "skipped: already handled"
        try:
            draft = self.pipeline(conn, number=n, title=issue.get("title") or "", body=issue.get("body"),
                                  created=created, repo=repo)
        except Exception as e:                     # fail closed; the claim stays, so no retry/no post
            conn.rollback()
            self.finish(conn, repo, n, "error", error=f"pipeline: {type(e).__name__}: {e}"[:500])
            return "error: pipeline"
        if draft is None:
            self.finish(conn, repo, n, "budget", error="LLM budget or daily cap reached")
            return "skipped: LLM cap"
        if mode != "suggest":
            self.finish(conn, repo, n, "stored", draft)
            return "stored (shadow mode)"
        if not draft.reply:
            self.finish(conn, repo, n, "silent", draft)
            return "silent: nothing passed the policy"
        try:
            gh = self.github.installation_client(payload["installation"]["id"], repo)
            if any(ours(c, self.bot_login) for c in gh.get_issue_comments(repo, n)):
                self.finish(conn, repo, n, "already_commented", draft)
                return "skipped: already commented"
            c = gh.post_issue_comment(repo, n, draft.reply)
        except Exception as e:
            self.finish(conn, repo, n, "error", draft, error=f"github: {type(e).__name__}: {e}"[:500])
            return "error: github"
        self.finish(conn, repo, n, "posted", draft, comment_id=c.get("id"), comment_url=c.get("html_url"))
        return "posted"
