"""Leak-free backtest harness.

Issues are replayed in creation order. A predictor sees an issue the way a bot
would at creation time: its own title/body, and everything else through
retrieve.search(as_of=created_at), which enforces the leakage rule. Truth for
an issue is its label_truth (fixed at created_at + 7 days), never shown to
predictors for that issue.

Rolling-origin evaluation (Prompt 5):
  test   every issue with predictable truth created in [2019-01-01, S - 7 d),
         S = data snapshot. Each issue is predicted from data before its own
         created_at only.
  warm-up  issues with truth before 2019: never scored, only used to tune
         thresholds for 2019.
  thresholds  for scored predictors (kNN, LLM) re-tuned once per calendar year Y
         on issues whose truth was final (created + 7 d) before Jan 1 of Y.
  slices  all / recent (last 12 months) / post_cutoff (created after the LLM's
         training-data cutoff, so the model cannot have seen them).
"""

from __future__ import annotations

import random
import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Protocol

import psycopg

from firstpass.embed import MODEL_NAME
from firstpass.labels import canonical, is_auto_label
from firstpass.parse import PARSE_VERSION
from firstpass.retrieve import search

TRUTH_DAYS = 7
SEED = 42
THRESHOLDS = [round(0.05 * i, 2) for i in range(2, 19)]  # 0.10 .. 0.90
ROLLING_START = datetime(2019, 1, 1, tzinfo=timezone.utc)
# Claude Haiku 5.5 training-data cutoff is June 2026 (models overview, fetched 2026-12-10).
MODEL_CUTOFF = datetime(2026, 7, 1, tzinfo=timezone.utc)


# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------

@dataclass
class Data:
    conn: psycopg.Connection
    rule: str
    snapshot: datetime
    issues: dict[int, dict]                     # number -> {number, created_at, author}
    events: dict[int, list[dict]]               # label events per issue
    truth: dict[int, set[str]]                  # predictable truth labels per issue (rule applied)
    predictable: list[str]
    maintainers: set[str]
    test: list[int] = field(default_factory=list)    # scored issues (rolling origin, 2019+)
    warm: list[int] = field(default_factory=list)    # pre-2019 issues with truth (threshold tuning only)
    _nbrs: dict = field(default_factory=dict)

    def created(self, n: int) -> datetime:
        return self.issues[n]["created_at"]

    def neighbours(self, n: int, mode: str = "hybrid", k: int = 10):
        """retrieve.search at the issue's creation time (cached; shared by kNN and the LLM)."""
        key = (n, mode, k)
        if key not in self._nbrs:
            self._nbrs[key] = search(self.conn, n, k=k, mode=mode, as_of=self.created(n))
        return self._nbrs[key]

    def slices(self) -> dict[str, list[int]]:
        recent = self.snapshot - timedelta(days=365)
        return dict(all=self.test,
                    recent=[n for n in self.test if self.created(n) >= recent],
                    post_cutoff=[n for n in self.test if self.created(n) >= MODEL_CUTOFF])


def load_data(conn: psycopg.Connection, rule: str = "loose", sample: int | None = None,
              seed: int = SEED) -> Data:
    snapshot = conn.execute("SELECT max(fetched_at) FROM repo_docs").fetchone()[0] or datetime.now(timezone.utc)
    issues = {n: dict(number=n, created_at=c, author=a) for n, c, a in
              conn.execute("SELECT number, created_at, author FROM issues")}
    events = defaultdict(list)
    for i, n, l, a, act, c in conn.execute(
            "SELECT id, issue_number, label, action, actor, created_at FROM label_events"):
        events[n].append(dict(id=i, issue_number=n, label=l, action=a, actor=act, created_at=c))
    predictable = [r[0] for r in conn.execute(
        "SELECT label FROM label_truth_stats WHERE rule = %s AND predictable ORDER BY label", (rule,))]
    src = "" if rule == "loose" else "AND source = 'maintainer'"
    truth = defaultdict(set)
    for n, l in conn.execute(f"SELECT issue_number, label FROM label_truth WHERE true {src}"):
        if l in predictable:
            truth[n].add(l)
    maintainers = {r[0] for r in conn.execute("SELECT login FROM maintainers")}

    end = snapshot - timedelta(days=TRUTH_DAYS)
    by_time = sorted((n for n in issues if truth.get(n) and issues[n]["created_at"] < end),
                     key=lambda n: issues[n]["created_at"])
    test = [n for n in by_time if issues[n]["created_at"] >= ROLLING_START]
    warm = [n for n in by_time if issues[n]["created_at"] < ROLLING_START]
    if sample:
        rng = random.Random(seed)
        test = sorted(rng.sample(test, min(sample, len(test))), key=lambda n: issues[n]["created_at"])
    return Data(conn, rule, snapshot, issues, events, truth, predictable, maintainers, test, warm)


# --------------------------------------------------------------------------
# Label predictors
# --------------------------------------------------------------------------

class LabelPredictor(Protocol):
    name: str
    threshold: float | None

    def scores(self, data: Data, number: int) -> dict[str, float]: ...


class TemplateOnly:
    """The issue template's auto-label (applied by GitHub at creation, actor =
    reporter). Known within seconds of creation."""
    name, threshold, scored = "template-only", None, False

    def scores(self, data: Data, number: int) -> dict[str, float]:
        issue = data.issues[number]
        labs = {canonical(e["label"]) for e in data.events[number]
                if is_auto_label(e, issue, data.maintainers)}
        return {l: 1.0 for l in labs if l in data.predictable}


class Majority:
    """Always predicts the most frequent truth label among issues whose truth
    was final (created + 7 d) before this issue was created."""
    name, threshold, scored = "majority-class", None, False

    def __init__(self):
        self._order: list[tuple[datetime, int]] | None = None

    def scores(self, data: Data, number: int) -> dict[str, float]:
        if self._order is None:
            self._order = sorted((i["created_at"] + timedelta(days=TRUTH_DAYS), n)
                                 for n, i in data.issues.items() if data.truth.get(n))
        as_of = data.issues[number]["created_at"]
        c = Counter(l for t, n in self._order if t < as_of for l in data.truth[n])
        return {c.most_common(1)[0][0]: 1.0} if c else {}


class KNN:
    """Similarity-weighted vote of the TRIAGE labels that the top-k neighbours
    carried at the query's creation time (from retrieve.search). Neighbours
    with no TRIAGE label yet do not vote. Predict labels with score >= threshold."""

    scored = True

    def __init__(self, mode: str = "hybrid", k: int = 10):
        self.mode, self.k, self.threshold = mode, k, None
        self.name = f"kNN-{mode} (k={k})"

    def scores(self, data: Data, number: int) -> dict[str, float]:
        num, den = defaultdict(float), 0.0
        for c in data.neighbours(number, self.mode, self.k):
            labs = c.triage_labels & set(data.predictable)
            if not labs:
                continue
            w = max(c.vector_sim or 0.0, 0.0)
            den += w
            for l in labs:
                num[l] += w
        return {l: v / den for l, v in num.items()} if den else {}


# --------------------------------------------------------------------------
# Metrics
# --------------------------------------------------------------------------

def label_metrics(pred: dict[int, set[str]], truth: dict[int, set[str]], labels: list[str]) -> dict:
    per = {}
    tp_all = fp_all = fn_all = 0
    for l in labels:
        tp = sum(1 for n in pred if l in pred[n] and l in truth[n])
        fp = sum(1 for n in pred if l in pred[n] and l not in truth[n])
        fn = sum(1 for n in pred if l not in pred[n] and l in truth[n])
        p = tp / (tp + fp) if tp + fp else 0.0
        r = tp / (tp + fn) if tp + fn else 0.0
        f = 2 * p * r / (p + r) if p + r else 0.0
        per[l] = dict(support=tp + fn, predicted=tp + fp, tp=tp, fp=fp, fn=fn,
                      precision=round(p, 4), recall=round(r, 4), f1=round(f, 4))
        tp_all, fp_all, fn_all = tp_all + tp, fp_all + fp, fn_all + fn
    mp = tp_all / (tp_all + fp_all) if tp_all + fp_all else 0.0
    mr = tp_all / (tp_all + fn_all) if tp_all + fn_all else 0.0
    return dict(
        n_issues=len(pred),
        n_with_prediction=sum(1 for n in pred if pred[n]),
        macro=dict(precision=round(sum(v["precision"] for v in per.values()) / len(per), 4),
                   recall=round(sum(v["recall"] for v in per.values()) / len(per), 4),
                   f1=round(sum(v["f1"] for v in per.values()) / len(per), 4)),
        micro=dict(precision=round(mp, 4), recall=round(mr, 4),
                   f1=round(2 * mp * mr / (mp + mr), 4) if mp + mr else 0.0),
        per_label=per)


def _at(scores: dict[int, dict[str, float]], numbers: list[int], thr: float | None) -> dict[int, set[str]]:
    return {n: {l for l, v in scores[n].items() if thr is None or v >= thr} for n in numbers}


def rolling_thresholds(data: Data, scores: dict[int, dict[str, float]]) -> dict[int, float]:
    """Threshold per calendar year Y, tuned (macro F1) on issues whose truth was
    final before Jan 1 of Y. Ties go to the lower threshold."""
    pool = data.warm + data.test
    out = {}
    for y in sorted({data.created(n).year for n in data.test}):
        start = datetime(y, 1, 1, tzinfo=timezone.utc)
        known = [n for n in pool if n in scores and data.created(n) + timedelta(days=TRUTH_DAYS) < start]
        if not known:
            out[y] = THRESHOLDS[0]
            continue
        f1 = {thr: label_metrics(_at(scores, known, thr), data.truth, data.predictable)["macro"]["f1"]
              for thr in THRESHOLDS}
        out[y] = max(f1.items(), key=lambda kv: (kv[1], -kv[0]))[0]
    return out


def threshold_curve(data: Data, scores: dict[int, dict[str, float]], numbers: list[int]) -> dict:
    """Fixed-threshold P/R/F1 over `numbers` (for choosing thresholds later; not used for tuning)."""
    out = {}
    for thr in THRESHOLDS:
        m = label_metrics(_at(scores, numbers, thr), data.truth, data.predictable)
        out[thr] = dict(macro=m["macro"], micro=m["micro"], n_with_prediction=m["n_with_prediction"],
                        per_label={l: {k: v[k] for k in ("precision", "recall", "f1", "tp", "fp", "fn")}
                                   for l, v in m["per_label"].items()})
    return out


# `bug` vs `upstream bug` is often a judgment call made after investigation; the
# merged view scores both as one label ("bug") to show how much error is only that.
MERGE = {"upstream bug": "bug"}


def merged_data(data: Data) -> Data:
    truth = defaultdict(set, {n: {MERGE.get(l, l) for l in ls} for n, ls in data.truth.items()})
    return replace(data, truth=truth, predictable=[l for l in data.predictable if l not in MERGE])


def merged_scores(scores: dict[int, dict[str, float]]) -> dict[int, dict[str, float]]:
    out = {}
    for n, sc in scores.items():
        d: dict[str, float] = {}
        for l, v in sc.items():
            m = MERGE.get(l, l)
            d[m] = max(d.get(m, 0.0), v)
        out[n] = d
    return out


def evaluate_scores(data: Data, scores: dict[int, dict[str, float]], scored: bool, merged: bool = True) -> dict:
    """Rolling-origin metrics for one predictor's scores (dict issue -> label -> score).
    With merged=True also adds entry["merged"]: the same evaluation with `upstream bug`
    folded into `bug` (truth and predictions; thresholds re-tuned on the merged view)."""
    entry: dict = {}
    if scored:
        thr_by_year = rolling_thresholds(data, scores)
        pred = {n: {l for l, v in scores[n].items() if v >= thr_by_year[data.created(n).year]}
                for n in data.test if n in scores}
        entry["threshold_by_year"] = thr_by_year
        entry["threshold_curve"] = threshold_curve(data, scores, [n for n in data.test if n in scores])
    else:
        pred = _at(scores, [n for n in data.test if n in scores], None)
    entry["slices"] = {name: label_metrics({n: pred[n] for n in nums if n in pred}, data.truth, data.predictable)
                       for name, nums in data.slices().items()}
    if merged:
        entry["merged"] = evaluate_scores(merged_data(data), merged_scores(scores), scored, merged=False)
    return entry


def predictor_scores(p: LabelPredictor, data: Data) -> dict[int, dict[str, float]]:
    nums = (data.warm + data.test) if getattr(p, "scored", False) else data.test
    return {n: p.scores(data, n) for n in nums}


def run_labels(data: Data, predictors: list[LabelPredictor]) -> dict:
    return {p.name: evaluate_scores(data, predictor_scores(p, data), getattr(p, "scored", False))
            for p in predictors}


# --------------------------------------------------------------------------
# Duplicates
# --------------------------------------------------------------------------

DUP_MODES = ("vector", "keyword", "hybrid", "error")
KS = (1, 5, 10, 20)


def duplicate_pairs(conn: psycopg.Connection) -> list[dict]:
    rows = conn.execute("""
        SELECT d.issue_number, d.duplicate_of, a.created_at, b.created_at,
               bool_or(d.source <> 'label') AS strong
        FROM duplicate_links d JOIN issues a ON a.number = d.issue_number
        JOIN issues b ON b.number = d.duplicate_of
        WHERE d.duplicate_of IS NOT NULL GROUP BY 1, 2, 3, 4 ORDER BY 1, 2""").fetchall()
    return [dict(duplicate=a, original=b, dup_created=ca, orig_created=cb, strong=s,
                 testable=cb < ca) for a, b, ca, cb, s in rows]


def run_duplicates(conn: psycopg.Connection, pool: int = 100) -> dict:
    pairs = duplicate_pairs(conn)
    testable = [p for p in pairs if p["testable"]]
    for p in testable:
        p["ranks"] = {}
        for mode in DUP_MODES:
            res = search(conn, p["duplicate"], k=pool, mode=mode, pool=pool, as_of=p["dup_created"])
            nums = [c.number for c in res]
            p["ranks"][mode] = nums.index(p["original"]) + 1 if p["original"] in nums else None

    def summarize(sub: list[dict]) -> dict:
        out = {}
        for mode in DUP_MODES:
            ranks = [p["ranks"][mode] for p in sub]
            out[mode] = dict(n=len(sub), **{f"recall@{k}": round(sum(1 for r in ranks if r and r <= k) / len(sub), 4)
                                            for k in KS},
                             **{f"hits@{k}": sum(1 for r in ranks if r and r <= k) for k in KS},
                             mrr=round(sum(1 / r for r in ranks if r) / len(sub), 4))
        return out

    return dict(n_pairs=len(pairs), n_testable=len(testable),
                n_strong=sum(1 for p in testable if p["strong"]),
                all=summarize(testable) if testable else {},
                strong_only=summarize([p for p in testable if p["strong"]]) if testable else {},
                pairs=[dict(duplicate=p["duplicate"], original=p["original"], strong=p["strong"],
                            ranks=p["ranks"]) for p in testable])


# --------------------------------------------------------------------------
# Duplicate rerank (LLM) evaluation
# --------------------------------------------------------------------------

def duplicate_negatives(conn: psycopg.Connection, n: int, start: datetime, end: datetime,
                        seed: int = SEED) -> list[int]:
    """Random issues with no duplicate signal of any kind (not a duplicate, not an
    original, never labelled duplicate, not closed as duplicate), created in [start, end)."""
    rows = [r[0] for r in conn.execute("""
        SELECT i.number FROM issues i
        WHERE i.created_at >= %s AND i.created_at < %s
          AND coalesce(i.state_reason, '') <> 'duplicate'
          AND NOT EXISTS (SELECT 1 FROM duplicate_links d WHERE d.issue_number = i.number OR d.duplicate_of = i.number)
          AND NOT EXISTS (SELECT 1 FROM label_events e WHERE e.issue_number = i.number AND lower(e.label) = 'duplicate')
          AND EXISTS (SELECT 1 FROM issues o WHERE o.created_at < i.created_at)
        ORDER BY i.number""", (start, end))]
    return sorted(random.Random(seed).sample(rows, min(n, len(rows))))


def duplicate_base_rate(conn: psycopg.Connection) -> float:
    """Share of all issues that carry any duplicate signal (for base-rate-adjusted precision)."""
    d, n = conn.execute("""SELECT (SELECT count(DISTINCT issue_number) FROM duplicate_links),
                                  (SELECT count(*) FROM issues)""").fetchone()
    return d / n


DUP_THRESHOLDS = [round(0.05 * i, 2) for i in range(1, 20)]          # 0.05 .. 0.95
SIM_THRESHOLDS = [round(0.70 + 0.025 * i, 3) for i in range(0, 11)]  # 0.70 .. 0.95
BLEND_WEIGHTS = [0.25, 0.5, 0.75]                                    # weight of the LLM probability
POLICY_MIN_PRECISION = 0.5


def _dup_metrics(rows: list[dict], flags: list, base_rate: float, threshold=None) -> dict:
    """flags[i] = flagged candidate for rows[i] or None. precision = correct / flagged (on the
    eval mix); recall = correct / positives; precision_at_base_rate re-weights to the real rate."""
    pos = [i for i, r in enumerate(rows) if r["positive"]]
    neg = [i for i, r in enumerate(rows) if not r["positive"]]
    correct = sum(1 for i in pos if flags[i] is not None and flags[i] == rows[i]["original"])
    flagged_pos = sum(1 for i in pos if flags[i] is not None)
    flagged_neg = sum(1 for i in neg if flags[i] is not None)
    flagged = flagged_pos + flagged_neg
    prec = correct / flagged if flagged else 0.0
    rec = correct / len(pos) if pos else 0.0
    tpr, fpr = rec, (flagged_neg / len(neg) if neg else 0.0)
    wrong_pos = (flagged_pos - correct) / len(pos) if pos else 0.0
    den = base_rate * (tpr + wrong_pos) + (1 - base_rate) * fpr
    reachable = sum(1 for i in pos if rows[i]["original"] in rows[i]["cands"])
    return dict(threshold=threshold, flagged=flagged, correct=correct, wrong_candidate=flagged_pos - correct,
                false_alarms=flagged_neg, n_pos=len(pos), n_neg=len(neg), n_reachable=reachable,
                precision=round(prec, 4), recall=round(rec, 4),
                recall_reachable=round(correct / reachable, 4) if reachable else 0.0,
                f1=round(2 * prec * rec / (prec + rec), 4) if prec + rec else 0.0,
                false_alarm_rate=round(fpr, 4),
                precision_at_base_rate=round(base_rate * tpr / den, 4) if den else 0.0)


def dup_flag_metrics(rows: list[dict], flag, thresholds, base_rate: float) -> list[dict]:
    """flag(row, t) -> flagged candidate number or None; one metrics row per threshold."""
    return [_dup_metrics(rows, [flag(r, t) for r in rows], base_rate, t) for t in thresholds]


# Scorers: (row, param) -> (best candidate, score). A query is flagged when score >= threshold.

def llm_best(r: dict, _=None):
    return max(r["probs"].items(), key=lambda kv: (kv[1], -r["cands"].index(kv[0])), default=(None, 0.0))


def blend_best(r: dict, w: float):
    """w * LLM probability + (1 - w) * rank score of the hybrid search ((6 - rank) / 5: 1.0 .. 0.2)."""
    k = 5
    sc = {c: w * r["probs"].get(c, 0.0) + (1 - w) * (k + 1 - (i + 1)) / k for i, c in enumerate(r["cands"][:k])}
    return max(sc.items(), key=lambda kv: kv[1], default=(None, 0.0))


def cosine_best(r: dict, _=None):
    return (r["cands"][0], r["top1_sim"] or 0.0) if r["cands"] else (None, 0.0)


DUP_SCORERS = {
    "llm": dict(fn=llm_best, params=[None], thresholds=DUP_THRESHOLDS),
    "blend": dict(fn=blend_best, params=BLEND_WEIGHTS, thresholds=DUP_THRESHOLDS),
    "cosine": dict(fn=cosine_best, params=[None], thresholds=SIM_THRESHOLDS),
}


def _fit(rows, best, idx, params, thresholds, base_rate):
    """(param, threshold) maximising F1 on rows[idx]; ties -> higher precision, then higher threshold."""
    sub = [rows[i] for i in idx]
    top = None
    for p in params:
        for t in thresholds:
            m = _dup_metrics(sub, [best[p][i][0] if best[p][i][1] >= t else None for i in idx], base_rate, t)
            key = (m["f1"], m["precision"], t)
            if top is None or key > top[0]:
                top = (key, p, t, m)
    return top[1], top[2], top[3]


def dup_folds(rows: list[dict], kind: str, seed: int = SEED) -> list[list[int]]:
    """LOO, or k-fold stratified by positive/negative."""
    if kind == "loo":
        return [[i] for i in range(len(rows))]
    k = int(kind.removesuffix("fold"))
    rng = random.Random(seed)
    folds: list[list[int]] = [[] for _ in range(k)]
    for want in (True, False):
        idx = [i for i, r in enumerate(rows) if r["positive"] == want]
        rng.shuffle(idx)
        for j, i in enumerate(idx):
            folds[j % k].append(i)
    return folds


def cv_dup(rows: list[dict], scorer: str, base_rate: float, kind: str = "loo", seed: int = SEED) -> dict:
    """Cross-validated flagging: the threshold (and blend weight) is chosen on the other folds and
    applied to the held-out fold; metrics are over the pooled held-out flags."""
    spec = DUP_SCORERS[scorer]
    best = {p: [spec["fn"](r, p) for r in rows] for p in spec["params"]}
    flags: list = [None] * len(rows)
    chosen = []
    for fold in dup_folds(rows, kind, seed):
        held = set(fold)
        train = [i for i in range(len(rows)) if i not in held]
        p, t, _ = _fit(rows, best, train, spec["params"], spec["thresholds"], base_rate)
        chosen.append((p, t))
        for i in fold:
            c, sc = best[p][i]
            flags[i] = c if sc >= t else None
    ts = sorted(t for _, t in chosen)
    p_all, t_all, m_all = _fit(rows, best, list(range(len(rows))), spec["params"], spec["thresholds"], base_rate)
    return dict(kind=kind, cv=_dup_metrics(rows, flags, base_rate),
                chosen_threshold_median=ts[len(ts) // 2], chosen_threshold_range=[ts[0], ts[-1]],
                chosen_params=dict(Counter(str(p) for p, _ in chosen)),
                full_fit=dict(param=p_all, threshold=t_all, in_sample=m_all),
                curve=[_dup_metrics(rows, [best[p_all][i][0] if best[p_all][i][1] >= t else None
                                           for i in range(len(rows))], base_rate, t) for t in spec["thresholds"]])


def issues_per_month(conn: psycopg.Connection, snapshot: datetime) -> float:
    n = conn.execute("SELECT count(*) FROM issues WHERE created_at >= %s AND created_at < %s",
                     (snapshot - timedelta(days=365), snapshot)).fetchone()[0]
    return n / 12


def _wilson_upper(k: int, n: int, z: float = 1.96) -> float:
    if n == 0:
        return 1.0
    p = k / n
    return min(1.0, (p + z * z / (2 * n) + z * ((p * (1 - p) + z * z / (4 * n)) / n) ** 0.5) / (1 + z * z / n))


def duplicate_policy(m: dict, base_rate: float, per_month: float, min_precision: float = POLICY_MIN_PRECISION) -> dict:
    """Silent-by-default check: expected duplicate suggestions per month and the share that are right,
    at the real duplicate rate. Point estimate plus a conservative one (95% Wilson upper bound on the
    false-alarm rate, which is measured on only n_neg issues)."""
    tpr = m["correct"] / m["n_pos"]
    wrong = m["wrong_candidate"] / m["n_pos"]

    def at(fpr):
        sugg = per_month * (base_rate * (tpr + wrong) + (1 - base_rate) * fpr)
        right = per_month * base_rate * tpr
        return dict(suggestions_per_month=round(sugg, 2), right_per_month=round(right, 2),
                    precision=round(right / sugg, 4) if sugg else 0.0, false_alarm_rate=round(fpr, 4))
    point = at(m["false_alarms"] / m["n_neg"])
    cons = at(_wilson_upper(m["false_alarms"], m["n_neg"]))
    return dict(issues_per_month=round(per_month, 1), base_rate=round(base_rate, 4), min_precision=min_precision,
                point=point, conservative=cons, speak=point["precision"] >= min_precision and point["right_per_month"] > 0)




# --------------------------------------------------------------------------
# Run
# --------------------------------------------------------------------------

def git_commit() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
    except Exception:
        return None


def label_config(data: Data) -> dict:
    sl = data.slices()
    return dict(predictable=data.predictable, n_warm=len(data.warm),
                slices={k: dict(n=len(v), first=data.created(v[0]).date().isoformat() if v else None,
                                last=data.created(v[-1]).date().isoformat() if v else None,
                                truth_support={l: sum(1 for n in v if l in data.truth[n]) for l in data.predictable})
                        for k, v in sl.items()})


def base_config(data: Data, **extra) -> dict:
    return dict(rule=data.rule, truth_days=TRUTH_DAYS, embedding_model=MODEL_NAME,
                parse_version=PARSE_VERSION, git_commit=git_commit(), snapshot=data.snapshot.isoformat(),
                rolling_start=ROLLING_START.date().isoformat(), model_cutoff=MODEL_CUTOFF.date().isoformat(),
                generated=datetime.now(timezone.utc).isoformat(timespec="seconds"), **extra)


def run(conn: psycopg.Connection, rule: str = "loose", sample: int | None = None, seed: int = SEED,
        with_duplicates: bool = True) -> dict:
    data = load_data(conn, rule, sample, seed)
    predictors: list[LabelPredictor] = [TemplateOnly(), Majority(), KNN("hybrid"), KNN("vector"), KNN("keyword")]
    return dict(config=base_config(data, sample=sample, seed=seed),
                labels=dict(**label_config(data), predictors=run_labels(data, predictors)),
                duplicates=run_duplicates(conn) if with_duplicates else None)
