"""Alias inference, classification config and labels_at_triage (synthetic data)."""

from datetime import datetime, timedelta, timezone

from firstpass import labels

T0 = datetime(2024, 1, 1, tzinfo=timezone.utc)
CLASSES = {"bug": "TRIAGE", "not a bug": "TRIAGE", "documentation issue": "TRIAGE",
           "Fixed in next release": "LIFECYCLE"}
M = {"maint"}


def ev(i, label, action, actor, hours):
    return dict(id=i, issue_number=1, label=label, action=action, actor=actor,
                created_at=T0 + timedelta(hours=hours))


def test_config_covers_all_known_labels_once():
    cls = labels.load_label_classes()
    assert set(cls.values()) == {"TRIAGE", "LIFECYCLE"}
    for old, new in labels.LABEL_ALIASES.items():
        assert new is None or new in cls, f"alias target {new!r} not classified"


def test_labels_at_triage_rules():
    issue = {"number": 1, "created_at": T0}
    events = [
        ev(1, "bug", "labeled", "reporter", 0),                 # auto-label by reporter: ignored
        ev(2, "bug", "labeled", "maint", 1),
        ev(3, "bug", "unlabeled", "maint", 30),                 # corrected within window
        ev(4, "not a bug", "labeled", "maint", 30),
        ev(5, "documentation bug", "labeled", "maint", 2),      # alias -> documentation issue
        ev(6, "Fixed in next release", "labeled", "maint", 3),  # LIFECYCLE: ignored
        ev(7, "question", "labeled", "maint", 1),               # unclassified -> ignored
    ]
    out = labels.labels_at_triage(issue, events, M, CLASSES, days=7)
    assert set(out) == {"not a bug", "documentation issue"}
    assert out["not a bug"]["actor"] == "maint"


def test_labels_after_window_do_not_count():
    issue = {"number": 1, "created_at": T0}
    out = labels.labels_at_triage(issue, [ev(1, "bug", "labeled", "maint", 24 * 8)], M, CLASSES, days=7)
    assert out == {}
    out = labels.labels_at_triage(issue, [ev(1, "bug", "labeled", "maint", 24 * 8)], M, CLASSES, days=10)
    assert set(out) == {"bug"}


def test_infer_aliases_detects_rename():
    events = [dict(issue_number=n, label="old docs", action="labeled") for n in (1, 2, 3)]
    events += [dict(issue_number=n, label="gone", action="labeled") for n in (4, 5, 6)]
    current = {1: {"docs"}, 2: {"docs"}, 3: {"docs", "bug"}}
    sugg = {s["old"]: s for s in labels.infer_aliases(events, current, {"docs", "bug"})}
    assert sugg["old docs"]["new"] == "docs" and sugg["old docs"]["accepted"]
    assert sugg["gone"]["new"] is None and not sugg["gone"]["accepted"]
