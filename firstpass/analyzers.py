"""Rule-based analyzers (no LLM): missing information and "may already be fixed in a release".

Both use only what is known at the issue's creation time:
- missing info reads the parser's fields (current issue text; see README limitations);
- fixed-in reads the top-5 hybrid neighbours and their fix releases as of creation
  (retrieve.search / facts_as_of only return releases published before as_of).

Ground truth comes from maintainer comments. Comment text is stripped of code blocks,
inline code and quoted lines first, so code samples ("print(fitz.__doc__)") and quoted
reporter text do not count as a request.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

import psycopg

# --------------------------------------------------------------------------
# Versions
# --------------------------------------------------------------------------

_VNUM = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?(?:\.(\d+))?")


def vkey(v: str | None) -> tuple[int, ...] | None:
    """'1.24.10' -> (1, 24, 10, 0); None if no version number."""
    m = _VNUM.search(v or "")
    return tuple(int(x or 0) for x in m.groups()) if m else None


# --------------------------------------------------------------------------
# Comment cleaning
# --------------------------------------------------------------------------

_FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,}).*?(^[ \t]*\1[ \t]*$|\Z)", re.M | re.S)
_INLINE = re.compile(r"`[^`\n]*`")
_QUOTE = re.compile(r"^[ \t]*>.*$", re.M)
_EMAIL_TAIL = re.compile(r"^On .{5,80} wrote:.*", re.M | re.S)   # replies by email quote the thread


def prose(text: str | None) -> str:
    t = text or ""
    t = _FENCE.sub(" ", t)
    t = _EMAIL_TAIL.sub(" ", t)
    t = _QUOTE.sub(" ", t)
    t = _INLINE.sub(" ", t)
    return t


# --------------------------------------------------------------------------
# Missing information
# --------------------------------------------------------------------------

MISSING_FIELDS = ("pymupdf_version", "python_version", "os", "reproduction", "error")
FIELD_NAMES = {"pymupdf_version": "PyMuPDF version", "python_version": "Python version", "os": "operating system",
               "reproduction": "sample file (the PDF/document the report is about)",
               "error": "full error message / traceback"}

# Phrases that mean the issue is about a failure (so an error message is expected).
_FAILURE = re.compile(r"\b(error|exception|crash\w*|segfault|segmentation fault|traceback|fails?|failed|failing|"
                      r"raises?|throws?|abort\w*)\b", re.I)


# The report is about a particular file ("this PDF", "my document") ...
_SPECIFIC_FILE = re.compile(r"\b(this|my|the|a|attached|specific|certain|some) (pdf|file|document)s?\b", re.I)


def needs_file(p: dict) -> bool:
    """... but no PDF/document is attached. Chosen over "no attachment and no code" because
    maintainers mostly ask for the file itself (see REPRO_VARIANTS in run_analyzers)."""
    return not p.get("has_pdf") and bool(_SPECIFIC_FILE.search(p.get("clean_text") or ""))


def predict_missing(p: dict, title: str) -> set[str]:
    """Fields a bug report lacks, from the parser row `p` (parsed_issues columns)."""
    out = set()
    if not p.get("pymupdf_version"):
        out.add("pymupdf_version")
    if not p.get("python_version"):
        out.add("python_version")
    if not p.get("os"):
        out.add("os")
    if needs_file(p):
        out.add("reproduction")
    # Only ask for the error when the report talks about one but shows none.
    if not p.get("primary_error") and not p.get("traceback_signature") and \
            _FAILURE.search(f"{title}\n{p.get('clean_text') or ''}"):
        out.add("error")
    return out


_ASK = r"(provide|attach|send|share|upload|post|give|include|need|require|tell|let (me|us) know|specify|state|mention|report|paste|show)"
TRUTH_ASK = {
    "pymupdf_version": re.compile(
        rf"(which|what) (pymupdf |fitz |mupdf )?version|{_ASK}\b.{{0,50}}\b(pymupdf|fitz) version|"
        rf"{_ASK}\b.{{0,30}}\byour version|version (are|do) you|version info", re.I),
    "python_version": re.compile(rf"(which|what) python( version)?\b|{_ASK}\b.{{0,50}}\bpython version", re.I),
    "os": re.compile(rf"(which|what) (os|operating system|platform)\b|{_ASK}\b.{{0,50}}\b(operating system|\bos\b|"
                     rf"platform)\b", re.I),
    "reproduction": re.compile(
        rf"{_ASK}\b.{{0,40}}\b(pdf|file|document|example|reproduc\w*|script|code|snippet)\b|"
        r"\b(reproduc\w+|sample|example|minimal|complete|full|runnable) (pdf|file|document|code|script|program|snippet)|"
        r"\b(cannot|can't|can not|could not|couldn't|unable to) (reproduce|replicate)", re.I),
    "error": re.compile(
        rf"{_ASK}\b.{{0,30}}\b(full |complete |whole |entire )?(traceback|error message|error output|stack ?trace)|"
        r"\b(full|complete|whole|entire) (traceback|error|stack ?trace)|\b(what|which) (error|exception)", re.I),
}
TRUTH_LABELS = {"example required": "reproduction"}   # maintainer-applied LIFECYCLE label ≈ an ask


def asked_fields(comment: str) -> set[str]:
    t = prose(comment)
    return {f for f, rx in TRUTH_ASK.items() if rx.search(t)}


# --------------------------------------------------------------------------
# Fixed in a release
# --------------------------------------------------------------------------

_V = r"v?(\d+\.\d+(?:\.\d+){0,2})"
_PFX = r"(?:the )?(?:recently released |latest |current |new )?(?:pymupdf[- ]?|version |release |v)?"
_FIXED_IN = re.compile(rf"\b(fixed|solved|resolved|corrected|addressed|repaired|works|working|ok|fine) (already )?"
                       rf"(in|with|since|as of|by|using|under) {_PFX}{_V}", re.I)
_NOT_ANYMORE = re.compile(rf"\b(does not|doesn't|did not|didn't|no longer|cannot|can't|could not|couldn't) "
                          rf"(occur|happen|appear|reproduce|show)\w*\b.{{0,40}}\b(with|in|using|under) {_PFX}{_V}", re.I)
_UPGRADE_TO = re.compile(rf"\b(upgrade|update|switch|move) (to|your pymupdf to|pymupdf to) {_PFX}{_V}", re.I)
_RELEASE_LINK = re.compile(rf"releases/tag/{_V}", re.I)
_UPGRADE_GENERIC = re.compile(
    r"\b(upgrade|update) (your )?(pymupdf|fitz|to (the |a )?(latest|newest|current|newer|more recent))|"
    r"\b(try|use|install) (the |a )?(latest|newest|current|newer|more recent) (version|release|pymupdf)|"
    r"\b(fixed|solved|resolved) in (a |the )?(newer|later|latest|current|more recent) (version|release)", re.I)
_FUTURE = re.compile(r"\b(will be|next|upcoming|forthcoming|coming|future|not yet)\b", re.I)


def fixed_truth(comment: str, issue_created: datetime, release_dates: dict[tuple, datetime]) -> str | None:
    """'specific' if the comment points to a release published before the issue was created
    ("fixed in 1.24.2", "upgrade to 1.24.2", a release link); 'generic' for "upgrade to the latest
    version" without a number; None otherwise. Sentences talking about a future/next release are
    skipped (that is a new fix, not an existing one)."""
    kind = None
    for sent in re.split(r"(?<=[.!?\n])\s+", prose(comment)):
        if _FUTURE.search(sent):
            continue
        for rx in (_FIXED_IN, _NOT_ANYMORE, _UPGRADE_TO, _RELEASE_LINK):
            for m in rx.finditer(sent):
                rel = release_dates.get(vkey(m.groups()[-1]))
                if rel is not None and rel < issue_created:
                    return "specific"
        if _UPGRADE_GENERIC.search(sent):
            kind = "generic"
    return kind


@dataclass
class FixSuggestion:
    release: str            # suggested release tag (oldest qualifying fix release)
    source_issue: int       # the similar earlier issue that was fixed in it
    rank: int               # its rank in the hybrid top 5 (1-based)
    reporter_version: str | None


def suggest_fixed(candidates, reporter_version: str | None, require_version: bool = True) -> FixSuggestion | None:
    """First (most similar) candidate with a fix release newer than the reporter's version.
    `candidates` come from retrieve.search(as_of=created), so fixed_in only holds releases
    published before the new issue. Without a reporter version: no suggestion if
    require_version, else the candidate's fix release."""
    rv = vkey(reporter_version)
    if rv is None and require_version:
        return None
    for i, c in enumerate(candidates, 1):
        newer = [t for t in c.fixed_in if vkey(t) and (rv is None or vkey(t) > rv)]
        if newer:
            return FixSuggestion(min(newer, key=vkey), c.number, i, reporter_version)
    return None


# --------------------------------------------------------------------------
# Data access
# --------------------------------------------------------------------------

TRUTH_DAYS_COMMENTS = 30


def maintainer_comments(conn: psycopg.Connection, days: int = TRUTH_DAYS_COMMENTS) -> dict[int, list[dict]]:
    """Maintainer comments (not by the issue author) within `days` of creation, in time order."""
    out: dict[int, list[dict]] = {}
    for n, cid, body, at in conn.execute("""
            SELECT c.issue_number, c.id, c.body, c.created_at
            FROM comments c JOIN issues i ON i.number = c.issue_number
            JOIN maintainers m ON m.login = c.author
            WHERE c.author IS DISTINCT FROM i.author AND c.created_at < i.created_at + make_interval(days => %s)
            ORDER BY c.issue_number, c.created_at""", (days,)):
        out.setdefault(n, []).append(dict(id=cid, body=body, created_at=at))
    return out


def lifecycle_asks(conn: psycopg.Connection, days: int = 7) -> dict[int, set[str]]:
    """Fields asked for via a maintainer-applied LIFECYCLE label within `days` of creation."""
    out: dict[int, set[str]] = {}
    for n, label in conn.execute("""
            SELECT e.issue_number, e.label FROM label_events e
            JOIN issues i ON i.number = e.issue_number JOIN maintainers m ON m.login = e.actor
            WHERE e.action = 'labeled' AND e.created_at < i.created_at + make_interval(days => %s)""", (days,)):
        f = TRUTH_LABELS.get(label.lower())
        if f:
            out.setdefault(n, set()).add(f)
    return out


def release_dates(conn: psycopg.Connection) -> dict[tuple, datetime]:
    return {vkey(t): d for t, d in conn.execute(
        "SELECT tag, published_at FROM releases WHERE NOT draft AND published_at IS NOT NULL") if vkey(t)}


def parsed_rows(conn: psycopg.Connection) -> dict[int, dict]:
    cols = ("issue_number", "pymupdf_version", "python_version", "os", "has_attachment", "has_pdf", "code_block_count",
            "primary_error", "traceback_signature", "template", "clean_text")
    return {r[0]: dict(zip(cols, r)) for r in conn.execute(f"SELECT {', '.join(cols)} FROM parsed_issues")}
