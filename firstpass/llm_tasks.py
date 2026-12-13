"""Prompts, output schemas and validators for the two LLM tasks.

Both prompts are built from data visible at the query issue's creation time
only: the issue's own (current) text and parsed fields, plus candidates from
retrieve.search(as_of=created_at) with their labels/state as of that moment.
Issue numbers are not shown to the model (neighbours are S1.., candidates C1..)
so it cannot look issues up from memory by number.
"""

from __future__ import annotations

import re
from typing import Literal

import psycopg
from pydantic import BaseModel, Field, ValidationInfo, field_validator, model_validator

from firstpass.llm import Request

ISSUE_CHARS_LABELS = 6000
ISSUE_CHARS_DUPS = 4000
NEIGHBOUR_CHARS = 300
CANDIDATE_CHARS = 1500

# --------------------------------------------------------------------------
# Shared: issue text
# --------------------------------------------------------------------------


def issue_texts(conn: psycopg.Connection, numbers: list[int]) -> dict[int, dict]:
    rows = conn.execute("""
        SELECT i.number, i.title, i.created_at, p.clean_text, p.primary_error, p.pymupdf_version,
               p.mupdf_version, p.python_version, p.os, p.template, p.has_pdf, p.has_image,
               p.has_attachment, p.code_block_count
        FROM issues i LEFT JOIN parsed_issues p ON p.issue_number = i.number
        WHERE i.number = ANY(%s)""", (list(numbers),)).fetchall()
    keys = ["number", "title", "created_at", "clean_text", "primary_error", "pymupdf_version", "mupdf_version",
            "python_version", "os", "template", "has_pdf", "has_image", "has_attachment", "code_block_count"]
    return {r[0]: dict(zip(keys, r)) for r in rows}


def _clip(s: str | None, n: int) -> str:
    s = (s or "").strip()
    return s if len(s) <= n else s[:n].rstrip() + " [...truncated]"


def _body(t: dict) -> str:
    """clean_text without its first line when that line is the title (it already starts with it)."""
    text = t.get("clean_text") or ""
    first, _, rest = text.partition("\n")
    return rest.strip() if first.strip() == (t["title"] or "").strip() else text


def issue_block(t: dict, max_chars: int) -> str:
    fields = [("Filed", t["created_at"].date().isoformat()),
              ("Issue template", t.get("template") or "none"),
              ("PyMuPDF version", t.get("pymupdf_version")), ("MuPDF version", t.get("mupdf_version")),
              ("Python version", t.get("python_version")), ("OS", t.get("os")),
              ("Attachments", ", ".join(k for k, v in (("PDF", t.get("has_pdf")), ("image", t.get("has_image")))
                                        if v) or ("other" if t.get("has_attachment") else "none")),
              ("Code blocks", t.get("code_block_count")),
              ("Primary error", t.get("primary_error"))]
    meta = "\n".join(f"{k}: {v}" for k, v in fields if v not in (None, ""))
    return f"Title: {t['title']}\n{meta}\n\nBody:\n{_clip(_body(t), max_chars)}"


# --------------------------------------------------------------------------
# Task 1: labels
# --------------------------------------------------------------------------

LABEL_DESCRIPTIONS = {
    "bug": "A defect in PyMuPDF itself: the Python bindings, its own Python code, wrappers, packaging or "
           "installation of PyMuPDF behaving wrongly, where the fix belongs in the PyMuPDF repository.",
    "upstream bug": "A defect outside this package, typically in MuPDF (the C library PyMuPDF wraps): wrong "
                    "rendering, text extraction, font handling, PDF repair or crashes inside MuPDF code. The fix "
                    "goes into MuPDF (or another upstream project), not PyMuPDF.",
    "not a bug": "Reported as a problem but it is expected behaviour, user error, a misunderstanding of the API, "
                 "a problem with the user's file or environment, or it cannot be reproduced.",
    "enhancement": "A request for a new feature, option or API, or an improvement to existing behaviour.",
    "question": "A how-to or usage question asking for help, not reporting a defect or requesting a feature.",
    "documentation issue": "The documentation is wrong, missing, unclear or out of date (docs, docstrings, "
                           "examples).",
    "invalid": "Not a usable PyMuPDF issue: spam, empty or unintelligible, off-topic, or about a different project.",
}

LABELS_SYSTEM = """You triage new GitHub issues for PyMuPDF, the Python bindings for the MuPDF PDF/document library.
Your job: predict which triage labels a PyMuPDF maintainer will give this issue within its first week.

Labels you may use (use only these exact names):
{labels}

How maintainers use them:
- Most issues get exactly one of these labels; a few get two (for example "bug" plus "documentation issue").
- "bug" vs "upstream bug": both mean something is really broken. Choose "upstream bug" when the faulty behaviour
  is in MuPDF's C code (rendering, text/layout extraction, fonts, repairing damaged PDFs, crashes in MuPDF),
  "bug" when it is in PyMuPDF's Python layer. If you cannot tell, give both with split confidence.
- "not a bug" is common: many reports turn out to be expected behaviour, a misuse of the API, a broken input
  file or not reproducible. Consider it whenever the report describes a misunderstanding rather than a defect.
- A report can be filed with the bug template and still be a question or not a bug. Judge the content, not
  the template.

You also get up to 10 similar earlier issues with the labels maintainers had given them by the time this issue
was filed (labels may be missing if none had been applied yet). Use them as evidence of how maintainers label
similar reports, but decide for this issue on its own merits; similar topic does not mean same label.

Output: every label that plausibly applies, each with
- "confidence": your probability (0 to 1) that a maintainer applies this label within a week. Be calibrated:
  0.9 means you would be wrong about 1 time in 10. Omit labels below 0.1.
- "reason": one short sentence pointing to the evidence.
Return an empty list only if no label is at least 0.1 likely."""


def labels_system(predictable: list[str]) -> str:
    return LABELS_SYSTEM.format(labels="\n".join(f'- "{l}": {LABEL_DESCRIPTIONS.get(l, "")}' for l in predictable))


def labels_schema(predictable: list[str]) -> dict:
    return {"type": "object", "additionalProperties": False, "required": ["labels"],
            "properties": {"labels": {"type": "array", "items": {
                "type": "object", "additionalProperties": False, "required": ["label", "confidence", "reason"],
                "properties": {"label": {"type": "string", "enum": list(predictable)},
                               "confidence": {"type": "number"},
                               "reason": {"type": "string"}}}}}}


class LabelGuess(BaseModel):
    label: str
    confidence: float = Field(ge=0, le=1)
    reason: str

    @field_validator("label")
    @classmethod
    def _known(cls, v: str, info: ValidationInfo) -> str:
        allowed = (info.context or {}).get("labels")
        if allowed is not None and v not in allowed:
            raise ValueError(f"unknown label {v!r}")
        return v


class LabelOutput(BaseModel):
    labels: list[LabelGuess]

    def scores(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for g in self.labels:
            out[g.label] = max(out.get(g.label, 0.0), g.confidence)
        return out


def neighbour_lines(neighbours, texts: dict[int, dict]) -> str:
    if not neighbours:
        return "(no earlier issues found)"
    out = []
    for i, c in enumerate(neighbours, 1):
        labs = ", ".join(sorted(c.triage_labels)) or "none yet"
        extra = "; marked duplicate" if c.is_duplicate else ""
        sim = f"{c.vector_sim:.2f}" if c.vector_sim is not None else "n/a"
        out.append(f"[S{i}] similarity {sim}; filed {c.created_at.date().isoformat()}; {c.state}{extra}; "
                   f"labels: {labs}\nTitle: {c.title}\nExcerpt: {_clip(_body(texts.get(c.number, {'title': c.title})), NEIGHBOUR_CHARS)}")
    return "\n\n".join(out)


def label_request(conn: psycopg.Connection, number: int, neighbours, predictable: list[str]) -> Request:
    texts = issue_texts(conn, [number, *[c.number for c in neighbours]])
    return label_request_for(texts[number], neighbours, texts, predictable)


def label_request_for(new: dict, neighbours, texts: dict[int, dict], predictable: list[str]) -> Request:
    """Label request for a new issue given as a dict (issue_texts keys); used for issues outside the DB."""
    user = (f"<new_issue>\n{issue_block(new, ISSUE_CHARS_LABELS)}\n</new_issue>\n\n"
            f"<similar_earlier_issues>\n{neighbour_lines(neighbours, texts)}\n</similar_earlier_issues>\n\n"
            "Which labels will a maintainer apply to the new issue within a week?")
    return Request("labels", labels_system(predictable), user, labels_schema(predictable),
                   context={"labels": set(predictable)})


# --------------------------------------------------------------------------
# Task 2: duplicate rerank
# --------------------------------------------------------------------------

DUP_SYSTEM = """You help triage GitHub issues for PyMuPDF, the Python bindings for the MuPDF PDF/document library.
A new issue has just been filed. A search engine found up to 5 earlier issues that look similar. For each
candidate, estimate the probability that it is a DUPLICATE of the new issue.

Definition: the candidate is a duplicate if a PyMuPDF maintainer would close the new issue (or the candidate)
pointing to the other one, e.g. "duplicate of #N", "same as #N", "see #N, fixed there". That is the case when:
- both report the same problem or ask for the same feature, even with different wording, files or versions; or
- the candidate's fix, answer or explanation would resolve the new issue, so pointing the reporter to it is
  enough (for example the same misuse of an API that a maintainer already explained, or the same upstream
  MuPDF bug).
It is NOT a duplicate when the issues are only in the same area or share generic symptoms (a crash, "wrong
text", the same exception type, the same template) but need separate work or a separate answer.

Candidate state and labels are as of the new issue's filing date. Most new issues have no duplicate among the
candidates, but use the full 0-1 range: give a high probability when the evidence is specific (same function or
operation, same specific error message, same kind of input and same wrong behaviour), a middle value when it is
plausible but unclear, and a low value otherwise. Your probabilities should be calibrated.

For each candidate give:
- "probability": your probability (0 to 1) that a maintainer would treat the two as duplicates;
- "reason": one short sentence naming the deciding evidence.
Return exactly one entry per candidate id, in the order given."""


def dup_schema(ids: list[str]) -> dict:
    return {"type": "object", "additionalProperties": False, "required": ["candidates"],
            "properties": {"candidates": {"type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "required": ["id", "probability", "reason"],
                "properties": {"id": {"type": "string", "enum": ids},
                               "probability": {"type": "number"},
                               "reason": {"type": "string"}}}}}}


class DupScore(BaseModel):
    id: str
    probability: float = Field(ge=0, le=1)
    reason: str


class DupOutput(BaseModel):
    candidates: list[DupScore]

    @model_validator(mode="after")
    def _all_ids(self, info: ValidationInfo):
        ids = (info.context or {}).get("ids")
        got = [c.id for c in self.candidates]
        if ids is not None and sorted(set(got)) != sorted(ids):
            raise ValueError(f"expected one score per candidate {ids}, got {got}")
        return self


def candidate_block(i: int, c, t: dict) -> str:
    labs = ", ".join(sorted(c.labels)) or "none"
    extra = "; marked duplicate" if c.is_duplicate else ""
    fix = f"; fixed by a merged PR" if c.fixed_by_prs else ""
    return (f'<candidate id="C{i}">\nState: {c.state}{extra}{fix}; labels: {labs}\n'
            f"{issue_block(t, CANDIDATE_CHARS)}\n</candidate>")


def dup_request(conn: psycopg.Connection, number: int, candidates) -> Request:
    texts = issue_texts(conn, [number, *[c.number for c in candidates]])
    ids = [f"C{i}" for i in range(1, len(candidates) + 1)]
    cands = "\n\n".join(candidate_block(i, c, texts[c.number]) for i, c in enumerate(candidates, 1))
    user = (f"<new_issue>\n{issue_block(texts[number], ISSUE_CHARS_DUPS)}\n</new_issue>\n\n"
            f"<candidates>\n{cands}\n</candidates>\n\n"
            "For each candidate: the probability that a maintainer would treat it as a duplicate of the new issue.")
    return Request("dup_prob", DUP_SYSTEM, user, dup_schema(ids), max_tokens=3000, context={"ids": ids})


# --------------------------------------------------------------------------
# Reply composer
# --------------------------------------------------------------------------

COMPOSE_SYSTEM = """You write the text of firstpass's single comment on a new GitHub issue in the PyMuPDF repository.
firstpass is an automated triage assistant running in shadow mode; a maintainer always follows up.

You get a PLAN: a list of items, each with an id and the only facts you may use for it. Return:
- "greeting": one short thank-you sentence (no question, no promise);
- "items": exactly one entry per plan item id, each with one short, polite sentence for that item:
  - label item: "This may be <phrase> (similar: #N, #M)." using the item's phrase and its similar issues;
    leave out the brackets if the item has none. Do not say a label was or will be applied;
  - ask item: one polite request for exactly the information named in the item (nothing else);
  - fixed item: "This may already be fixed in <release> (see #N and the release notes: <link>)."
Your text is assembled in order and a fixed footer ("automated suggestions; please ignore if not helpful") is
added after it, so do not write a closing line, a sign-off, or anything about maintainers or next steps.

Hard rules: use ONLY the facts in each item. Do not mention any other issue number, version number, link,
function, cause, workaround or fix; do not ask for anything that is not an ask item; do not guess what the bug
is or promise anything; do not mention confidences or thresholds."""

ASK_KEYWORDS = {"pymupdf_version": r"version", "python_version": r"python", "os": r"operating system|\bos\b|platform",
                "reproduction": r"file|pdf|document", "error": r"error|traceback"}
_FORBIDDEN = re.compile(r"follow[- ]?up|maintainer|\b(applied|apply|added|assigned|tagged)\b.{0,20}\blabel|"
                        r"\blabel(ed|led)?\b.{0,20}\b(applied|added|assigned)", re.I)


def compose_schema(ids: list[str]) -> dict:
    return {"type": "object", "additionalProperties": False, "required": ["greeting", "items"],
            "properties": {"greeting": {"type": "string"},
                           "items": {"type": "array", "items": {
                               "type": "object", "additionalProperties": False, "required": ["id", "sentence"],
                               "properties": {"id": {"type": "string", "enum": ids},
                                              "sentence": {"type": "string"}}}}}}


_REF = re.compile(r"(?<![\w/])#(\d+)\b")
_VERS = re.compile(r"(?<![\w.])v?(\d+\.\d+(?:\.\d+){0,2})(?![\w.]*\d)")
_URL_RX = re.compile(r"https?://[^\s)\]>]+")


def _fact_problems(text: str, refs: set, versions: set, urls: set) -> list[str]:
    found_urls = {u.rstrip(".,") for u in _URL_RX.findall(text)}
    stripped = _URL_RX.sub(" ", text)
    out = []
    if bad := {int(x) for x in _REF.findall(stripped)} - refs:
        out.append(f"issue numbers not in the plan: {sorted(bad)}")
    if bad := set(_VERS.findall(stripped)) - versions:
        out.append(f"versions not in the plan: {sorted(bad)}")
    if bad := found_urls - urls:
        out.append(f"links not in the plan: {sorted(bad)}")
    if _FORBIDDEN.search(text):
        out.append("mentions maintainers/follow-up or claims a label was applied")
    return out


class ComposeItem(BaseModel):
    id: str
    sentence: str


class ComposeOutput(BaseModel):
    greeting: str
    items: list[ComposeItem]

    @model_validator(mode="after")
    def _only_plan_facts(self, info: ValidationInfo):
        """Each sentence may use only its own item's facts; questions only in ask items."""
        ctx = info.context or {}
        spec = ctx.get("items", {})
        problems = []
        if ctx and sorted(i.id for i in self.items) != sorted(spec):
            problems.append(f"expected items {sorted(spec)}, got {[i.id for i in self.items]}")
        title = ctx.get("title_facts", {"refs": [], "versions": []})
        g = self.greeting
        if "?" in g or len(g.split()) > 20:
            problems.append("greeting must be one short sentence without a question")
        problems += [f"greeting: {p}" for p in _fact_problems(g, set(title["refs"]), set(title["versions"]), set())]
        for it in self.items:
            sp = spec.get(it.id)
            if sp is None:
                continue
            t = it.sentence
            ps = _fact_problems(t, set(sp["refs"]) | set(title["refs"]), set(sp["versions"]) | set(title["versions"]),
                                set(sp["urls"]))
            if sp["kind"] != "ask" and "?" in t:
                ps.append("question outside an ask item")
            if sp["kind"] == "ask":
                if not re.search(ASK_KEYWORDS[sp["field"]], t, re.I):
                    ps.append(f"does not ask for {sp['field']}")
                if t.count("?") > 1:
                    ps.append("more than one question")
            if len(t.split()) > 45:
                ps.append("sentence too long")
            problems += [f"{it.id}: {p}" for p in ps]
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def text(self, order: list[str]) -> str:
        by = {i.id: i.sentence.strip() for i in self.items}
        asks = [by[k] for k in order if k.startswith("A")]
        parts = [self.greeting.strip()] + [by[k] for k in order if k.startswith("L")]
        if len(asks) == 1:
            parts.append(asks[0])
        elif asks:
            parts.append("\n" + "\n".join(f"- {a}" for a in asks) + "\n")
        parts += [by[k] for k in order if k.startswith("F")]
        return " ".join(p for p in parts if p).replace(" \n", "\n").strip()


LABEL_PHRASES = {"bug": "a bug report", "enhancement": "a feature request", "question": "a usage question",
                 "not a bug": "expected behaviour rather than a bug", "documentation issue": "a documentation issue",
                 "invalid": "not a valid PyMuPDF report"}
FOOTER = "\n\n<sub>Automated suggestions by firstpass; please ignore if not helpful.</sub>"


def release_url(repo: str, tag: str) -> str:
    return f"https://github.com/{repo}/releases/tag/{tag}"


def compose_request(plan, title: str, repo: str, release_tags: dict[str, str] | None = None) -> Request:
    """`plan` is a policy.Plan; release_tags maps a release version to its exact GitHub tag.
    Items: L1.. labels, A1.. asks, F1 fixed-in; the comment is assembled in that order (ComposeOutput.text)."""
    lines, items = [], {}
    for i, l in enumerate(plan.labels, 1):
        sim = ", ".join(f"#{n}" for n in l["similar"])
        phrase = LABEL_PHRASES.get(l["label"], f"a `{l['label']}` report")
        items[f"L{i}"] = dict(kind="label", refs=list(l["similar"]), versions=[], urls=[])
        lines.append(f'[L{i}] label item: phrase "{phrase}"; ' +
                     (f"similar earlier issues: {sim}" if sim else "no similar issues"))
    for i, m in enumerate(plan.missing, 1):
        items[f"A{i}"] = dict(kind="ask", field=m["field"], refs=[], versions=[], urls=[])
        lines.append(f"[A{i}] ask item: ask the reporter for: {m['name']}")
    if plan.fixed_in:
        f = plan.fixed_in
        tag = (release_tags or {}).get(f["release"], f["release"])
        url = release_url(repo, tag)
        vers = sorted({f["release"], tag} | ({f["reporter_version"]} if f["reporter_version"] else set()))
        items["F1"] = dict(kind="fixed", refs=[f["source_issue"]], versions=vers, urls=[url])
        lines.append(f"[F1] fixed item: release {f['release']}; the similar issue #{f['source_issue']} was fixed in "
                     f"it; the reporter uses {f['reporter_version']}; release notes: {url}")
    title_facts = dict(refs=sorted(int(x) for x in _REF.findall(title)), versions=sorted(set(_VERS.findall(title))))
    user = (f"<issue_title>{title}</issue_title>\n\n<plan>\n" + "\n".join(lines) + "\n</plan>\n\n"
            "Write the greeting and one sentence per item.")
    return Request("compose", COMPOSE_SYSTEM, user, compose_schema(list(items)), max_tokens=1500,
                   context=dict(items=items, title_facts=title_facts, order=list(items)))
