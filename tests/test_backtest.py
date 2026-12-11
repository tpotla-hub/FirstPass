"""Backtest metrics and baseline predictors (no DB)."""

from datetime import datetime, timedelta, timezone

from firstpass.backtest import Data, Majority, TemplateOnly, label_metrics

T0 = datetime(2024, 1, 1, tzinfo=timezone.utc)


def test_label_metrics_counts():
    truth = {1: {"bug"}, 2: {"question"}, 3: {"bug", "question"}}
    pred = {1: {"bug"}, 2: {"bug"}, 3: set()}
    m = label_metrics(pred, truth, ["bug", "question"])
    assert m["per_label"]["bug"] == dict(support=2, predicted=2, tp=1, fp=1, fn=1,
                                         precision=0.5, recall=0.5, f1=0.5)
    assert m["per_label"]["question"]["f1"] == 0.0
    assert m["macro"]["f1"] == 0.25 and m["n_with_prediction"] == 2


def _data(issues, truth, events=None):
    return Data(conn=None, rule="loose", snapshot=T0, issues=issues, events=events or {},
                truth=truth, predictable=["bug", "question"], maintainers={"maint"})


def test_majority_uses_only_truth_final_before_creation():
    issues = {n: dict(number=n, created_at=T0 + timedelta(days=d), author="u")
              for n, d in [(1, 0), (2, 1), (3, 2), (4, 20)]}
    truth = {1: {"question"}, 2: {"bug"}, 3: {"bug"}, 4: {"question"}}
    data = _data(issues, truth)
    # issue 4 at day 20: truth of 1,2,3 is final (day 7-9) -> bug (2) beats question (1)
    assert Majority().scores(data, 4) == {"bug": 1.0}
    # an issue created on day 8: only #1 (final day 7) is known; #2/#3 not yet final
    issues[5] = dict(number=5, created_at=T0 + timedelta(days=8), author="u")
    assert Majority().scores(data, 5) == {"question": 1.0}
    # nothing final yet -> no prediction
    issues[6] = dict(number=6, created_at=T0 + timedelta(days=3), author="u")
    assert Majority().scores(data, 6) == {}


def test_template_only_uses_auto_label_at_creation_only():
    issues = {1: dict(number=1, created_at=T0, author="rep")}
    events = {1: [dict(id=1, label="bug", action="labeled", actor="rep", created_at=T0 + timedelta(seconds=2)),
                  dict(id=2, label="question", action="labeled", actor="maint", created_at=T0 + timedelta(hours=1))]}
    assert TemplateOnly().scores(_data(issues, {}, events), 1) == {"bug": 1.0}


def test_merged_view_folds_upstream_bug_into_bug():
    from firstpass.backtest import dup_flag_metrics, merged_data, merged_scores
    issues = {n: dict(number=n, created_at=T0, author="u") for n in (1, 2)}
    data = Data(conn=None, rule="loose", snapshot=T0, issues=issues, events={},
                truth={1: {"upstream bug"}, 2: {"bug", "upstream bug", "question"}},
                predictable=["bug", "question", "upstream bug"], maintainers=set())
    m = merged_data(data)
    assert m.predictable == ["bug", "question"]
    assert m.truth[1] == {"bug"} and m.truth[2] == {"bug", "question"}
    assert data.truth[1] == {"upstream bug"}  # original untouched
    assert merged_scores({1: {"upstream bug": 0.7, "bug": 0.2, "question": 0.1}}) == {1: {"bug": 0.7, "question": 0.1}}
    # predicting `upstream bug` for a `bug` issue is a hit in the merged view
    pred = {n: {l for l, v in s.items() if v >= 0.5} for n, s in merged_scores({1: {"upstream bug": 0.9}}).items()}
    assert label_metrics(pred, m.truth, m.predictable)["per_label"]["bug"]["tp"] == 1

    # duplicate recall against the reachable ceiling (original among candidates)
    rows = [dict(positive=True, original=10, cands=[10, 11], flag=10),
            dict(positive=True, original=20, cands=[21, 22], flag=None),
            dict(positive=False, original=None, cands=[30], flag=30)]
    (r,) = dup_flag_metrics(rows, lambda row, t: row["flag"], [0.5], base_rate=0.1)
    assert (r["correct"], r["n_pos"], r["n_reachable"]) == (1, 2, 1)
    assert r["recall"] == 0.5 and r["recall_reachable"] == 1.0 and r["false_alarms"] == 1
