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


def _dup_rows():
    # 10 duplicates (original = 100+i, ranked first) and 10 non-duplicates.
    rows = []
    for i in range(10):
        rows.append(dict(positive=True, original=100 + i, cands=[100 + i, 200 + i], top1_sim=0.9,
                         probs={100 + i: 0.9 if i < 8 else 0.2, 200 + i: 0.1}))
    for i in range(10):
        rows.append(dict(positive=False, original=None, cands=[300 + i, 400 + i], top1_sim=0.85,
                         probs={300 + i: 0.6 if i == 0 else 0.05, 400 + i: 0.0}))
    return rows


def test_cv_dup_holds_out_each_query_and_matches_in_sample_when_stable():
    from firstpass.backtest import blend_best, cv_dup, llm_best
    rows = _dup_rows()
    assert llm_best(rows[0]) == (100, 0.9)
    assert blend_best(rows[0], 0.5)[0] == 100          # rank 1 + high probability
    r = cv_dup(rows, "llm", base_rate=0.05, kind="loo")
    m = r["cv"]
    # F1 prefers a threshold <= 0.2 (10 correct + 1 false alarm, F1 0.95) over (0.6, 0.9] (8 correct, F1 0.89)
    assert (m["correct"], m["false_alarms"], m["wrong_candidate"]) == (10, 1, 0)
    assert 0.1 < r["chosen_threshold_median"] <= 0.2
    k5 = cv_dup(rows, "llm", base_rate=0.05, kind="5fold", seed=1)
    assert k5["cv"]["n_pos"] == 10 and k5["cv"]["n_neg"] == 10


def test_cv_dup_does_not_use_held_out_query():
    from firstpass.backtest import cv_dup
    # one duplicate with a unique score: in LOO, its own score cannot set the threshold.
    rows = [dict(positive=True, original=1, cands=[1], top1_sim=0.9, probs={1: 0.35}),
            dict(positive=False, original=None, cands=[2], top1_sim=0.9, probs={2: 0.3}),
            dict(positive=False, original=None, cands=[3], top1_sim=0.9, probs={3: 0.3})]
    # in-sample: threshold 0.35 flags only the duplicate (perfect); held out it has no positive to learn from
    r = cv_dup(rows, "llm", base_rate=0.05, kind="loo")
    assert r["full_fit"]["in_sample"]["f1"] == 1.0
    assert r["cv"]["correct"] == 0


def test_duplicate_policy_silent_when_precision_low():
    from firstpass.backtest import duplicate_policy
    m = dict(correct=10, wrong_candidate=0, n_pos=40, false_alarms=4, n_neg=40)
    pol = duplicate_policy(m, base_rate=0.026, per_month=100)
    # right = 100*0.026*0.25 = 0.65; suggestions = 0.65 + 100*0.974*0.1 = 10.39
    assert pol["point"]["right_per_month"] == 0.65 and pol["point"]["suggestions_per_month"] == 10.39
    assert pol["point"]["precision"] < 0.5 and not pol["speak"]
    assert pol["conservative"]["precision"] < pol["point"]["precision"]
    m0 = dict(correct=30, wrong_candidate=0, n_pos=40, false_alarms=0, n_neg=40)
    assert duplicate_policy(m0, 0.026, 100)["speak"]       # zero observed false alarms -> point precision 1.0
