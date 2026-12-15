"""Build the dashboard "view": a plain, JSON-friendly dict that public_dashboard/triagist_view.py renders.

Used by the local dashboard (app/dashboard.py, live) and by the public snapshot export
(scripts/export_snapshot.py, which keeps only allowlisted fields; see triagist/snapshot.py).

View fields:
  repo, pipeline, budget, daily_cap, spent, shadow_today,
  status {has_run, last_poll_at, github_remaining, last_list_status}           (live only)
  issues [ {issue_number, title, url, mode, issue_created_at, predicted_at, post, draft_reply, error, cost_usd,
            plan {labels [{label, confidence, similar}], missing [{field, name}], skipped [str]},
            maintainer {first_reply_at, first_reply_url, asked, labels_added, state, state_reason},
            score {final, details} | None} ]                                    newest first
  summary   running shadow metrics (triagist.shadow.summarize) or None
  tables    backtest tables (triagist_view.backtest_tables)
  llm_calls [ {day, purpose, calls, cost, input_tokens, output_tokens} ]
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone

from triagist.config import PROJECT_ROOT, get_settings
from triagist.db import connect
from triagist.shadow import DAILY_CAP_USD, PIPELINE_VERSION, SHADOW_PURPOSE, summarize

sys.path.insert(0, str(PROJECT_ROOT / "public_dashboard"))
from triagist_view import backtest_tables  # noqa: E402  (shared with the public app, no triagist imports)

RESULTS = PROJECT_ROOT / "results"
BUDGET_USD = 3.00


def iso(t) -> str | None:
    return t.isoformat() if t is not None else None


def results(name: str) -> dict | None:
    p = RESULTS / name
    return json.loads(p.read_text()) if p.exists() else None


def _rows(conn, sql: str, params: tuple = ()) -> list[dict]:
    cur = conn.execute(sql, params)
    cols = [c.name for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def build_view() -> dict:
    repo = get_settings().target_repo
    issue_url = f"https://github.com/{repo}/issues/"
    with connect(vector=False) as conn:
        feed = _rows(conn, """
            SELECT p.id, p.issue_number, p.title, p.mode, p.predicted_at, p.issue_created_at, p.plan, p.draft_reply,
                   p.post, p.error, p.cost_usd, o.first_action_at, o.first_reply_at, o.first_reply_id, o.asked,
                   o.triage_labels, o.labels_added, o.state, o.state_reason, s.final, s.reason, s.details
            FROM shadow_predictions p
            LEFT JOIN shadow_outcomes o ON o.issue_number = p.issue_number
            LEFT JOIN shadow_scores s ON s.prediction_id = p.id
            WHERE p.pipeline_version = %s
            ORDER BY p.issue_created_at DESC""", (PIPELINE_VERSION,))
        state = {r["key"]: r["value"] for r in _rows(conn, "SELECT key, value FROM shadow_state")}
        calls = _rows(conn, """
            SELECT date_trunc('day', called_at) AS day, purpose, count(*) AS calls, sum(cost_usd)::float AS cost,
                   sum(input_tokens + cache_read_input_tokens + cache_creation_input_tokens) AS input_tokens,
                   sum(output_tokens) AS output_tokens
            FROM llm_calls GROUP BY 1, 2 ORDER BY 1""")

    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    spent = float(sum(c["cost"] for c in calls))
    shadow_today = float(sum(c["cost"] for c in calls if c["day"] >= today and c["purpose"].startswith(SHADOW_PURPOSE)))

    issues = []
    for r in feed:
        plan = r["plan"] or {}
        issues.append(dict(
            issue_number=r["issue_number"], title=r["title"], url=f"{issue_url}{r['issue_number']}", mode=r["mode"],
            issue_created_at=iso(r["issue_created_at"]), predicted_at=iso(r["predicted_at"]),
            post=bool(r["post"]), draft_reply=r["draft_reply"], error=r["error"],
            cost_usd=float(r["cost_usd"]) if r["cost_usd"] is not None else None,
            plan=dict(labels=plan.get("labels", []), missing=plan.get("missing", []), skipped=plan.get("skipped", [])),
            maintainer=dict(
                first_reply_at=iso(r["first_reply_at"]),
                first_reply_url=(f"{issue_url}{r['issue_number']}#issuecomment-{int(r['first_reply_id'])}"
                                 if r["first_reply_id"] is not None else None),
                asked=r["asked"] or [], labels_added=r["labels_added"] or [], state=r["state"],
                state_reason=r["state_reason"]),
            score=dict(final=bool(r["final"]), details=r["details"]) if r["details"] is not None else None,
        ))
    scored = [i["score"] for i in issues if i["score"]]

    last = state.get("last_run", {})
    lst = state.get("issues_list", {})
    replies = results("replies.json")
    return dict(
        repo=repo, pipeline=PIPELINE_VERSION.split(" ")[0], budget=BUDGET_USD, daily_cap=DAILY_CAP_USD,
        spent=spent, shadow_today=shadow_today,
        status=dict(has_run=bool(last), last_poll_at=last.get("at"), github_remaining=last.get("github_remaining", "–"),
                    last_list_status=lst.get("last_status", "–")),
        issues=issues,
        summary=summarize(scored) if scored else None,
        tables=backtest_tables(results("backtest_loose.json"), results("llm_labels_loose.json"),
                               results("llm_duplicates.json"), results("analyzers.json"), replies),
        llm_calls=[dict(day=c["day"].strftime("%Y-%m-%d"), purpose=c["purpose"], calls=int(c["calls"]),
                        cost=float(c["cost"]), input_tokens=int(c["input_tokens"]),
                        output_tokens=int(c["output_tokens"])) for c in calls],
    )
