"""Parser extractors on synthetic text (no real issue content, no DB)."""

from datetime import datetime, timezone

import pytest

from firstpass import parse
from firstpass.parse import normalize_error as norm

UTC = timezone.utc

# ---- error normalization: different reports of one error -> one string ----------

@pytest.mark.parametrize("a,b", [
    # paths: Windows vs Unix vs quoted, different file names
    (("RuntimeError", r"cannot open C:\Users\bob\Desktop\scan.pdf: No such file or directory"),
     ("fitz.fitz.RuntimeError", "cannot open '/home/alice/docs/report_2.pdf': no such file or directory")),
    # module prefix, MuPDF error code prefix, trailing punctuation
    (("pymupdf.mupdf.FzErrorFormat", "code=7: cannot find startxref."),
     ("FzErrorFormat", "code=2: cannot find startxref")),
    # object references, numbers
    (("RuntimeError", "cannot load object (998 0 R) into cache"),
     ("RuntimeError", "cannot load object (12 0 R) into cache")),
    # memory addresses
    (("ValueError", "bad annot at 0x7f3a2c1b9e50"),
     ("ValueError", "bad annot at 0x0000021F3B5C8D10")),
    # page and line numbers
    (("IndexError", "page 17 not in document"), ("IndexError", "page 3 not in document")),
    (("SyntaxError", "invalid syntax (utils.py, line 4686)"),
     ("SyntaxError", "invalid syntax (other.py, line 12)")),
    # quoted filename with backticks vs double quotes
    (("FileNotFoundError", "no such file: `input file.pdf`"),
     ("FileNotFoundError", 'No such file: "x.pdf"')),
])
def test_same_error_normalizes_equal(a, b):
    assert norm(*a) == norm(*b)


def test_normalization_keeps_meaningful_quoted_names():
    # AttributeError names are the substance of the error: keep them (unquoted)
    assert norm("AttributeError", "'NoneType' object has no attribute 'get_text'") == \
        "AttributeError: nonetype object has no attribute get_text"
    assert norm("AttributeError", "'Page' object has no attribute 'getText'") != \
        norm("AttributeError", "'Page' object has no attribute 'get_text'")


def test_normalization_examples():
    assert norm("RuntimeError", "cannot open broken document") == "RuntimeError: cannot open broken document"
    assert norm("fitz.FileDataError", "Failed to open file 'a/b/c.pdf'.") == \
        "FileDataError: failed to open file <file>"


# ---- extract_errors ---------------------------------------------------------------

def test_extract_errors_from_body_title_mupdf_and_crash():
    title = "open() raises RuntimeError: cannot open broken document"
    body = (
        "Some text\n```\n>>> doc = pymupdf.open('x.pdf')\n"
        "RuntimeError: cannot open broken document\n"
        "MuPDF error: format error: cannot find version marker\n```\n"
        "except ValueError:\n    pass\n"
        "print(\"KeyError: not real\")\n"
        "Process finished with exit code -1073741819 (0xC0000005)\n"
    )
    errs = parse.extract_errors(title, body)
    norms = [e["normalized"] for e in errs]
    assert norms == ["RuntimeError: cannot open broken document",
                     "MuPDFError: format error: cannot find version marker",
                     "Crash: segmentation fault"]
    assert errs[0]["raw"].startswith("RuntimeError")


# ---- tracebacks --------------------------------------------------------------------

TB = """Here is what happens:
```
Traceback (most recent call last):
  File "/home/u/app.py", line 5, in <module>
    main()
  File "/home/u/app.py", line 3, in main
    page.get_text()
  File "/usr/lib/python3.12/site-packages/pymupdf/__init__.py", line 4686, in get_text
    return utils.get_text(self)
  File "C:\\Python312\\Lib\\site-packages\\pymupdf\\utils.py"
 , line 12, in extract
    x = lst.pop(0)
IndexError: pop from empty list
```
After the traceback.
"""


def test_traceback_signature_last_three_frames_and_type():
    sig, exc, span = parse.traceback_info(TB)
    assert sig == "main > get_text > extract | IndexError"
    assert exc == "IndexError"
    assert TB[span[0]:span[1]].rstrip().endswith("IndexError: pop from empty list")


def test_no_traceback():
    assert parse.traceback_info("just text") == (None, None, None)


def test_primary_error_prefers_traceback_exception():
    errs = parse.extract_errors("", "DeprecationWarning: old\n" + TB)
    assert parse.primary_error(errs, "IndexError") == "IndexError: pop from empty list"
    assert parse.primary_error(errs, None) == "IndexError: pop from empty list"  # warnings skipped


# ---- versions ------------------------------------------------------------------------

@pytest.mark.parametrize("body,ver,src", [
    ("PyMuPDF 1.18.14: Python bindings for the MuPDF 1.18.0 library.", "1.18.14", "fitz.__doc__"),
    (">>> fitz.VersionBind\n'1.19.2'", "1.19.2", "VersionBind"),
    ("pymupdf.version = ('1.24.1', '1.24.1', None)", "1.24.1", "version tuple"),
    ("I use PyMuPDF==1.23.5 on my box", "1.23.5", "text"),
    ("pip install pymupdf-1.20.0rc1", "1.20.0rc1", "text"),
    ("nothing here, fitz/fitz.py:1234: size=1.2 MiB", None, None),
])
def test_pymupdf_version(body, ver, src):
    v = parse.extract_versions("", body, {})
    assert (v["pymupdf_version"], v["pymupdf_version_source"]) == (ver, src)


def test_mupdf_version_and_form_fields_win():
    body = "PyMuPDF 1.18.14: Python bindings for the MuPDF 1.18.0 library."
    v = parse.extract_versions("", body, {"pymupdf version": "\n1.24.3\n", "python version": "3.12",
                                          "operating system": "Windows"})
    assert v["pymupdf_version"] == "1.24.3" and v["pymupdf_version_source"] == "form"
    assert v["mupdf_version"] == "1.18.0"
    assert (v["python_version"], v["os"]) == ("3.12", "Windows")


@pytest.mark.parametrize("body,py,os_", [
    ("Python 3.9.7 on Ubuntu 20.04", "3.9.7", "Linux"),
    ('File "/usr/local/lib/python3.11/site-packages/fitz/x.py"', "3.11", "Linux"),
    (r"C:\Users\x\AppData\Local\Programs\Python\Python310\lib", "3.10", "Windows"),
    ("macOS Ventura, python: 3.8", "3.8", "MacOS"),
    ("no environment info at all", None, None),
])
def test_python_and_os(body, py, os_):
    v = parse.extract_versions("", body, {})
    assert (v["python_version"], v["os"]) == (py, os_)


# ---- code blocks and attachments ------------------------------------------------------

def test_code_blocks_including_unclosed():
    body = "a\n```python\nx = 1\n```\nb\n~~~\ny = 2\n~~~\n```\nunclosed\n"
    assert parse.code_blocks(body) == ["x = 1", "y = 2", "unclosed"]


def test_attachments():
    body = (
        "[bad.pdf](https://github.com/user-attachments/files/123/bad.pdf)\n"
        "![screenshot](https://github.com/user-attachments/assets/abc-def)\n"
        "<img width=300 src=\"https://user-images.githubusercontent.com/1/2.png\">\n"
        "old: https://github.com/pymupdf/PyMuPDF/files/999/sample.zip\n"
        "spec: https://example.org/spec.PDF?download=1\n"
        "docs: https://pymupdf.readthedocs.io/en/latest/\n"
    )
    kinds = sorted(a["kind"] for a in parse.extract_attachments(body))
    assert kinds == ["file", "image", "image", "pdf", "pdf"]
    assert parse.extract_attachments("no links") == []


# ---- templates -------------------------------------------------------------------------

MD_TEMPLATE = """---
name: Bug report
about: Create a report
labels: bug
---

## Describe the bug (mandatory)
A clear and concise description of what the bug is.

## To Reproduce (mandatory)
Explain the steps to reproduce the behavior.

## Your configuration (mandatory)
- Operating system
- Python version

## Additional context (optional)
Anything else.
"""

YML_TEMPLATE = """name: Bug Report
body:
  - type: markdown
    attributes:
      value: hello
  - type: textarea
    id: description
    attributes:
      label: Description of the bug
    validations:
      required: true
  - type: dropdown
    id: version
    attributes:
      label: PyMuPDF version
      options:
        - 1.24.3
    validations:
      required: true
  - type: textarea
    id: extra
    attributes:
      label: Anything else
"""

T0 = datetime(2019, 7, 1, tzinfo=UTC)
SPECS = parse.build_specs([
    {"name": "bug_report.md", "content": MD_TEMPLATE, "first_seen_at": T0, "last_seen_at": T0},
    {"name": "bug_report.yml", "content": YML_TEMPLATE, "first_seen_at": datetime(2023, 12, 1, tzinfo=UTC),
     "last_seen_at": datetime(2026, 1, 1, tzinfo=UTC)},
])


def test_parse_templates():
    md = next(s for s in SPECS if s.name.startswith("bug_report.md"))
    assert [(s.key, s.required) for s in md.sections] == [
        ("describe the bug (mandatory)", True), ("to reproduce (mandatory)", True),
        ("your configuration (mandatory)", True), ("additional context (optional)", False)]
    yml = next(s for s in SPECS if s.name.startswith("bug_report.yml"))
    assert [(s.key, s.required) for s in yml.sections] == [
        ("description of the bug", True), ("pymupdf version", True), ("anything else", False)]


def test_match_md_template_with_placeholder_and_missing():
    body = ("## Describe the bug (mandatory)\nopen() fails on my scanned file with an exception.\n\n"
            "## To Reproduce (mandatory)\nExplain the steps to reproduce the behavior.\n\n"
            "## Additional context (optional)\n")
    spec, status, _ = parse.match_template(body, SPECS)
    assert spec.name == "bug_report.md@2019-07"
    assert status == {"## Describe the bug (mandatory)": "filled",
                      "## To Reproduce (mandatory)": "placeholder",
                      "## Your configuration (mandatory)": "missing",
                      "## Additional context (optional)": "empty"}


def test_parse_issue_form_end_to_end():
    body = ("### Description of the bug\n\nText extraction drops spaces between words.\n\n"
            "### PyMuPDF version\n\n1.24.3\n\n### Anything else\n\n_No response_\n")
    out = parse.parse_issue("get_text drops spaces", body, SPECS)
    assert out["template"].startswith("bug_report.yml")
    assert out["required_missing"] == []
    assert out["template_sections"]["### Anything else"] == "empty"
    assert out["pymupdf_version"] == "1.24.3"
    assert out["parse_version"] == parse.PARSE_VERSION
    # clean text: no template headings, no _No response_
    assert "###" not in out["clean_text"] and "No response" not in out["clean_text"]
    assert out["clean_text"].startswith("get_text drops spaces")


def test_no_template():
    spec, status, _ = parse.match_template("free text\n## Something\nhi", SPECS)
    assert spec is None and status == {}


# ---- clean text ------------------------------------------------------------------------

def test_clean_text_removes_long_code_traceback_comments_keeps_short_code():
    long_code = "\n".join(f"line{i} = {i}" for i in range(15))
    body = (f"<!-- hidden note -->Intro sentence.\n```python\n{long_code}\n```\n"
            f"```\ndoc = pymupdf.open(p)\n```\n{TB}\n"
            "![img](https://github.com/user-attachments/assets/x)\nSee https://example.org/a.")
    out = parse.clean_text("Title", body, None, parse.traceback_info(body)[2], [])
    assert "hidden note" not in out and "line14" not in out and "[code]" in out
    assert "doc = pymupdf.open(p)" in out
    assert "Traceback" not in out and "IndexError: pop from empty list" in out
    assert "[image]" in out and "[link]" in out and out.startswith("Title\n\nIntro sentence.")


def test_template_tie_break_uses_live_period():
    v1 = MD_TEMPLATE.replace("## Additional context (optional)", "## Expected behavior (mandatory)")
    t1, t2 = datetime(2019, 7, 1, tzinfo=UTC), datetime(2019, 9, 1, tzinfo=UTC)
    specs = parse.build_specs([
        {"name": "bug_report.md", "content": v1, "first_seen_at": t1, "last_seen_at": t1},
        {"name": "bug_report.md", "content": MD_TEMPLATE, "first_seen_at": t2, "last_seen_at": t2},
    ])
    # body has only the 3 headings both versions share -> tie on heading count
    body = "## Describe the bug (mandatory)\nx\n## To Reproduce (mandatory)\ny\n## Your configuration (mandatory)\nz\n"
    early, _, _ = parse.match_template(body, specs, datetime(2019, 8, 1, tzinfo=UTC))
    late, _, _ = parse.match_template(body, specs, datetime(2020, 5, 1, tzinfo=UTC))
    assert early.name == "bug_report.md@2019-07" and late.name == "bug_report.md@2019-09"


# ---- regressions from the 20-issue spot check (synthetic equivalents) ----------------

def test_config_bullets_old_template():
    body = ("## Your configuration (mandatory)\n"
            "- Operating system, potentially version and bitness: **win32**\n"
            "- Python version, bitness: **3.11.3 (tags/v3.11.3) [MSC v.1934 64 bit (AMD64)]**\n"
            "- PyMuPDF version, installation method (**wheel** or **generated** from source): **1.23.3, pip**\n")
    v = parse.extract_versions("", body, {})
    assert (v["pymupdf_version"], v["pymupdf_version_source"]) == ("1.23.3", "config")
    assert (v["python_version"], v["os"]) == ("3.11.3", "Windows")


def test_v_dot_version_and_or_earlier():
    assert parse.extract_versions("", "running PyMuPDF v.1.12.05 here", {})["pymupdf_version"] == "1.12.05"
    v = parse.extract_versions("", "", {"pymupdf version": "1.24.x or earlier"})
    assert v["pymupdf_version"] == "1.24.x or earlier"


def test_fatal_python_error_and_fail_fast_exit_are_crashes():
    errs = parse.extract_errors("", "Fatal Python error: none_dealloc: deallocating None\n"
                                    "Process finished with exit code -1073740791 (0xC0000409)")
    assert [e["normalized"] for e in errs] == ["Crash: segmentation fault"]


def test_ipython_traceback():
    body = ("AttributeError                            Traceback (most recent call last)\n"
            "Cell In[8], line 11\n"
            "File ~/env/lib/python3.11/site-packages/fitz/__init__.py:620, in Page.get_textpage_ocr(self, dpi)\n"
            "    619 x = 1\n"
            "File [c:\\work\\fitz\\__init__.py:9615](file:///C:/work/fitz/__init__.py:9615), in Pixmap.pdfocr_tobytes(self)\n"
            "   9615 y = 2\n"
            "AttributeError: module 'fitz.mupdf' has no attribute 'PdfocrOptions'\n")
    sig, exc, _ = parse.traceback_info(body)
    assert sig == "get_textpage_ocr > pdfocr_tobytes | AttributeError"


@pytest.mark.parametrize("val,os_", [("MacOsX", "MacOS"), ("Gentoo", "Linux"), ("ManjaroLinux, 21.1.4", "Linux"),
                                     ("Working on google colab", "Linux"), ("All", "Other")])
def test_os_values_normalized(val, os_):
    assert parse.extract_versions("", f"- Operating system: {val}\n", {})["os"] == os_


def test_errors_in_inline_code_spans():
    body = "I get lots of errors like `MuPDF error: format error: Index bounds` `MuPDF error: x y` and it crashed."
    assert [e["normalized"] for e in parse.extract_errors("", body)] == [
        "MuPDFError: format error: index bounds", "MuPDFError: x y"]
