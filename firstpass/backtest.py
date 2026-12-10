"""Leak-free backtest harness.

Issues are replayed in creation order. A predictor sees an issue the way a bot
would at creation time: its own title/body, and everything else through
retrieve.search(as_of=created_at), which enforces the leakage rule. Truth for
an issue is its label_truth (fixed at created_at + 7 days), never shown to
predictors for that issue.

Windows (relative to the data snapshot S):
  test        created in [S - 365 d, S - 7 d)   (last 12 months with final truth)
  validation  the 365 days before the test window (threshold tuning only)
"""

from __future__ import annotations

import random
import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass, field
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
    test: list[int] = field(default_factory=list)
    val: list[int] = field(default_factory=list)
    window_n: int = 0                           # test-window issues incl. those without truth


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

    test_end = snapshot - timedelta(days=TRUTH_DAYS)
    test_start = snapshot - timedelta(days=365)
    val_start = test_start - timedelta(days=365)
    in_test = sorted(n for n, i in issues.items() if test_start <= i["created_at"] < test_end)
    test = [n for n in in_test if truth.get(n)]
    val = sorted(n for n, i in issues.items() if val_start <= i["created_at"] < test_start and truth.get(n))
    if sample:
        rng = random.Random(seed)
        test = sorted(rng.sample(test, min(sample, len(test))))
        val = sorted(rng.sample(val, min(sample, len(val))))
    test.sort(key=lambda n: issues[n]["created_at"])
    val.sort(key=lambda n: issues[n]["created_at"])
    return Data(conn, rule, snapshot, issues, events, truth, predictable, maintainers, test, val,
                window_n=len(in_test))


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
    name, threshold = "template-only", None

    def scores(self, data: Data, number: int) -> dict[str, float]:
        issue = data.issues[number]
        labs = {canonical(e["label"]) for e in data.events[number]
                if is_auto_label(e, issue, data.maintainers)}
        return {l: 1.0 for l in labs if l in data.predictable}


class Majority:
    """Always predicts the most frequent truth label among issues whose truth
    was final (created + 7 d) before this issue was created."""
    name, threshold = "majority-class", None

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

    def __init__(self, mode: str = "hybrid", k: int = 10):
        self.mode, self.k, self.threshold = mode, k, None
        self.name = f"kNN-{mode} (k={k})"
        self._cache: dict[int, list] = {}

    def neighbours(self, data: Data, number: int):
        if number not in self._cache:
            self._cache[number] = search(data.conn, number, k=self.k, mode=self.mode,
                                         as_of=data.issues[number]["created_at"])
        return self._cache[number]

    def scores(self, data: Data, number: int) -> dict[str, float]:
        num, den = defaultdict(float), 0.0
        for c in self.neighbours(data, number):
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


def _predict(pred: LabelPredictor, data: Data, numbers: list[int], thr: float | None) -> dict[int, set[str]]:
    out = {}
    for n in numbers:
        s = pred.scores(data, n)
        out[n] = {l for l, v in s.items() if thr is None or v >= thr}
    return out


def run_labels(data: Data, predictors: list[LabelPredictor]) -> dict:
    res = {}
    for p in predictors:
        entry: dict = {}
        if isinstance(p, KNN):
            sweep = {}
            for thr in THRESHOLDS:
                m = label_metrics(_predict(p, data, data.val, thr), data.truth, data.predictable)
                sweep[thr] = m["macro"]["f1"]
            best = max(sweep.items(), key=lambda kv: (kv[1], -kv[0]))[0]
            p.threshold = best
            entry["threshold"] = best
            entry["validation_macro_f1"] = sweep[best]
            entry["threshold_sweep"] = sweep
        entry.update(label_metrics(_predict(p, data, data.test, p.threshold), data.truth, data.predictable))
        res[p.name] = entry
    return res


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
# Run
# --------------------------------------------------------------------------

def git_commit() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
    except Exception:
        return None


def run(conn: psycopg.Connection, rule: str = "loose", sample: int | None = None, seed: int = SEED,
        with_duplicates: bool = True) -> dict:
    data = load_data(conn, rule, sample, seed)
    t = data.issues
    predictors: list[LabelPredictor] = [TemplateOnly(), Majority(), KNN("hybrid"), KNN("vector"), KNN("keyword")]
    return dict(
        config=dict(rule=rule, sample=sample, seed=seed, truth_days=TRUTH_DAYS, model=MODEL_NAME,
                    parse_version=PARSE_VERSION, git_commit=git_commit(),
                    snapshot=data.snapshot.isoformat(),
                    test_window=[min(t[n]["created_at"] for n in data.test).date().isoformat(),
                                 max(t[n]["created_at"] for n in data.test).date().isoformat()],
                    val_window=[min(t[n]["created_at"] for n in data.val).date().isoformat(),
                                max(t[n]["created_at"] for n in data.val).date().isoformat()],
                    generated=datetime.now(timezone.utc).isoformat(timespec="seconds")),
        labels=dict(predictable=data.predictable, n_test=len(data.test), n_val=len(data.val),
                    n_test_window_all=data.window_n,
                    truth_support_test={l: sum(1 for n in data.test if l in data.truth[n])
                                        for l in data.predictable},
                    predictors=run_labels(data, predictors)),
        duplicates=run_duplicates(conn) if with_duplicates else None,
    )
