"""Missing-info and fixed-in analyzers, policy decisions, composer validation (no DB, no API)."""

from dataclasses import dataclass, field
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from firstpass.analyzers import (asked_fields, fixed_truth, needs_file, predict_missing, prose, suggest_fixed,
                                 vkey)
from firstpass.llm_tasks import ComposeOutput, compose_request
from firstpass.policy import Plan, decide, label_thresholds, passes
from firstpass.config import PROJECT_ROOT

T = datetime(2026, 2, 17, tzinfo=timezone.utc)


def test_vkey_orders_versions():
    assert vkey("1.24.10") > vkey("1.24.9") > vkey("1.24")
    assert vkey("PyMuPDF-1.23.8") == (1, 23, 8, 0) and vkey("2.2") == (2, 2, 0, 0) and vkey("none") is None


def test_asked_fields_ignores_code_and_quotes():
    assert asked_fields("Please provide the PDF so I can reproduce.") == {"reproduction"}
    assert asked_fields("Which PyMuPDF version and which OS are you using?") >= {"pymupdf_version", "os"}
    # maintainer sample code and quoted reporter text are not asks
    assert asked_fields("Try this:\n```python\nprint(fitz.__doc__)\n```\n> what version is this\nWorks for me.") == set()
    assert "fitz.__doc__" not in prose("see `fitz.__doc__` output")


def test_predict_missing_fields():
    p = dict(pymupdf_version="1.24.9", python_version=None, os="Windows", has_attachment=False, has_pdf=False,
             code_block_count=1, primary_error=None, traceback_signature=None,
             clean_text="Text extraction fails on this PDF and raises an exception.")
    assert predict_missing(p, "extraction fails") == {"python_version", "reproduction", "error"}
    assert not needs_file(dict(p, has_pdf=True))
    assert not needs_file(dict(p, clean_text="get_text returns wrong order"))   # no specific file mentioned


def test_fixed_truth_requires_release_before_issue():
    rel = {vkey("1.27.1"): datetime(2026, 2, 11, tzinfo=timezone.utc)}
    assert fixed_truth("Does not occur with the recently released pymupdf-1.27.1.", T, rel) == "specific"
    assert fixed_truth("Fixed in PyMuPDF-1.27.1.", T, rel) == "specific"
    # released after the issue was filed: a new fix, not "already fixed"
    assert fixed_truth("Fixed in 1.27.1.", datetime(2026, 2, 1, tzinfo=timezone.utc), rel) is None
    assert fixed_truth("Will be fixed in the next release 1.27.1.", T, rel) is None
    assert fixed_truth("Please upgrade to the latest version.", T, rel) == "generic"


@dataclass
class C:
    number: int
    fixed_in: list = field(default_factory=list)


def test_suggest_fixed_needs_newer_release():
    cands = [C(1, ["1.20.0"]), C(2, ["1.24.10", "1.25.0"])]
    s = suggest_fixed(cands, "1.24.9")
    assert (s.release, s.source_issue, s.rank) == ("1.24.10", 2, 2)
    assert suggest_fixed(cands, "1.26.0") is None                        # nothing newer than the reporter's
    assert suggest_fixed(cands, None) is None                            # version required by default
    assert suggest_fixed(cands, None, require_version=False).source_issue == 1


CFG = dict(labels={"bug": dict(threshold=0.4), "enhancement": dict(threshold=0.3), "question": dict(threshold=0.55),
                   "invalid": dict(threshold=None), "documentation issue": dict(threshold=0.85)},
           missing_fields={"reproduction": dict(enabled=True, precision=0.28, name="sample file"),
                           "os": dict(enabled=False, precision=0.0, name="operating system")},
           fixed_in=dict(enabled=False, precision=0.03))


def test_policy_merges_upstream_bug_and_keeps_one_issue_type():
    p = decide(CFG, 1, label_scores={"upstream bug": 0.7, "bug": 0.2, "enhancement": 0.5},
               label_evidence={"upstream bug": [10, 11], "bug": [12]}, missing_fields={"reproduction", "os"},
               template=None, fix=None)
    assert [l["label"] for l in p.labels] == ["bug"]                      # upstream folded in; enhancement dropped
    assert p.labels[0]["confidence"] == 0.7 and p.labels[0]["similar"] == [10, 11, 12]
    assert [m["field"] for m in p.missing] == ["reproduction"]           # os disabled by its precision
    assert p.post


def test_policy_posts_nothing_when_nothing_passes():
    fix = suggest_fixed([C(2, ["1.25.0"])], "1.24.0")
    p = decide(CFG, 2, label_scores={"invalid": 0.9, "bug": 0.2}, label_evidence={}, missing_fields={"os"},
               template=None, fix=fix, duplicate_candidates=[5])
    assert not p.post and p.fixed_in is None
    assert any("fixed in 1.25.0" in s for s in p.skipped) and any("duplicates" in s for s in p.skipped)
    # no asks on feature requests
    q = decide(CFG, 3, label_scores={"enhancement": 0.9}, label_evidence={}, missing_fields={"reproduction"},
               template=None)
    assert [l["label"] for l in q.labels] == ["enhancement"] and not q.missing


def test_dismissive_labels_need_a_stricter_bar():
    # counts on the tuning issues at the old (0.55) and new (0.65) `not a bug` thresholds
    assert not passes("not a bug", 130, 79)            # 0.62: enough for an issue type, not to dismiss a report
    assert passes("not a bug", 38, 8)                  # 0.83, 90% lower bound 0.72
    assert not passes("not a bug", 8, 1)               # precise, but too few correct suggestions
    assert not passes("not a bug", 12, 3)              # 0.80, but lower bound 0.57 < 0.6
    assert passes("bug", 130, 79)                      # other labels keep the 0.6 bar
    # label_thresholds skips the threshold that only clears the normal bar
    # 20 issues scored 0.55 (7 right), 50 scored 0.70 (45 right): from 0.30 precision is 52/70 = 0.74,
    # enough for an issue type but not to dismiss; from 0.60 it is 45/50 = 0.90.
    lo = {i: 0.55 for i in range(20)} | {i: 0.70 for i in range(20, 70)}
    right = set(range(7)) | set(range(20, 65))
    for label, want in (("not a bug", 0.6), ("bug", 0.3)):
        scores = {i: {label: v} for i, v in lo.items()}
        truth = {i: ({label} if i in right else set()) for i in lo}
        assert label_thresholds(scores, truth, [label], list(lo), [])[label]["threshold"] == want


def test_password_protected_pdf_crash_is_not_called_expected_behaviour():
    """Sandbox #1: fitz.open() raises RuntimeError on a password-protected PDF. The model gave
    `not a bug` 0.6; with the shipped policy that must not be suggested, and the sample-file ask stays."""
    import json
    cfg = json.loads((PROJECT_ROOT / "results" / "policy.json").read_text())
    assert cfg["labels"]["not a bug"]["threshold"] is None or cfg["labels"]["not a bug"]["threshold"] >= 0.65
    p = decide(cfg, 1, label_scores={"not a bug": 0.6, "bug": 0.3}, label_evidence={"not a bug": [3865]},
               missing_fields={"reproduction"}, template=None)
    assert "not a bug" not in [l["label"] for l in p.labels]
    assert [m["field"] for m in p.missing] == ["reproduction"] and p.post


def _req():
    plan = Plan(7, labels=[dict(label="bug", confidence=0.8, similar=[101, 102])],
                missing=[dict(field="reproduction", name="sample file")],
                fixed_in=dict(release="1.24.10", source_issue=103, reporter_version="1.24.9"))
    return compose_request(plan, "Crash in get_text with 1.24.9", "o/r", {"1.24.10": "1.24.10"})


def _out(items, greeting="Thanks for the report."):
    req = _req()
    return ComposeOutput.model_validate({"greeting": greeting, "items": [dict(id=k, sentence=v) for k, v in items.items()]},
                                        context=req.context), req


GOOD = {"L1": "This may be a bug report (similar: #101, #102).",
        "A1": "Could you please share a sample file (the PDF this is about)?",
        "F1": "This may already be fixed in 1.24.10 (see #103 and the release notes: "
              "https://github.com/o/r/releases/tag/1.24.10)."}


def test_composer_accepts_plan_facts_and_assembles():
    out, req = _out(GOOD)
    text = out.text(req.context["order"])
    assert text.startswith("Thanks for the report. This may be a bug report")
    assert text.index("#101") < text.index("sample file") < text.index("1.24.10")


@pytest.mark.parametrize("item,bad", [
    ("L1", "This may be a bug report (similar: #101, #999)."),             # issue not in this item
    ("L1", "This may be a bug report; which OS are you on?"),               # question outside an ask
    ("A1", "Could you please tell us your Python version?"),                    # asks for something else
    ("F1", "This may already be fixed in 1.25.0 (see #103)."),                  # invented version
    ("L1", "This may be a bug report, so we applied the bug label."),       # claims an action
    ("A1", "Could you share the PDF? A maintainer will follow up."),            # writes its own follow-up
])
def test_composer_rejects_invented_facts(item, bad):
    with pytest.raises(ValidationError):
        _out({**GOOD, item: bad})


def test_composer_rejects_missing_items_and_question_greeting():
    with pytest.raises(ValidationError):
        _out({k: v for k, v in GOOD.items() if k != "A1"})
    with pytest.raises(ValidationError):
        _out(GOOD, greeting="Thanks! Can you share more?")
    out, _ = _out(GOOD, greeting="Thanks for reporting the 1.24.9 crash.")   # restating the title is fine
    assert out.greeting
