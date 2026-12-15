"""Public dashboard snapshot: an explicit allowlist of fields, applied to the dashboard view.

Only fields named in SCHEMA reach public_dashboard/data/snapshot.json. Issue bodies, comments, errors,
tokens, keys, file paths and anything from .env are never named here, so they can't get in.

Schema language:
  LEAF          a scalar (str, int, float, bool, None)
  [LEAF]        a list of scalars
  [ {...} ]     a list of objects, each filtered by the inner schema
  {...}         an object: only these keys are kept
  {ANY: s}      an object with arbitrary keys (e.g. label names), each value filtered by s
Any field may be null.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from triagist.llm_tasks import FOOTER

LEAF = "leaf"
ANY = "*"

# Columns of each backtest table, exactly as the dashboard shows them.
_LABEL_ROW = {k: LEAF for k in ("Setup", "Macro F1", "Macro P", "Macro R", "Recent F1", "Post-cutoff F1",
                                "bug+upstream merged F1")}
_DUP_ROW = {k: LEAF for k in ("Method", "Precision", "Recall", "False alarms", "Suggestions / month",
                              "Precision at real rate")}
_MISSING_ROW = {k: LEAF for k in ("Field", "Flagged", "Asked", "Precision", "Recall")}
_FIXED_ROW = {k: LEAF for k in ("Variant", "Suggestions", "Right", "Precision")}
_POLICY_ROW = {k: LEAF for k in ("Label", "Threshold", "Held-out precision", "Held-out correct / suggested")}

SCHEMA = {
    "snapshot_generated_at": LEAF,
    "repo": LEAF, "pipeline": LEAF, "budget": LEAF, "daily_cap": LEAF, "spent": LEAF,
    "issues": [{
        "issue_number": LEAF, "title": LEAF, "url": LEAF, "mode": LEAF,
        "issue_created_at": LEAF, "predicted_at": LEAF,
        "post": LEAF, "draft_reply": LEAF, "cost_usd": LEAF,
        "plan": {
            "labels": [{"label": LEAF, "confidence": LEAF, "similar": [LEAF]}],
            "missing": [{"field": LEAF, "name": LEAF}],
            "skipped": [LEAF],
        },
        "maintainer": {
            "first_reply_at": LEAF, "first_reply_url": LEAF, "asked": [LEAF], "labels_added": [LEAF],
            "state": LEAF, "state_reason": LEAF,
        },
        "score": {
            "final": LEAF,
            "details": {
                "suggested": [LEAF], "truth": [LEAF], "asks": [LEAF], "asked": [LEAF], "missed": [LEAF],
                "has_truth": LEAF, "posted": LEAF, "labels": {ANY: {"tp": LEAF}},
            },
        },
    }],
    "summary": {k: LEAF for k in ("n", "final", "posted", "with_truth", "labels_suggested", "labels_right",
                                  "label_precision", "label_recall", "asks", "ask_hits", "ask_precision")},
    "tables": {
        "labels": {"n_all": LEAF, "n_recent": LEAF, "n_post_cutoff": LEAF, "rows": [_LABEL_ROW]},
        "duplicates": {"n_pos": LEAF, "n_neg": LEAF, "ceiling": LEAF, "rows": [_DUP_ROW]},
        "missing_info": {"n": LEAF, "rows": [_MISSING_ROW]},
        "fixed_in": {"n": LEAF, "n_truth_any": LEAF, "rows": [_FIXED_ROW]},
        "sample_file": {"precision": LEAF, "tp": LEAF, "flagged": LEAF},
        "policy": [_POLICY_ROW],
        "held_out_policy": {k: LEAF for k in ("label_precision", "labels_right", "labels_suggested", "posted", "n")},
    },
    "llm_calls": [{k: LEAF for k in ("day", "purpose", "calls", "cost", "input_tokens", "output_tokens")}],
}

# Anything that looks like a secret or a local path fails validation even inside an allowed field.
SECRET_RE = re.compile(r"sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{8,}|github_pat_|gh[osu]_[A-Za-z0-9]{8,}"
                       r"|BEGIN [A-Z ]*PRIVATE KEY|/Users/|/home/|\.pem\b|\.env\b")

_SCALARS = (str, int, float, bool, type(None))

# Drafts stored before the rename end with the old footer. The snapshot shows the current one; the database
# keeps what was actually drafted.
LEGACY_FOOTER = "<sub>Automated suggestions by firstpass; please ignore if not helpful.</sub>"
CURRENT_FOOTER = FOOTER.strip()


def pick(obj, schema):
    """Keep only what the schema names. Unknown keys are dropped; wrong shapes become None."""
    if obj is None:
        return None
    if schema == LEAF:
        return obj if isinstance(obj, _SCALARS) else None
    if isinstance(schema, list):
        return [pick(x, schema[0]) for x in obj] if isinstance(obj, list) else None
    if not isinstance(obj, dict):
        return None
    if ANY in schema:
        return {str(k): pick(v, schema[ANY]) for k, v in obj.items()}
    return {k: pick(obj[k], s) for k, s in schema.items() if k in obj}


def violations(obj, schema=SCHEMA, path: str = "") -> list[str]:
    """Every place the data does not fit the allowlist, or holds a body field or a key-like string."""
    out = []
    if obj is None:                       # a missing object or list (e.g. an unscored issue) is fine
        return out
    if schema == LEAF:
        if not isinstance(obj, _SCALARS):
            out.append(f"{path}: expected a scalar, got {type(obj).__name__}")
        elif isinstance(obj, str) and SECRET_RE.search(obj):
            out.append(f"{path}: looks like a secret or a local path")
        return out
    if isinstance(schema, list):
        if not isinstance(obj, list):
            return [f"{path}: expected a list"]
        for i, x in enumerate(obj):
            out += violations(x, schema[0], f"{path}[{i}]")
        return out
    if not isinstance(obj, dict):
        return [f"{path}: expected an object"]
    for k, v in obj.items():
        p = f"{path}.{k}" if path else str(k)
        if "body" in str(k).lower():
            out.append(f"{p}: body fields are never allowed")
        if SECRET_RE.search(str(k)):
            out.append(f"{p}: key looks like a secret or a local path")
        if ANY in schema:
            out += violations(v, schema[ANY], p)
        elif k not in schema:
            out.append(f"{p}: not on the allowlist")
        else:
            out += violations(v, schema[k], p)
    return out


def make_snapshot(view: dict, now: datetime | None = None) -> dict:
    snap = pick(view, SCHEMA)
    for issue in snap.get("issues") or []:
        if isinstance(issue.get("draft_reply"), str):
            issue["draft_reply"] = issue["draft_reply"].replace(LEGACY_FOOTER, CURRENT_FOOTER)
    snap["snapshot_generated_at"] = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    bad = violations(snap)
    if bad:
        raise ValueError("snapshot failed the allowlist check:\n  " + "\n  ".join(bad[:20]))
    return snap
