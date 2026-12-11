"""Policy layer: decides what (if anything) goes into firstpass's single comment on a new issue.

Every component is enabled only if its backtest says it is right often enough:

- labels:        `upstream bug` is folded into `bug` (one "bug" suggestion; whether the cause is upstream in
                 MuPDF is decided after investigation and drifts over time); a label is suggested only above its
                 own threshold (and at most one issue type: bug / enhancement / question / not a bug / invalid), chosen on issues filed *before*
                 the evaluation window (lowest threshold with precision >= LABEL_MIN_PRECISION and at
                 least LABEL_MIN_TP correct suggestions); labels that never reach it are never suggested;
- missing info:  ask for a field only if the missing-info backtest precision for that field (how often
                 a maintainer asked for it when we flag it) is >= MISSING_MIN_PRECISION, and only on
                 reports that look like bug reports (top suggested label is not enhancement/question,
                 and not filed with the feature-request template);
- fixed in vX:   only if the fixed-in backtest precision is >= FIXED_MIN_PRECISION;
- duplicates:    never (results.md: precision at the real duplicate rate is far below 0.5).

If nothing passes, firstpass posts nothing.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import datetime

from firstpass.backtest import MERGE, merged_scores

LABEL_MIN_PRECISION = 0.6
LABEL_MIN_TP = 10
MISSING_MIN_PRECISION = 0.25
FIXED_MIN_PRECISION = 0.6
THRESHOLD_GRID = [round(0.05 * i, 2) for i in range(6, 19)]   # 0.30 .. 0.90
NOT_BUG_REPORTS = {"enhancement", "question"}
# What kind of issue it is: at most one of these is suggested (the highest-scoring one that passes).
EXCLUSIVE = {"bug", "enhancement", "question", "not a bug", "invalid"}


# --------------------------------------------------------------------------
# Config from backtest results
# --------------------------------------------------------------------------

def _prec(scores, truth, nums, label, t):
    tp = sum(1 for n in nums if scores[n].get(label, 0) >= t and label in truth[n])
    fp = sum(1 for n in nums if scores[n].get(label, 0) >= t and label not in truth[n])
    fn = sum(1 for n in nums if scores[n].get(label, 0) < t and label in truth[n])
    return tp, fp, fn


def label_thresholds(scores: dict[int, dict[str, float]], truth: dict[int, set[str]], labels: list[str],
                     tune: list[int], held_out: list[int]) -> dict[str, dict]:
    """Per-label threshold tuned on `tune` issues, then measured on `held_out` issues."""
    out = {}
    for l in labels:
        thr = None
        for t in THRESHOLD_GRID:
            tp, fp, _ = _prec(scores, truth, tune, l, t)
            if tp >= LABEL_MIN_TP and tp / (tp + fp) >= LABEL_MIN_PRECISION:
                thr = t
                break
        entry = dict(threshold=thr)
        if thr is not None:
            tp, fp, fn = _prec(scores, truth, tune, l, thr)
            entry["tune"] = dict(tp=tp, fp=fp, fn=fn, precision=round(tp / (tp + fp), 4),
                                 recall=round(tp / (tp + fn), 4) if tp + fn else 0.0)
            tp, fp, fn = _prec(scores, truth, held_out, l, thr)
            entry["held_out"] = dict(tp=tp, fp=fp, fn=fn, precision=round(tp / (tp + fp), 4) if tp + fp else None,
                                     recall=round(tp / (tp + fn), 4) if tp + fn else None)
        out[l] = entry
    return out


def build_config(*, scores, truth, labels, tune, held_out, cut: datetime, analyzers: dict, duplicates: dict) -> dict:
    """scores/truth/labels are the unmerged ones; labels are tuned and checked on the merged view."""
    m_scores = merged_scores(scores)
    m_truth = {n: {MERGE.get(l, l) for l in ls} for n, ls in truth.items()}
    m_labels = [l for l in labels if l not in MERGE]
    fields = analyzers["missing_info"]["fields"]
    fixed = analyzers["fixed_in"]["variants"]["reporter version known"]
    dup_policy = {k: m["policy"]["point"]["precision"] for k, m in duplicates.get("methods", {}).items()}
    return dict(
        rules=dict(label_min_precision=LABEL_MIN_PRECISION, label_min_tp=LABEL_MIN_TP,
                   missing_min_precision=MISSING_MIN_PRECISION, fixed_min_precision=FIXED_MIN_PRECISION),
        label_tuning=dict(tuned_on=f"{len(tune)} issues created before {cut.date()}",
                          held_out=f"{len(held_out)} issues created from {cut.date()}",
                          merged={k: v for k, v in MERGE.items()}),
        labels=label_thresholds(m_scores, m_truth, m_labels, tune, held_out),
        missing_fields={f: dict(enabled=v["precision"] >= MISSING_MIN_PRECISION, precision=v["precision"],
                                name=v["name"]) for f, v in fields.items()},
        fixed_in=dict(enabled=fixed["precision_any"] >= FIXED_MIN_PRECISION, precision=fixed["precision_any"],
                      fired=fixed["fired"], right=fixed["right_any"]),
        duplicates=dict(enabled=False, reason="precision at the real duplicate rate below 0.5",
                        precision_at_real_rate=dup_policy),
    )


# --------------------------------------------------------------------------
# Decision for one issue
# --------------------------------------------------------------------------

@dataclass
class Plan:
    number: int
    labels: list[dict] = field(default_factory=list)      # {label, confidence, similar: [issue numbers]}
    missing: list[dict] = field(default_factory=list)     # {field, name}
    fixed_in: dict | None = None                          # {release, source_issue, reporter_version}
    skipped: list[str] = field(default_factory=list)      # what was considered and left out, and why

    @property
    def post(self) -> bool:
        return bool(self.labels or self.missing or self.fixed_in)

    def as_dict(self) -> dict:
        return dict(asdict(self), post=self.post)


def decide(cfg: dict, number: int, *, label_scores: dict[str, float], label_evidence: dict[str, list[int]],
           missing_fields: set[str], template: str | None, fix=None, duplicate_candidates=None) -> Plan:
    plan = Plan(number)
    label_scores = merged_scores({0: label_scores})[0]
    ev: dict[str, list[int]] = {}
    for l, nums in label_evidence.items():
        tgt = ev.setdefault(MERGE.get(l, l), [])
        tgt += [x for x in nums if x not in tgt]
    label_evidence = ev
    for l, p in sorted(label_scores.items(), key=lambda kv: -kv[1]):
        thr = cfg["labels"].get(l, {}).get("threshold")
        if thr is not None and p >= thr and l in EXCLUSIVE and any(x["label"] in EXCLUSIVE for x in plan.labels):
            plan.skipped.append(f"label {l} ({p:.2f}): a higher-scoring issue type is already suggested")
        elif thr is not None and p >= thr:
            plan.labels.append(dict(label=l, confidence=round(p, 2), similar=label_evidence.get(l, [])[:3]))
        elif p >= 0.3:
            plan.skipped.append(f"label {l} ({p:.2f}): " + ("never suggested (backtest precision too low)"
                                                            if thr is None else f"below threshold {thr}"))
    top = max(label_scores.items(), key=lambda kv: kv[1])[0] if label_scores else None
    bug_like = top not in NOT_BUG_REPORTS and not (template or "").startswith("feature_request")
    for f in sorted(missing_fields):
        fc = cfg["missing_fields"].get(f, {})
        if not fc.get("enabled"):
            plan.skipped.append(f"missing {f}: not asked (backtest precision {fc.get('precision', 0):.2f})")
        elif not bug_like:
            plan.skipped.append(f"missing {f}: not asked (not a bug report: top label {top})")
        else:
            plan.missing.append(dict(field=f, name=fc["name"]))
    if fix is not None:
        if cfg["fixed_in"]["enabled"]:
            plan.fixed_in = dict(release=fix.release, source_issue=fix.source_issue,
                                 reporter_version=fix.reporter_version)
        else:
            plan.skipped.append(f"fixed in {fix.release} (via #{fix.source_issue}): not posted "
                                f"(backtest precision {cfg['fixed_in']['precision']:.2f})")
    if duplicate_candidates:
        plan.skipped.append("duplicates: never posted (policy)")
    return plan


_S = re.compile(r"\bS(\d+)\b")


def label_evidence(guesses, neighbours) -> dict[str, list[int]]:
    """Issue numbers backing each suggested label: neighbours the model cited (S#) that carried
    the label at the time, then other neighbours with that label, most similar first."""
    out = {}
    for g in guesses:
        cited = [int(x) for x in _S.findall(g.reason)]
        nums = [neighbours[i - 1].number for i in cited if 0 < i <= len(neighbours)
                and g.label in neighbours[i - 1].triage_labels]
        nums += [c.number for c in neighbours if g.label in c.triage_labels and c.number not in nums]
        out[g.label] = nums[:3]
    return out
