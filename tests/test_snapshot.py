"""The public dashboard snapshot holds only allowlisted fields: no bodies, no secrets, nothing unlisted."""

import ast
import json

import pytest

from triagist.config import PROJECT_ROOT
from triagist.snapshot import CURRENT_FOOTER, LEGACY_FOOTER, SCHEMA, make_snapshot, violations

SNAPSHOT = PROJECT_ROOT / "public_dashboard" / "data" / "snapshot.json"
PUBLIC = PROJECT_ROOT / "public_dashboard"
KEY_LIKE = ["sk-", "ghp_", "github_pat_", "BEGIN PRIVATE KEY"]


def _keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _keys(v)
    elif isinstance(obj, list):
        for x in obj:
            yield from _keys(x)


def _view(**issue_extra):
    issue = dict(issue_number=7, title="Crash on open", url="https://github.com/o/r/issues/7", mode="live",
                 issue_created_at="2026-12-01T10:00:00+00:00", predicted_at="2026-12-01T10:01:00+00:00",
                 post=True, draft_reply="Thanks! This may be a bug report.", error=None, cost_usd=0.0006,
                 plan=dict(labels=[dict(label="bug", confidence=0.8, similar=[1, 2])],
                           missing=[dict(field="reproduction", name="sample file")], skipped=[]),
                 maintainer=dict(first_reply_at=None, first_reply_url=None, asked=[], labels_added=["bug"],
                                 state="open", state_reason=None),
                 score=dict(final=False, details=dict(suggested=["bug"], truth=["bug"], asks=[], asked=[], missed=[],
                                                      has_truth=True, posted=True, labels={"bug": {"tp": True}},
                                                      label_tp=1, label_fp=0, label_fn=0, ask_hits=0)))
    issue.update(issue_extra)
    return dict(repo="o/r", pipeline="v1", budget=3.0, daily_cap=0.05, spent=0.1, shadow_today=0.01,
                status=dict(has_run=True, last_poll_at="2026-12-01T10:00:00+00:00", github_remaining=4999,
                            last_list_status=304),
                issues=[issue], summary=None, tables={}, llm_calls=[])


def test_committed_snapshot_is_clean():
    assert SNAPSHOT.exists(), "run: uv run python scripts/export_snapshot.py"
    text = SNAPSHOT.read_text()
    snap = json.loads(text)
    assert snap.get("snapshot_generated_at")
    assert violations(snap) == []
    assert not [k for k in _keys(snap) if "body" in str(k).lower()]
    for s in KEY_LIKE:
        assert s not in text, f"snapshot contains a key-like string: {s}"


def test_unlisted_fields_are_dropped():
    snap = make_snapshot(_view(body="full issue text", error="Traceback in /Users/me/x.py",
                               comments=["a maintainer comment"]))
    issue = snap["issues"][0]
    assert "body" not in issue and "error" not in issue and "comments" not in issue
    assert "status" not in snap and "shadow_today" not in snap      # live-only
    assert "label_tp" not in issue["score"]["details"]
    assert violations(snap) == []


@pytest.mark.parametrize("secret", ["sk-ant-api03-abcdefghijkl", "ghp_abcdefghijklmnop", "github_pat_11ABC",
                                    "-----BEGIN RSA PRIVATE KEY-----", "/Users/someone/.config/app.pem"])
def test_key_like_strings_fail_even_in_allowed_fields(secret):
    with pytest.raises(ValueError):
        make_snapshot(_view(title=f"see {secret}"))


def test_validator_flags_body_and_unknown_fields():
    snap = make_snapshot(_view())
    snap["issues"][0]["body"] = "x"
    snap["extra"] = 1
    bad = violations(snap)
    assert any("body" in b for b in bad)
    assert any(b.startswith("extra") for b in bad)


def test_schema_never_names_a_body():
    assert not [k for k in _keys(SCHEMA) if "body" in str(k).lower()]


def test_public_app_imports_only_streamlit_and_pandas():
    allowed = {"__future__", "json", "pathlib", "datetime", "html", "pandas", "streamlit", "triagist_view"}
    for f in PUBLIC.glob("*.py"):
        tree = ast.parse(f.read_text())
        mods = {(n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        mods |= {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        assert mods <= allowed, f"{f.name} imports {mods - allowed}"
    reqs = (PUBLIC / "requirements.txt").read_text().split()
    assert sorted(r.split("==")[0] for r in reqs) == ["pandas", "streamlit"] and all("==" in r for r in reqs)


def test_old_footer_is_replaced_in_snapshot_only():
    view = _view(draft_reply="This may be a bug report.\n\n" + LEGACY_FOOTER)
    snap = make_snapshot(view)
    assert snap["issues"][0]["draft_reply"].endswith(CURRENT_FOOTER)
    assert "firstpass" not in json.dumps(snap)
    assert view["issues"][0]["draft_reply"].endswith(LEGACY_FOOTER)      # the source data is left alone


def test_committed_snapshot_has_no_old_footer():
    assert "firstpass" not in SNAPSHOT.read_text()
