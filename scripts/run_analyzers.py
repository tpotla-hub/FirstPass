"""Backtest the rule-based analyzers (no LLM, $0): missing information and fixed-in-a-release.

  uv run python scripts/run_analyzers.py      # -> results/analyzers.json, docs/results.md

Population: issues created 2019-01-01 .. snapshot - 30 days that got at least one maintainer comment
within 30 days (otherwise there is no ground truth to compare with). Predictions use only data from
before each issue's creation (parser fields of the issue itself; neighbours and their fix releases
as of creation).
"""

from __future__ import annotations

import json
import sys
import time
from datetime import timedelta

from firstpass.analyzers import (FIELD_NAMES, MISSING_FIELDS, TRUTH_DAYS_COMMENTS, asked_fields, fixed_truth,
                                 lifecycle_asks, maintainer_comments, needs_file, parsed_rows, predict_missing,
                                 release_dates, suggest_fixed)
from firstpass.backtest import ROLLING_START, base_config, load_data
from firstpass.config import PROJECT_ROOT
from firstpass.db import connect
from firstpass.retrieve import search

RESULTS = PROJECT_ROOT / "results"


def prf(tp: int, fp: int, fn: int) -> dict:
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    return dict(tp=tp, fp=fp, fn=fn, flagged=tp + fp, support=tp + fn, precision=round(p, 4), recall=round(r, 4),
                f1=round(2 * p * r / (p + r), 4) if p + r else 0.0)


def main() -> int:
    t0 = time.time()
    with connect() as conn:
        data = load_data(conn, "loose")
        end = data.snapshot - timedelta(days=TRUTH_DAYS_COMMENTS)
        titles = dict(conn.execute("SELECT number, title FROM issues"))
        comments = maintainer_comments(conn)
        label_asks = lifecycle_asks(conn)
        parsed = parsed_rows(conn)
        rels = release_dates(conn)
        pop = sorted(n for n in data.issues
                     if ROLLING_START <= data.created(n) < end and n in comments and n in parsed)
        print(f"{len(pop)} issues 2019+ with a maintainer comment within {TRUTH_DAYS_COMMENTS} days", flush=True)

        # ---- missing info: bug reports only (feature-request template excluded)
        bugs = [n for n in pop if not (parsed[n]["template"] or "").startswith("feature_request")]
        counts = {f: [0, 0, 0] for f in MISSING_FIELDS}
        n_any_truth = 0
        for n in bugs:
            pred = predict_missing(parsed[n], titles[n])
            truth = asked_fields(comments[n][0]["body"]) | label_asks.get(n, set())
            n_any_truth += bool(truth)
            for f in MISSING_FIELDS:
                counts[f][0] += f in pred and f in truth
                counts[f][1] += f in pred and f not in truth
                counts[f][2] += f not in pred and f in truth
        # alternative rules for the reproduction field (why needs_file was chosen)
        has_repro_ask = {n: "reproduction" in (asked_fields(comments[n][0]["body"]) | label_asks.get(n, set()))
                         for n in bugs}
        variants = {
            "no attachment and no code block": lambda p: not p["has_attachment"] and not p["code_block_count"],
            "no attachment": lambda p: not p["has_attachment"],
            "no code block": lambda p: not p["code_block_count"],
            "no PDF attached": lambda p: not p["has_pdf"],
            "no PDF attached, text refers to a specific file (used)": needs_file,
        }
        repro_variants = {}
        for name, fn in variants.items():
            fl = [n for n in bugs if fn(parsed[n])]
            tp = sum(has_repro_ask[n] for n in fl)
            sup = sum(has_repro_ask.values())
            repro_variants[name] = dict(flagged=len(fl), tp=tp, precision=round(tp / len(fl), 4) if fl else 0.0,
                                        recall=round(tp / sup, 4) if sup else 0.0)
        missing = dict(n=len(bugs), n_with_any_ask=n_any_truth, reproduction_variants=repro_variants,
                       fields={f: dict(name=FIELD_NAMES[f], **prf(*counts[f]),
                                       ask_rate=round((counts[f][0] + counts[f][2]) / len(bugs), 4))
                               for f in MISSING_FIELDS})
        for f, v in missing["fields"].items():
            print(f"  missing {f:16s} flagged {v['flagged']:4d} asked {v['support']:3d}  P {v['precision']:.2f} "
                  f"R {v['recall']:.2f}", flush=True)

        # ---- fixed in a release
        truth_fix = {}
        for n in pop:
            kinds = {fixed_truth(c["body"], data.created(n), rels) for c in comments[n]}
            truth_fix[n] = "specific" if "specific" in kinds else ("generic" if "generic" in kinds else None)
        fired = {True: {}, False: {}}
        for i, n in enumerate(pop, 1):
            cands = search(conn, n, k=5, mode="hybrid", as_of=data.created(n))
            for req in (True, False):
                s = suggest_fixed(cands, parsed[n]["pymupdf_version"], require_version=req)
                if s:
                    fired[req][n] = s
            if i % 250 == 0:
                print(f"  fixed-in {i}/{len(pop)} ({time.time() - t0:.0f}s)", flush=True)
        n_truth_any = sum(1 for v in truth_fix.values() if v)
        n_truth_spec = sum(1 for v in truth_fix.values() if v == "specific")
        fixed = dict(n=len(pop), n_truth_any=n_truth_any, n_truth_specific=n_truth_spec,
                     n_with_version=sum(1 for n in pop if parsed[n]["pymupdf_version"]), variants={})
        for req, name in ((True, "reporter version known"), (False, "any (version optional)")):
            f_ = fired[req]
            right_any = sum(1 for n in f_ if truth_fix[n])
            right_spec = sum(1 for n in f_ if truth_fix[n] == "specific")
            fixed["variants"][name] = dict(
                fired=len(f_), right_any=right_any, right_specific=right_spec,
                precision_any=round(right_any / len(f_), 4) if f_ else 0.0,
                precision_specific=round(right_spec / len(f_), 4) if f_ else 0.0,
                recall_any=round(right_any / n_truth_any, 4) if n_truth_any else 0.0,
                recall_specific=round(right_spec / n_truth_spec, 4) if n_truth_spec else 0.0,
                by_rank={r: dict(fired=sum(1 for s in f_.values() if s.rank == r),
                                 right=sum(1 for n, s in f_.items() if s.rank == r and truth_fix[n]))
                         for r in range(1, 6)},
                fired_issues=sorted(f_))
            v = fixed["variants"][name]
            print(f"  fixed-in [{name}] fired {v['fired']}, right {v['right_any']} (P {v['precision_any']:.2f}); "
                  f"truth {n_truth_any}", flush=True)
        out = dict(config=base_config(data, comment_window_days=TRUTH_DAYS_COMMENTS,
                                      population="issues 2019+ with a maintainer comment within the window"),
                   missing_info=missing, fixed_in=fixed)
        RESULTS.mkdir(exist_ok=True)
        (RESULTS / "analyzers.json").write_text(json.dumps(out, indent=2, default=str) + "\n")
    sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
    import run_backtest
    run_backtest.write_doc()
    print(f"done in {time.time() - t0:.0f}s; wrote results/analyzers.json, docs/results.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
