"""Label ground truth: alias mapping, TRIAGE/LIFECYCLE classes, labels_at_triage()."""

from __future__ import annotations

import tomllib
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

# Old or duplicate label names -> current canonical name. None = label deleted,
# drop its events. Built from label_events vs current labels (see infer_aliases):
#   - "documentation bug" (26/26 issues) and "documentation" (9/9) now carry
#     "documentation issue" with no labeled event for it: GitHub label renames.
#   - "Announcement" (4/4) -> "announcement": rename (case only).
#   - "has test" (2025-08..2026-10) and "Has a test" (2026-09..): two live labels
#     with the same meaning; the newer name wins.
#   - "v1.7": 2015 version label, deleted; no successor.
LABEL_ALIASES: dict[str, str | None] = {
    "documentation bug": "documentation issue",
    "documentation": "documentation issue",
    "Announcement": "announcement",
    "has test": "Has a test",
    "v1.7": None,
}

CLASSES_FILE = Path(__file__).with_name("label_classes.toml")
MIN_EXAMPLES = 15


def canonical(name: str) -> str | None:
    return LABEL_ALIASES.get(name, name)


def load_label_classes(path: Path = CLASSES_FILE) -> dict[str, str]:
    """label -> 'TRIAGE' | 'LIFECYCLE'. Raises if a label is listed twice."""
    cfg = tomllib.loads(path.read_text())
    out: dict[str, str] = {}
    for cls in ("triage", "lifecycle"):
        for name in cfg[cls]["labels"]:
            if name in out:
                raise ValueError(f"label {name!r} listed in more than one class")
            out[name] = cls.upper()
    return out


def infer_aliases(label_events: list[dict], current_labels: dict[int, set[str]],
                  label_names: set[str], *, min_support: int = 3,
                  min_share: float = 0.9) -> list[dict]:
    """Suggest renames: a label seen in events but absent from the repo, where
    >= min_share of the issues that got it now carry one current label that was
    never applied by an event (GitHub renames keep the label on the issue but
    leave old events under the old name). Returns suggestions for review."""
    got: dict[str, set[int]] = defaultdict(set)
    evented: dict[int, set[str]] = defaultdict(set)
    for e in label_events:
        if e["action"] == "labeled":
            got[e["label"]].add(e["issue_number"])
            evented[e["issue_number"]].add(e["label"])
    out = []
    for old, issues in got.items():
        if old in label_names or len(issues) < min_support:
            continue
        counts: dict[str, int] = defaultdict(int)
        for n in issues:
            for cur in current_labels.get(n, set()) - evented[n]:
                counts[cur] += 1
        if counts:
            new, c = max(counts.items(), key=lambda kv: kv[1])
            out.append(dict(old=old, new=new, support=c, issues=len(issues),
                            share=c / len(issues), accepted=c / len(issues) >= min_share))
        else:
            out.append(dict(old=old, new=None, support=0, issues=len(issues), share=0.0,
                            accepted=False))
    return sorted(out, key=lambda r: r["old"])


AUTO_LABEL_SECONDS = 60  # template auto-labels are applied at creation, by the reporter
RULES = ("loose", "strict")


def is_auto_label(e: dict, issue: dict, maintainers: set[str]) -> bool:
    """A label the issue template applied: labeled by the reporter (not a
    maintainer) within AUTO_LABEL_SECONDS of creation."""
    return (e["action"] == "labeled" and e.get("actor") is not None
            and e.get("actor") == issue.get("author") and e.get("actor") not in maintainers
            and (e["created_at"] - issue["created_at"]).total_seconds() <= AUTO_LABEL_SECONDS)


def labels_at_triage(issue: dict, events: list[dict], maintainers: set[str],
                     classes: dict[str, str], days: int = 7, rule: str = "loose",
                     maintainer_comment_times: list[datetime] | tuple = ()) -> dict[str, dict]:
    """TRIAGE labels on `issue` at created_at + days (net state), after alias mapping.

    strict: only labels a maintainer added inside the window count.
    loose:  strict, plus template auto-labels that were still on the issue at
            the horizon, provided a maintainer commented within the window
            (so a maintainer saw the issue and left the label in place).
    A label added then removed inside the window does not count.
    Returns {label: {"labeled_at", "actor", "source": maintainer|template_confirmed}}.
    """
    if rule not in RULES:
        raise ValueError(f"rule must be one of {RULES}")
    horizon: datetime = issue["created_at"] + timedelta(days=days)
    state: dict[str, dict] = {}
    for e in sorted(events, key=lambda e: (e["created_at"], e.get("id", 0))):
        if e["created_at"] > horizon:
            break
        name = canonical(e["label"])
        if name is None or classes.get(name) != "TRIAGE":
            continue
        if e["action"] == "labeled":
            if e.get("actor") in maintainers:
                state[name] = {"labeled_at": e["created_at"], "actor": e.get("actor"),
                               "source": "maintainer"}
            elif rule == "loose" and is_auto_label(e, issue, maintainers):
                state[name] = {"labeled_at": e["created_at"], "actor": e.get("actor"),
                               "source": "template_confirmed"}
        else:
            state.pop(name, None)
    confirmed = any(issue["created_at"] <= t <= horizon for t in maintainer_comment_times)
    return {k: v for k, v in state.items() if v["source"] == "maintainer" or confirmed}


def labels_as_of(events: list[dict], as_of: datetime, classes: dict[str, str] | None = None,
                 cls: str | None = "TRIAGE") -> set[str]:
    """Labels on an issue strictly before `as_of`, replayed from label events
    (never the current snapshot), after alias mapping. With `classes`, keep
    only labels of class `cls`."""
    state: set[str] = set()
    for e in sorted(events, key=lambda e: (e["created_at"], e.get("id", 0))):
        if e["created_at"] >= as_of:
            break
        name = canonical(e["label"])
        if name is None or (classes is not None and cls and classes.get(name) != cls):
            continue
        if e["action"] == "labeled":
            state.add(name)
        else:
            state.discard(name)
    return state
