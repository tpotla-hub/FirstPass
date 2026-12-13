"""The shadow-mode pipeline (hybrid search, LLM labels, analyzers, policy, composer) for an issue
that is not in the knowledge-base database: a new issue in an installed repo.

The knowledge base is KB_REPO's history in Postgres. Search runs as of the new issue's creation
time. Similar issues are cited as KB_REPO#N when the comment goes to a different repo, so GitHub
links them to the right place.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime

import psycopg

from triagist.analyzers import predict_missing, suggest_fixed
from triagist.llm import LLM, BudgetExceeded, LLMError
from triagist.llm_tasks import (FOOTER, ComposeOutput, LabelOutput, compose_request, issue_texts,
                                 label_request_for)
from triagist.parse import build_specs, parse_issue
from triagist.policy import decide, label_evidence
from triagist.retrieve import query_for_text, search
from triagist.shadow import PIPELINE_VERSION, POLICY_FILE

APP_PURPOSE = "app_"
MARKER = "<!-- triagist -->"           # hidden; lets the app recognise its own comment
LEGACY_MARKERS = ("<!-- firstpass -->",)  # comments posted before the rename still count as ours
_REF = re.compile(r"(?<![\w/])#(\d+)\b")
ISSUE_KEYS = ("clean_text", "primary_error", "pymupdf_version", "mupdf_version", "python_version", "os",
              "template", "has_pdf", "has_image", "has_attachment", "code_block_count")


@dataclass
class Draft:
    plan: dict
    reply: str | None                  # full comment body, or None = stay silent
    label_scores: dict = field(default_factory=dict)
    neighbours: list[int] = field(default_factory=list)
    cost_usd: float = 0.0
    error: str | None = None
    pipeline_version: str = PIPELINE_VERSION


def tag(req):
    """App requests count against the app's own daily cap (purpose prefix; not part of the cache key)."""
    req.purpose = APP_PURPOSE + req.purpose
    return req


def qualify_refs(text: str, refs: set[int], kb_repo: str, install_repo: str) -> str:
    """#N -> kb_repo#N for knowledge-base issues cited in a comment posted to another repo."""
    if kb_repo.lower() == install_repo.lower():
        return text
    return _REF.sub(lambda m: f"{kb_repo}#{m.group(1)}" if int(m.group(1)) in refs else m.group(0), text)


def comment_body(reply_text: str) -> str:
    return reply_text + FOOTER + "\n" + MARKER


class Pipeline:
    def __init__(self, kb_repo: str, llm: LLM):
        self.kb_repo, self.llm = kb_repo, llm
        self._cfg = self._predictable = None

    def _load(self, conn: psycopg.Connection):
        if self._cfg is None:
            self._cfg = json.loads(POLICY_FILE.read_text())
            self._predictable = [r[0] for r in conn.execute(
                "SELECT label FROM label_truth_stats WHERE rule = 'loose' AND predictable ORDER BY label")]
        return self._cfg, self._predictable

    def __call__(self, conn: psycopg.Connection, *, number: int, title: str, body: str | None, created: datetime,
                 repo: str) -> Draft | None:
        """None = the LLM budget or daily cap refused: nothing is posted (fail closed)."""
        cfg, predictable = self._load(conn)
        specs = build_specs([dict(name=a, content=b, first_seen_at=c, last_seen_at=d) for a, b, c, d in
                             conn.execute("SELECT name, content, first_seen_at, last_seen_at FROM issue_templates")])
        p = parse_issue(title, body or "", specs, created)
        nb = search(conn, query_for_text(conn, title, body or ""), k=10, mode="hybrid", as_of=created)
        new = dict(number=None, title=title, created_at=created, **{k: p.get(k) for k in ISSUE_KEYS})
        texts = issue_texts(conn, [c.number for c in nb])
        cost, err = 0.0, None
        try:
            r = self.llm.call(tag(label_request_for(new, nb, texts, predictable)), LabelOutput)
            cost += r.billed_usd
        except BudgetExceeded:
            return None
        except LLMError as e:
            r, err = None, f"labels: {e}"
        scores = r.parsed.scores() if r else {}
        plan = decide(cfg, number, label_scores=scores,
                      label_evidence=label_evidence(r.parsed.labels, nb) if r else {},
                      missing_fields=predict_missing(p, title), template=p["template"],
                      fix=suggest_fixed(nb[:5], p["pymupdf_version"]),
                      duplicate_candidates=[c.number for c in nb[:5]])
        reply = None
        if plan.post and r is not None:
            req = tag(compose_request(plan, title, self.kb_repo, None))
            try:
                c = self.llm.call(req, ComposeOutput)
                cost += c.billed_usd
                refs = {n for it in req.context["items"].values() for n in it["refs"]}
                reply = comment_body(qualify_refs(c.parsed.text(req.context["order"]), refs, self.kb_repo, repo))
            except BudgetExceeded:
                return None
            except LLMError as e:
                err = f"composer: {e}"          # fail closed: nothing is posted
        return Draft(plan=plan.as_dict(), reply=reply, label_scores=scores, neighbours=[c.number for c in nb],
                     cost_usd=cost, error=err)
