"""Regex extractors and duplicate/fix/release derivations, on synthetic fixtures (no network, no DB)."""

import json
from datetime import datetime
from pathlib import Path

import pytest

from firstpass import derive

REPO = "owner/repo"
FIX = json.loads((Path(__file__).parent / "fixtures" / "mini_repo.json").read_text())


def _dt(rows):
    out = []
    for r in rows:
        r = dict(r)
        for k in ("created_at", "closed_at", "merged_at", "published_at"):
            if r.get(k):
                r[k] = datetime.fromisoformat(r[k].replace("Z", "+00:00"))
        out.append(r)
    return out


@pytest.fixture
def data():
    return {k: _dt(v) for k, v in FIX.items() if not k.startswith("_")}


# ---- extract_duplicate_refs -------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("Duplicate of #123", [123]),
    ("duplicate of #123", [123]),
    ("This duplicates #45.", [45]),
    ("Closing as a duplicate of issue #7", [7]),
    ("dup of #8 and dupe: #9", [8, 9]),
    ("duplicate of https://github.com/owner/repo/issues/77", [77]),
    ("duplicate of https://github.com/other/repo/issues/77", []),
    ("This is not a duplicate of #5", []),
    ("isn't a duplicate of #5", []),
    ("> Duplicate of #5\nThanks, reopening.", []),
    ("```\n# duplicate of #5\n```", []),
    ("Duplicate of #12\nduplicate of #12", [12]),
    ("see #123, probably related", []),
    (None, []),
])
def test_extract_duplicate_refs(text, expected):
    assert derive.extract_duplicate_refs(text, REPO) == expected


def test_extract_issue_mentions():
    text = ("See #12 and https://github.com/owner/repo/issues/40, also #12 again.\n"
            "> quoted #99\n&#39; entity, path/#7, foo#8")
    assert derive.extract_issue_mentions(text, REPO) == [12, 40]


def test_resolve_label_target_prefers_explicit_then_closest():
    t0 = datetime(2024, 1, 10, tzinfo=__import__("datetime").timezone.utc)
    from datetime import timedelta
    issue = {"number": 100}
    cs = [
        {"id": 1, "author": "m", "author_association": "MEMBER", "body": "see #20",
         "created_at": t0 + timedelta(hours=1)},
        {"id": 2, "author": "m", "author_association": "MEMBER", "body": "maybe #30",
         "created_at": t0 + timedelta(hours=5)},
        {"id": 3, "author": "m", "author_association": "MEMBER", "body": "Duplicate of #40",
         "created_at": t0 + timedelta(days=3)},
    ]
    nos = {20, 30, 40, 100, 150}
    assert derive.resolve_label_target(issue, t0, cs, {}, nos, REPO) == (40, "comment:3")
    assert derive.resolve_label_target(issue, t0, cs[:2], {}, nos, REPO) == (20, "comment:1")
    newer_first = [{**cs[0], "body": "see #150 and #20"}]
    assert derive.resolve_label_target(issue, t0, newer_first, {}, nos, REPO)[0] == 20
    assert derive.resolve_label_target(issue, t0 + timedelta(days=30), cs, {}, nos, REPO) == (None, None)


# ---- extract_fix_refs ---------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("Fixes #12", [12]),
    ("closes #3, #4 and #5", [3, 4, 5]),
    ("Resolved: #9", [9]),
    ("Fix for #1234: crash on open", [1234]),
    ("fixes issue #8", [8]),
    ("fixes https://github.com/owner/repo/issues/42", [42]),
    ("prefix #12", []),
    ("Related to #12", []),
    ("fixed the docs. See #3", []),
    ("> fixes #1\nno it does not", []),
])
def test_extract_fix_refs(text, expected):
    assert derive.extract_fix_refs(text, REPO) == expected


# ---- release notes / changes.txt ---------------------------------------------

def test_extract_release_fixed_rst_and_bare():
    body = (
        "Fixed issues:\n\n"
        "* **Fixed** `4755 <https://github.com/owner/repo/issues/4755>`_: a thing\n"
        "* **Fixed** #4756\n\n"
        "Other:\n\n"
        "* Improved X, see #9999\n"
        "* **Fixed** `#1351 <https://github.com/owner/repo/discussions/1351>`_. not an issue\n"
    )
    assert derive.extract_release_fixed(body, REPO) == [4755, 4756]


def test_parse_changes_txt():
    text = (
        "Change Log\n==========\n\n"
        "**Changes in next version**\n\nFixed issues:\n\n"
        "* **Fixed** `30 <https://github.com/owner/repo/issues/30>`_: x\n\n"
        "**Changes in version 1.1** (2024-03-05)\n\nFixed issues:\n\n"
        "* **Fixed** `12 <https://github.com/owner/repo/issues/12>`_: y\n\n"
        "**Changes in Version 1.0**\n\n"
        "* **Fixed** `#10 <https://github.com/owner/repo/issues/10>`_. z\n"
    )
    secs = derive.parse_changes_txt(text, REPO)
    assert [(s["version"], s["date"], s["fixed"]) for s in secs] == [
        ("next", None, [30]), ("1.1", "2024-03-05", [12]), ("1.0", None, [10])]


# ---- maintainers ------------------------------------------------------------------

def test_compute_maintainers(data):
    m = derive.compute_maintainers(data["issues"], data["comments"], data["label_events"],
                                   data["timeline_events"])
    assert m["maint"].startswith("association:MEMBER")
    assert m["triager"] == "labeled_others_issue"  # CONTRIBUTOR who labels others' issues
    assert "randomuser" not in m and "erin" not in m


# ---- duplicates ---------------------------------------------------------------------

def test_derive_duplicate_links(data):
    m = derive.compute_maintainers(data["issues"], data["comments"], data["label_events"],
                                   data["timeline_events"])
    rows = derive.derive_duplicate_links(data["issues"], data["comments"], data["timeline_events"],
                                         data["label_events"], m, REPO)
    got = sorted((r["issue_number"], r["source"], r["duplicate_of"]) for r in rows)
    assert got == sorted([
        (11, "state_reason", None),
        (11, "marked_as_duplicate", 10),  # target resolved from maint's comment 31s earlier
        (11, "comment", 10),
        (11, "label", 10),                 # resolved from maint's comment 10s before the label
        (13, "label", None),               # current label, no event, no maintainer comment
        (14, "comment", 12),               # issue author's own comment counts
        (15, "label", 12),                 # '#12' from maint 2 days after label; PR #50,
    ])                                     # randomuser's #14 and the 45-day-later #10 ignored
    lab15 = next(r for r in rows if r["issue_number"] == 15)
    assert lab15["target_evidence"] == "comment:1006"
    # randomuser's guess on #12 and the negated maintainer comment are excluded
    assert not any(r["issue_number"] == 12 for r in rows)
    sr = next(r for r in rows if r["source"] == "state_reason")
    assert sr["actor"] == "maint"


# ---- fixes and releases ---------------------------------------------------------

def test_derive_issue_fixes(data):
    rows = derive.derive_issue_fixes(data["issues"], data["prs"], data["timeline_events"], REPO)
    got = sorted((r["issue_number"], r["pr_number"], r["source"]) for r in rows)
    assert got == [
        (10, 50, "closing_reference"),  # closed event commit == PR 50 merge sha
        (10, 50, "pr_body"),
        (12, 51, "cross_reference"),    # other/repo xref ignored
        (12, 51, "pr_body"),            # "Fix for #12" in title
        (14, 51, "pr_body"),            # "resolves #14"; #999 is not an issue; PR 52/53 unmerged
    ]


def test_derive_issue_releases(data):
    fixes = derive.derive_issue_fixes(data["issues"], data["prs"], data["timeline_events"], REPO)
    secs = [{"version": "next", "date": None, "fixed": [13]},
            {"version": "1.1", "date": "2024-03-05", "fixed": [12]}]
    rows = derive.derive_issue_releases(data["issues"], data["prs"], fixes, data["releases"],
                                        secs, REPO)
    got = sorted((r["issue_number"], r["release_tag"], r["source"]) for r in rows)
    assert got == [
        (10, "1.0", "pr_merge"),       # merged 01-04, next stable release 01-10
        (10, "1.0", "release_notes"),  # '#12' under Other: is not a fix
        (12, "1.1", "changes_txt"),
        (12, "1.1", "pr_merge"),       # merged 02-25; 1.1rc1 is a prerelease, skipped
        (13, "next", "changes_txt"),
        (14, "1.1", "pr_merge"),
    ]
