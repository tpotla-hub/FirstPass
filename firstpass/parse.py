"""Parse an issue's title + body into structured fields. Plain code, no LLM.

Only the title and body are used, never comments, so nothing written after the
issue was opened leaks in. (Caveat: the REST API returns the *current* body;
later edits by the author are invisible to us. See PROJECT_LOG.)

Bump PARSE_VERSION whenever the output of parse_issue() changes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

PARSE_VERSION = 5  # 5: errors inside inline code spans; 4: OS values normalized to Windows/Linux/MacOS/Other; 2: template tie-break by live period; 3: spot-check fixes (config bullets, v., fatal/0xC0000409, IPython tracebacks, 'or earlier')

# --------------------------------------------------------------------------
# Code blocks
# --------------------------------------------------------------------------

_FENCE = re.compile(r"^[ \t]*(?P<f>`{3,}|~{3,})[^\n]*\n(?P<code>.*?)(?:^[ \t]*(?P=f)[ \t]*$|\Z)",
                    re.M | re.S)


def code_blocks(text: str) -> list[str]:
    """Contents of fenced blocks (``` or ~~~). An unclosed fence runs to the end."""
    return [m.group("code").rstrip("\n") for m in _FENCE.finditer(text or "")]


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------

_EXC_TYPE = r"(?:[A-Za-z_]\w*\.)*(?:[A-Z]\w*(?:Error|Exception|Exit|Interrupt|Warning)|FzError\w*)"
_ERR_LINE = re.compile(rf"^[\s>|`]*(?:E\s+)?(?P<type>{_EXC_TYPE})\s*:\s*(?P<msg>\S.*?)\s*$", re.M)
_ERR_TITLE = re.compile(rf"\b(?P<type>{_EXC_TYPE})\s*:\s*(?P<msg>\S.*?)\s*$")
_MUPDF_LINE = re.compile(r"^[\s>`]*(?:MuPDF|mupdf)(?:\s+(?:error|warning))?\s*:\s*(?P<msg>\S.*?)\s*$",
                         re.M | re.I)
_CRASH = re.compile(r"segmentation fault|segfault|access violation|0xC0000005|-1073741819|"
                    r"0xC0000409|-1073740791|0xC0000374|core dumped|exit code 139|SIGSEGV|"
                    r"Fatal Python error", re.I)

_FILE_EXT = (r"pdf|png|jpe?g|tiff?|svg|xps|oxps|epub|docx?|xlsx?|pptx?|txt|py|html?|cbz|fb2|"
             r"mobi|bmp|gif|pnm|pam|ps|json|xml|zip|ttf|otf")
_QUOTED = re.compile(r"'([^'\n]*)'|\"([^\"\n]*)\"|`([^`\n]*)`|‘([^’\n]*)’|“([^”\n]*)”")
_WIN_PATH = re.compile(r"\b[a-z]:[\\/][^\s'\"<>|:]*", re.I)
_UNIX_PATH = re.compile(r"(?<![\w<])(?:~|\.{1,2})?/(?:[\w.\-~+@]+/)+[\w.\-~+@]*")
_FILENAME = re.compile(rf"(?<![\w<])[\w\-.+@]+\.(?:{_FILE_EXT})\b", re.I)


def _looks_like_file(s: str) -> bool:
    return bool(_WIN_PATH.search(s) or _UNIX_PATH.search(s)
                or re.search(rf"\.(?:{_FILE_EXT})\s*$", s, re.I))


def normalize_error(exc_type: str, msg: str) -> str:
    """'Type: message' with report-specific details replaced, so the same error
    from two reports compares equal.

    - type: module prefix dropped (fitz.fitz.FileDataError -> FileDataError)
    - message lowercased; MuPDF 'code=N:' prefix dropped
    - quoted file names and paths -> <file>  (other quoted text kept, unquoted)
    - memory addresses -> <addr>; 'line N' / 'page N' / 'xref N' -> <n>;
      PDF object refs '12 0 R' -> <obj>; remaining numbers -> <n>
    """
    t = exc_type.rsplit(".", 1)[-1]
    m = msg.strip().lower()
    m = re.sub(r"^code=\d+:\s*", "", m)

    def unquote(q: re.Match) -> str:
        inner = next(g for g in q.groups() if g is not None)
        return "<file>" if _looks_like_file(inner) else inner

    m = _QUOTED.sub(unquote, m)
    m = _WIN_PATH.sub("<file>", m)
    m = _UNIX_PATH.sub("<file>", m)
    m = _FILENAME.sub("<file>", m)
    m = re.sub(r"\b0x[0-9a-f]+\b", "<addr>", m)
    m = re.sub(r"\(?\b\d+\s+\d+\s+r\b\)?", "<obj>", m)
    m = re.sub(r"\b(line|page|pages|xref|object|obj|page number)\s+-?\d+", r"\1 <n>", m)
    m = re.sub(r"(?<![\w<])-?\d+(?:\.\d+)?\b", "<n>", m)
    m = re.sub(r"(<file>)(?:\s*<file>)+", r"\1", m)
    m = re.sub(r"\s+", " ", m).strip(" .:;!,'\"`")
    return f"{t}: {m}"


def extract_errors(title: str, body: str) -> list[dict]:
    """[{type, raw, normalized}] in order of appearance, deduplicated on normalized."""
    found: list[tuple[str, str, str]] = []
    if (m := _ERR_TITLE.search(title or "")):
        found.append((m.group("type"), m.group(0).strip(), m.group("msg")))
    # Lines, plus inline code spans quoted mid-sentence (`MuPDF error: ...`)
    spans = "\n".join(m.group(1) for m in re.finditer(r"(?<!`)`([^`\n]{6,300})`(?!`)", body or ""))
    for src in (body or "", spans):
        for m in _ERR_LINE.finditer(src):
            found.append((m.group("type"), m.group(0).strip(" >|`\t"), m.group("msg")))
        for m in _MUPDF_LINE.finditer(src):
            found.append(("MuPDFError", m.group(0).strip(" >`\t"), m.group("msg")))
    text = f"{title}\n{body}"
    if (c := _CRASH.search(text)):
        ls = text.rfind("\n", 0, c.start()) + 1
        le = text.find("\n", c.end())
        line = text[ls:le if le != -1 else len(text)]
        found.append(("Crash", line.strip()[:300], "segmentation fault"))
    out, seen = [], set()
    for typ, raw, msg in found:
        norm = normalize_error(typ, msg)
        if norm not in seen:
            seen.add(norm)
            out.append({"type": typ.rsplit(".", 1)[-1], "raw": raw[:500], "normalized": norm})
    return out


def primary_error(errors: list[dict], tb_type: str | None) -> str | None:
    """The error to match on: the traceback's final exception if present, else
    the first non-warning error, else the first error."""
    if not errors:
        return None
    if tb_type:
        for e in reversed(errors):
            if e["type"] == tb_type.rsplit(".", 1)[-1]:
                return e["normalized"]
    non_warn = [e for e in errors if not e["type"].endswith("Warning")]
    return (non_warn or errors)[0]["normalized"]


# --------------------------------------------------------------------------
# Tracebacks
# --------------------------------------------------------------------------

_TB_START = re.compile(r"Traceback \(most recent call last\)")
# Standard frames:  File "x.py", line 3, in func
# IPython >= 8:     File ~/x.py:3, in func(args)   /   File [c:\x.py:3](link), in Cls.func(args)
_FRAME = re.compile(r'File\s+"[^"]*"\s*,?\s*line\s+\d+\s*,\s*in\s+([\w<>.]+)'
                    r'|^File\s+\S[^\n]*?:\d+\)?,\s+in\s+([\w<>.]+)\(', re.S | re.M)
_TB_END = re.compile(rf"^[\s>|]*(?:E\s+)?(?P<type>{_EXC_TYPE})\b\s*(?::|$)", re.M)


def traceback_info(body: str) -> tuple[str | None, str | None, tuple[int, int] | None]:
    """(signature, exception type, (start, end) span) for the LAST Python traceback.
    signature = 'f1 > f2 > f3 | ExceptionType' using the last 3 frames' function names."""
    starts = [m.start() for m in _TB_START.finditer(body or "")]
    if not starts:
        return None, None, None
    start = starts[-1]
    chunk = body[start:start + 20000]
    frames = list(_FRAME.finditer(chunk))
    if not frames:
        return None, None, None
    end_m = _TB_END.search(chunk, frames[-1].end())
    exc = end_m.group("type").rsplit(".", 1)[-1] if end_m else None
    if end_m:  # through the end of the exception line
        nl = chunk.find("\n", end_m.end())
        end = start + (nl if nl != -1 else len(chunk))
    else:      # no exception line: through the last frame's source line
        nl = chunk.find("\n", chunk.find("\n", frames[-1].end()) + 1)
        end = start + (nl if nl != -1 else len(chunk))
    names = [(f.group(1) or f.group(2)).rsplit(".", 1)[-1] for f in frames[-3:]]
    sig = " > ".join(names) + (f" | {exc}" if exc else "")
    return sig, exc, (start, end)


# --------------------------------------------------------------------------
# Versions
# --------------------------------------------------------------------------

_VER = r"\d+\.\d+(?:\.\d+)*(?:rc\d+|[a-z]\d*)?"
_FITZ_DOC = re.compile(rf"PyMuPDF\s+({_VER})\s*:\s*Python bindings for the MuPDF\s+({_VER})\s+library",
                       re.I)
_VERSIONBIND = re.compile(rf"VersionBind\W{{0,12}}({_VER})")
_VERSION_TUPLE = re.compile(rf"(?:fitz|pymupdf)\.(?:version|pymupdf_version)\W{{0,20}}({_VER})", re.I)
_PYMUPDF_TEXT = re.compile(
    rf"\b(?:PyMuPDF|pymupdf|fitz)(?:[ _-]?version)?\s*(?:==|=|:|is|-|v)?\s*(?:v\.?\s*)?({_VER})\b", re.I)
# Old Markdown template "Your configuration" bullets, e.g.
#   - PyMuPDF version, installation method (wheel or generated from source): **1.23.3, pip**
#   - Python version, bitness: 3.11.3 64 bit      - Operating system, potentially version: win32
_CFG_LINE = re.compile(r"^\s*[-*]\s*(?P<key>PyMuPDF version|Python version|Operating system)[^:\n]*:(?P<val>[^\n]*)$",
                       re.I | re.M)
_PY_TEXT = re.compile(r"\bpython\s*(?:version)?\s*(?:==|=|:|is|v)?\s*v?(3\.\d{1,2}(?:\.\d+)?|2\.7(?:\.\d+)?)\b",
                      re.I)
_PY_PATH = re.compile(r"python(3\.\d{1,2})[/\\]", re.I)
_PY_WIN = re.compile(r"\bPython3(\d{1,2})\b")
_OS_WORDS = [
    ("Windows", re.compile(r"\bwin(?:dows)?\s*(?:10|11|7|8|server)\b|\bwindows\b|\bwin32\b|\bwin_amd64\b",
                           re.I)),
    ("MacOS", re.compile(r"\bmac\s?os(?:\s?x)?\b|\bos\s?x\b|\bosx\b|\bdarwin\b|\bmacbook\b|\bapple silicon\b",
                         re.I)),
    ("Linux", re.compile(r"\blinux\b|\bubuntu\b|\bdebian\b|\bfedora\b|\bcentos\b|\brhel\b|\balpine\b|"
                         r"\bmanylinux\b|\bwsl2?\b|\barch\s?linux\b|\bred hat\b|\bgentoo\b|\bmanjaro|"
                         r"\bcolab\b|\bmint\b|\bopensuse\b|\braspbian\b", re.I)),
    ("Other", re.compile(r"\bopenbsd\b|\bfreebsd\b|\bandroid\b|\bpyodide\b|\bemscripten\b", re.I)),
]
_OS_PATHS = [("Windows", re.compile(r"\b[A-Z]:\\")), ("MacOS", re.compile(r"/Users/\w")),
             ("Linux", re.compile(r"/home/\w|/usr/lib/python|/usr/local/lib/python"))]


def _first_version(s: str | None) -> str | None:
    if not s:
        return None
    m = re.search(rf"\b(\d+\.\d+\.x|{_VER})\b", s)
    if not m:
        return None
    return f"{m.group(1)} or earlier" if "earlier" in s.lower() else m.group(1)


def extract_versions(title: str, body: str, sections: dict[str, str]) -> dict:
    """PyMuPDF / MuPDF / Python versions and OS. `sections` = template section
    contents by normalized heading (form fields are the most reliable source)."""
    text = f"{title}\n{body}"
    out = dict(pymupdf_version=None, pymupdf_version_source=None, mupdf_version=None,
               python_version=None, os=None)
    cfg = {m.group("key").lower(): m.group("val").replace("*", "").strip()
           for m in _CFG_LINE.finditer(body or "") if m.group("val").strip(" *")}
    sections = {**{k: v for k, v in cfg.items()}, **{k: v for k, v in sections.items() if v and v.strip()}}
    from_cfg = {k for k in cfg if k not in sections or sections[k] == cfg[k]}

    form_v = sections.get("pymupdf version")
    v_src = "config" if "pymupdf version" in from_cfg else "form"
    if form_v and (v := _first_version(form_v)):
        out.update(pymupdf_version=v, pymupdf_version_source=v_src)
    elif form_v and "source" in form_v.lower() and v_src == "form":
        out.update(pymupdf_version="built from source", pymupdf_version_source="form")
    if (m := _FITZ_DOC.search(text)):
        out["mupdf_version"] = m.group(2)
        if not out["pymupdf_version"]:
            out.update(pymupdf_version=m.group(1), pymupdf_version_source="fitz.__doc__")
    for src, pat in (("VersionBind", _VERSIONBIND), ("version tuple", _VERSION_TUPLE),
                     ("text", _PYMUPDF_TEXT)):
        if out["pymupdf_version"]:
            break
        if (m := pat.search(body or "")):
            out.update(pymupdf_version=m.group(1), pymupdf_version_source=src)

    form_py = sections.get("python version")
    if form_py and (m := re.search(r"\b(3\.\d{1,2}(?:\.\d+)?|2\.7)\b", form_py)):
        out["python_version"] = m.group(1)
    else:
        for pat in (_PY_TEXT, _PY_PATH):
            if (m := pat.search(text)):
                out["python_version"] = m.group(1)
                break
        else:
            if (m := _PY_WIN.search(text)):
                out["python_version"] = f"3.{m.group(1)}"

    form_os = sections.get("operating system")
    if form_os and form_os.strip() and "_no response_" not in form_os.lower():
        word = next((n for n, p in _OS_WORDS if p.search(form_os)), None)
        out["os"] = word or "Other"
    else:
        counts = {n: len(p.findall(text)) for n, p in _OS_WORDS}
        best = max(counts.items(), key=lambda kv: kv[1])
        if best[1]:
            out["os"] = best[0]
        else:
            out["os"] = next((n for n, p in _OS_PATHS if p.search(text)), None)
    return out


# --------------------------------------------------------------------------
# Attachments
# --------------------------------------------------------------------------

_MD_IMAGE = re.compile(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)")
_HTML_IMG = re.compile(r"<img[^>]+src\s*=\s*[\"']([^\"']+)", re.I)
_URL = re.compile(r"https?://[^\s)\]>\"'`]+")
_IMG_EXT = re.compile(r"\.(?:png|jpe?g|gif|webp|bmp|svg)(?:\?|$)", re.I)


def extract_attachments(body: str) -> list[dict]:
    """[{kind: pdf|image|file, url}] for PDF links, screenshots and uploaded files."""
    body = body or ""
    out: dict[str, str] = {}
    for m in list(_MD_IMAGE.finditer(body)) + list(_HTML_IMG.finditer(body)):
        out.setdefault(m.group(1), "image")
    for m in _URL.finditer(body):
        url = m.group(0).rstrip(".,;:")
        if url in out:
            continue
        path = url.split("?", 1)[0].lower()
        if path.endswith(".pdf"):
            out[url] = "pdf"
        elif _IMG_EXT.search(path) or "user-attachments/assets/" in path \
                or "user-images.githubusercontent.com" in path:
            out[url] = "image"
        elif "github.com/user-attachments/files/" in path or re.search(r"github\.com/[^/]+/[^/]+/files/\d+", path):
            out[url] = "file"
    return [{"kind": k, "url": u} for u, k in out.items()]


# --------------------------------------------------------------------------
# Issue templates
# --------------------------------------------------------------------------

def norm_heading(s: str) -> str:
    s = re.sub(r"^\s*#{1,6}\s*|\*\*|__", "", s)
    s = re.sub(r"\s+", " ", s).strip().rstrip(":").strip().lower()
    return s


_HEADING_LINE = re.compile(r"^[ \t]*(?:#{1,6}[ \t]+\S[^\n]*|\*\*[^*\n]+\*\*[ \t]*:?)[ \t]*$", re.M)


@dataclass
class Section:
    key: str                # normalized heading
    heading: str            # as written in the template
    required: bool
    placeholder: list[str] = field(default_factory=list)  # template text under the heading


@dataclass
class TemplateSpec:
    name: str               # e.g. bug_report.md@2019-07
    sections: list[Section]
    # [start, end) periods when this structure was the live version of its file
    periods: list[tuple[datetime, datetime | None]] = field(default_factory=list)

    @property
    def keys(self) -> set[str]:
        return {s.key for s in self.sections}

    def live_at(self, when: datetime | None) -> bool:
        return bool(when) and any(s <= when and (e is None or when < e) for s, e in self.periods)


def parse_template(name: str, content: str) -> list[Section]:
    """Sections a template inserts into the issue body."""
    if name.endswith((".yml", ".yaml")):
        sections: list[Section] = []
        cur = None
        for line in content.splitlines():
            if re.match(r"^\s*-\s*type:\s*(\w+)", line):
                kind = re.match(r"^\s*-\s*type:\s*(\w+)", line).group(1)
                cur = {"kind": kind, "label": None, "required": False}
                if kind != "markdown":
                    sections.append(cur)  # type: ignore[arg-type]
            elif cur is not None and (m := re.match(r"^\s+label:\s*(.+?)\s*$", line)) and cur["label"] is None:
                cur["label"] = m.group(1).strip("'\"")
            elif cur is not None and re.match(r"^\s+required:\s*true", line):
                cur["required"] = True
        return [Section(norm_heading(s["label"]), f"### {s['label']}", s["required"])
                for s in sections if isinstance(s, dict) and s.get("label")]
    body = content
    if body.lstrip().startswith("---"):
        parts = body.split("---", 2)
        body = parts[2] if len(parts) == 3 else body
    out: list[Section] = []
    for line in body.splitlines():
        if _HEADING_LINE.match(line):
            out.append(Section(norm_heading(line), line.strip(), "mandatory" in line.lower()))
        elif out and line.strip() and not line.strip().startswith("<!--"):
            out[-1].placeholder.append(line.strip())
    return out


def build_specs(templates: list[dict]) -> list[TemplateSpec]:
    """Distinct template structures from issue_templates rows (deduplicated on
    name + sections, so version-dropdown edits collapse into one spec). Each
    blob is live from its first commit until the next blob of the same file."""
    by_file: dict[str, list[dict]] = {}
    for t in sorted(templates, key=lambda r: r["first_seen_at"]):
        by_file.setdefault(t["name"], []).append(t)
    specs: dict[tuple, TemplateSpec] = {}
    for name, versions in by_file.items():
        for k, t in enumerate(versions):
            secs = parse_template(name, t["content"])
            if len(secs) < 2:
                continue
            until = versions[k + 1]["first_seen_at"] if k + 1 < len(versions) else None
            key = (name, tuple((s.key, s.required, tuple(s.placeholder)) for s in secs))
            if key not in specs:
                label = f"{name}@{t['first_seen_at']:%Y-%m}"
                n_same = sum(1 for s in specs.values() if s.name.split("#")[0] == label)
                specs[key] = TemplateSpec(label + (f"#{n_same + 1}" if n_same else ""), secs)
            specs[key].periods.append((t["first_seen_at"], until))
    return list(specs.values())


def _strip_comments(s: str) -> str:
    return re.sub(r"<!--.*?(?:-->|\Z)", "", s, flags=re.S)


def match_template(body: str, specs: list[TemplateSpec],
                   created_at: datetime | None = None) -> tuple[TemplateSpec | None, dict[str, str], dict[str, str]]:
    """Best template for `body` -> (spec, {section heading: status}, {key: content}).
    status: filled | empty | placeholder | missing. Needs >= 2 matching headings."""
    body = body or ""
    lines = body.splitlines(keepends=True)
    offs, pos = [], 0
    for ln in lines:
        offs.append(pos)
        pos += len(ln)
    heads = [(i, norm_heading(ln)) for i, ln in enumerate(lines) if _HEADING_LINE.match(ln)]
    present = {k for _, k in heads}

    best, best_score = None, (0, 0.0, 0)
    for spec in specs:
        hit = len(spec.keys & present)
        if hit < 2:
            continue
        # most matching headings; ties go to the version live when the issue was filed
        score = (hit, int(spec.live_at(created_at)), hit / len(spec.keys))
        if score > best_score:
            best, best_score = spec, score
    if best is None:
        return None, {}, {}

    cuts = [(i, k) for i, k in heads if k in best.keys]
    contents: dict[str, str] = {}
    for j, (i, k) in enumerate(cuts):
        end_line = cuts[j + 1][0] if j + 1 < len(cuts) else len(lines)
        if k not in contents:
            contents[k] = "".join(lines[i + 1:end_line])
    status: dict[str, str] = {}
    for s in best.sections:
        if s.key not in contents:
            status[s.heading] = "missing"
            continue
        c = _strip_comments(contents[s.key]).strip()
        if not c or c.lower() in ("_no response_", "no response", "n/a", "-", "none"):
            status[s.heading] = "empty"
            continue
        if s.placeholder:
            rest = c
            for ph in s.placeholder:
                rest = rest.replace(ph, "")
            if len(re.sub(r"\W+", "", rest)) < 15:
                status[s.heading] = "placeholder"
                continue
        status[s.heading] = "filled"
    return best, status, contents


# --------------------------------------------------------------------------
# Clean text
# --------------------------------------------------------------------------

LONG_CODE_LINES = 10


def clean_text(title: str, body: str, spec: TemplateSpec | None,
               tb_span: tuple[int, int] | None, errors: list[dict]) -> str:
    """Title + body for embedding: HTML comments, template headings/placeholder
    text, tracebacks and long code blocks removed; short code kept inline;
    images/links reduced to markers. The traceback's error line is kept."""
    b = body or ""
    if tb_span:
        s, e = tb_span
        err_line = b[s:e].strip().splitlines()[-1] if b[s:e].strip() else ""
        b = b[:s] + "\n" + err_line + "\n" + b[e:]
    b = _strip_comments(b)

    def code_sub(m: re.Match) -> str:
        code = m.group("code")
        return "\n[code]\n" if code.count("\n") + 1 > LONG_CODE_LINES else "\n" + code + "\n"

    b = _FENCE.sub(code_sub, b)
    if spec:
        for s in spec.sections:
            for ph in s.placeholder:
                b = b.replace(ph, "")
        b = "\n".join(ln for ln in b.splitlines()
                      if not (_HEADING_LINE.match(ln) and norm_heading(ln) in spec.keys))
    b = re.sub(r"(?im)^\s*_no response_\s*$", "", b)
    b = _MD_IMAGE.sub("[image]", b)
    b = re.sub(r"!\[[^\]]*\]\([^)]*\)", "[image]", b)
    b = re.sub(r"<img[^>]*>", "[image]", b, flags=re.I)
    b = re.sub(r"\[([^\]]+)\]\((?:https?://)[^)]+\)", r"\1", b)
    b = _URL.sub("[link]", b)
    b = re.sub(r"<[^>\n]+>", " ", b)  # leftover html tags
    b = re.sub(r"[ \t]+", " ", b)
    b = re.sub(r"\n\s*\n+", "\n\n", b).strip()
    return f"{(title or '').strip()}\n\n{b}".strip()


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def parse_issue(title: str, body: str | None, specs: list[TemplateSpec],
                created_at: datetime | None = None) -> dict:
    body = (body or "").replace("\r\n", "\n")
    spec, status, contents = match_template(body, specs, created_at)
    sig, tb_type, tb_span = traceback_info(body)
    errors = extract_errors(title, body)
    blocks = code_blocks(body)
    atts = extract_attachments(body)
    required = {s.heading for s in spec.sections if s.required} if spec else set()
    return dict(
        parse_version=PARSE_VERSION,
        error_lines=errors,
        primary_error=primary_error(errors, tb_type),
        traceback_signature=sig,
        **extract_versions(title, body, contents),
        code_block_count=len(blocks),
        code_blocks=blocks,
        has_attachment=bool(atts),
        has_pdf=any(a["kind"] == "pdf" for a in atts),
        has_image=any(a["kind"] == "image" for a in atts),
        attachments=atts,
        template=spec.name if spec else None,
        template_sections=status or None,
        required_missing=sorted(h for h in required if status.get(h) != "filled") if spec else None,
        clean_text=clean_text(title, body, spec, tb_span, errors),
    )


# --------------------------------------------------------------------------
# Storage (shared by scripts/parse_issues.py and shadow mode)
# --------------------------------------------------------------------------

PARSED_COLS = ["issue_number", "parse_version", "error_lines", "primary_error", "traceback_signature",
               "pymupdf_version", "pymupdf_version_source", "mupdf_version", "python_version", "os",
               "code_block_count", "code_blocks", "has_attachment", "has_pdf", "has_image", "attachments",
               "template", "template_sections", "required_missing", "clean_text"]
_JSON_COLS = {"error_lines", "code_blocks", "attachments", "template_sections"}


def store_parsed(conn, parsed: list[dict]) -> None:
    """Upsert parse_issue() outputs (each with issue_number) into parsed_issues."""
    from psycopg.types.json import Jsonb
    rows = [tuple(Jsonb(o[c]) if c in _JSON_COLS and o[c] is not None else o[c] for c in PARSED_COLS)
            for o in parsed]
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in PARSED_COLS[1:])
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            f"INSERT INTO parsed_issues ({', '.join(PARSED_COLS)}) VALUES ({', '.join(['%s'] * len(PARSED_COLS))}) "
            f"ON CONFLICT (issue_number) DO UPDATE SET {updates}, parsed_at = now()", rows)
