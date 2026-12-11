"""Prompts, output schemas and validators for the two LLM tasks.

Both prompts are built from data visible at the query issue's creation time
only: the issue's own (current) text and parsed fields, plus candidates from
retrieve.search(as_of=created_at) with their labels/state as of that moment.
Issue numbers are not shown to the model (neighbours are S1.., candidates C1..)
so it cannot look issues up from memory by number.
"""

from __future__ import annotations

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
    user = (f"<new_issue>\n{issue_block(texts[number], ISSUE_CHARS_LABELS)}\n</new_issue>\n\n"
            f"<similar_earlier_issues>\n{neighbour_lines(neighbours, texts)}\n</similar_earlier_issues>\n\n"
            "Which labels will a maintainer apply to the new issue within a week?")
    return Request("labels", labels_system(predictable), user, labels_schema(predictable),
                   context={"labels": set(predictable)})


# --------------------------------------------------------------------------
# Task 2: duplicate rerank
# --------------------------------------------------------------------------

DUP_SYSTEM = """You help triage GitHub issues for PyMuPDF, the Python bindings for the MuPDF PDF/document library.
A new issue has just been filed. A search engine found up to 5 earlier issues that look similar. For each
candidate, decide how it relates to the new issue:

- "same_root_cause": the new issue reports the same underlying problem or request as the candidate, so a
  maintainer would close the new one as a duplicate of it (or the candidate's fix/answer would fully resolve the
  new one). Different wording, different files or a different PyMuPDF version can still be the same root cause.
- "related": same area or similar symptoms (for example both about text extraction or the same function), but
  probably a different underlying cause, or only partly overlapping.
- "different": a different problem; the similarity is superficial (shared words, generic errors, the same
  template).

Be strict with "same_root_cause": most new issues are NOT duplicates, and a false duplicate claim wastes the
reporter's and the maintainer's time. Generic symptoms alone (a crash, "wrong text", a segfault, the same
exception type) are not enough; look for the same function or operation, the same specific error, the same kind
of input and the same wrong behaviour. Candidate state and labels are as of the new issue's filing date.

For each candidate give:
- "verdict": one of the three values above;
- "confidence": your probability (0 to 1) that the verdict is correct;
- "reason": one sentence naming the deciding evidence.
Return exactly one entry per candidate id, in the order given."""

DUP_VERDICTS = ("same_root_cause", "related", "different")


def dup_schema(ids: list[str]) -> dict:
    return {"type": "object", "additionalProperties": False, "required": ["candidates"],
            "properties": {"candidates": {"type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "required": ["id", "verdict", "confidence", "reason"],
                "properties": {"id": {"type": "string", "enum": ids},
                               "verdict": {"type": "string", "enum": list(DUP_VERDICTS)},
                               "confidence": {"type": "number"},
                               "reason": {"type": "string"}}}}}}


class DupVerdict(BaseModel):
    id: str
    verdict: Literal["same_root_cause", "related", "different"]
    confidence: float = Field(ge=0, le=1)
    reason: str


class DupOutput(BaseModel):
    candidates: list[DupVerdict]

    @model_validator(mode="after")
    def _all_ids(self, info: ValidationInfo):
        ids = (info.context or {}).get("ids")
        got = [c.id for c in self.candidates]
        if ids is not None and sorted(set(got)) != sorted(ids):
            raise ValueError(f"expected one verdict per candidate {ids}, got {got}")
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
            "For each candidate: same_root_cause, related or different?")
    return Request("dup_rerank", DUP_SYSTEM, user, dup_schema(ids), max_tokens=3000, context={"ids": ids})
