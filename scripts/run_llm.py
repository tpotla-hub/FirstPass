"""LLM predictors in the leak-free backtest (Claude Haiku via firstpass/llm.py).

  uv run python scripts/run_llm.py --dry-run            # build every prompt, project cost, call nothing
  uv run python scripts/run_llm.py --pilot 20           # 20 label issues + 6 duplicate queries, print outputs
  uv run python scripts/run_llm.py                      # full run -> results/llm_*.json, docs/results.md
  uv run python scripts/run_llm.py --sample 600         # stratified (by year) sample of the label test set

Every call goes through the cache, so re-running after a pilot or an
interruption only pays for what is missing. Spend is capped by LLM_BUDGET_USD.
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import re
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed

from firstpass.backtest import (DUP_SCORERS, SEED, TRUTH_DAYS, base_config, cv_dup, duplicate_base_rate,
                                duplicate_negatives, duplicate_pairs, duplicate_policy, evaluate_scores,
                                issues_per_month, label_config, llm_best, load_data)
from firstpass.config import PROJECT_ROOT, get_settings
from firstpass.db import connect
from firstpass.llm import LLM, BudgetExceeded, LLMError
from firstpass.llm_tasks import DupOutput, LabelOutput, dup_request, label_request
from firstpass.retrieve import search

RESULTS = PROJECT_ROOT / "results"
OUT_TOKENS = {"labels": 400, "dup_prob": 500}   # expected output tokens incl. thinking (dry-run estimate)
LABEL_NAME = "LLM labels (Haiku 5.5 + hybrid k=10)"


def stratified(nums: list[int], created, n: int, seed: int) -> list[int]:
    by_year = defaultdict(list)
    for x in nums:
        by_year[created(x).year].append(x)
    rng, out = random.Random(seed), []
    for y, xs in sorted(by_year.items()):
        k = max(1, round(n * len(xs) / len(nums)))
        out += rng.sample(xs, min(k, len(xs)))
    return sorted(out, key=created)


def run_calls(llm: LLM, jobs: list[tuple], workers: int) -> tuple[dict, list[str]]:
    """jobs: (key, Request, OutputModel). Returns {key: Result} and error messages.
    Stops submitting new work on BudgetExceeded."""
    results, errors, stop = {}, [], False
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {}
        for key, req, out in jobs:
            hit = llm.cached(req, out)
            if hit is not None:
                results[key] = hit
            else:
                futs[ex.submit(llm.call, req, out)] = key
        done = 0
        for f in as_completed(futs):
            key = futs[f]
            done += 1
            try:
                results[key] = f.result()
            except BudgetExceeded as e:
                if not stop:
                    errors.append(f"BUDGET: {e}")
                    stop = True
                    for g in futs:
                        g.cancel()
            except (LLMError, Exception) as e:          # keep going; report failures
                errors.append(f"{key}: {type(e).__name__}: {e}")
            if done % 100 == 0:
                print(f"  {done}/{len(futs)} API calls done, spent so far ${llm.spent():.4f}", flush=True)
    return results, errors


def call_stats(results: dict, purpose_keys: list) -> dict:
    rs = [results[k] for k in purpose_keys if k in results]
    lat = [r.latency_s for r in rs if r.latency_s is not None]
    billed = sum(r.billed_usd for r in rs)
    u = defaultdict(int)
    for r in rs:
        for k, v in r.usage.items():
            u[k] += v
    return dict(n=len(rs), billed_usd=round(billed, 4),
                usd_per_issue=round(billed / len(rs), 6) if rs else None,
                latency_s_mean=round(statistics.mean(lat), 2) if lat else None,
                latency_s_p50=round(statistics.median(lat), 2) if lat else None,
                latency_s_p90=round(statistics.quantiles(lat, n=10)[8], 2) if len(lat) >= 10 else None,
                tokens=dict(u))


REVIEW = PROJECT_ROOT / "docs" / "possible_unlabeled_dups.md"
REVIEW_MIN_CONF = 0.8


def write_review(rows: list[dict], data, model: str) -> int:
    """Pairs the LLM gave duplicate probability >= REVIEW_MIN_CONF that the answer key
    does not count as duplicates: (a) on random non-duplicate issues, (b) on known
    duplicates, a candidate other than the known original. Numbers, dates and the
    model's one-line reason only (no issue text)."""
    url = f"https://github.com/{get_settings().target_repo}/issues/"
    sec = {True: [], False: []}
    for r in rows:
        for c, conf in sorted(r["probs"].items(), key=lambda kv: -kv[1]):
            if conf >= REVIEW_MIN_CONF and c not in r["originals"]:
                sec[r["positive"]].append((r, c, conf))
    # keep earlier rows (e.g. from an older prompt) and any verdict filled in by hand
    old: dict[tuple, tuple[str, str]] = {}   # (issue, candidate) -> (section, line)
    if REVIEW.exists():
        section = None
        for ln in REVIEW.read_text().splitlines():
            if ln.startswith("## "):
                section = ln[3]
            m = re.match(r"\| \[#(\d+)\].*?\| \[#(\d+)\]", ln)
            if m and section:
                old[(int(m.group(1)), int(m.group(2)))] = (section, ln)

    def line(r, c, conf, with_orig):
        q = r["query"]
        cols = [f"[#{q}]({url}{q})", str(data.created(q).date()), f"[#{c}]({url}{c})", str(data.created(c).date()),
                f"{conf:.2f}"]
        if with_orig:
            cols.append(", ".join(f"#{o}" for o in r["originals"]))
        prev = old.pop((q, c), (None, ""))[1]
        verdict = prev.rstrip(" |").rsplit("|", 1)[-1].strip() if prev else ""
        cols += [r["reasons"][c].replace("|", "/"), verdict]
        return "| " + " | ".join(cols) + " |"
    L = ["# Possible unlabeled duplicates (for manual review)\n",
         "Generated by `scripts/run_llm.py` from the duplicate-rerank eval. Each row is a pair the LLM "
         f"(`{model}`) gave a **duplicate probability ≥ {REVIEW_MIN_CONF}**, but which "
         "the answer key does not count as a duplicate. Candidates were filed before the query issue "
         "(hybrid top 5 at the query's creation time). Fill in the Verdict column (yes / no / related) after "
         "checking both issues on GitHub. Confirmed pairs can be added to the answer key; then the false-alarm "
         "count in `docs/results.md` drops accordingly.\n",
         f"## A. Random \"non-duplicate\" issues the LLM flagged ({len(sec[False])})\n",
         "These count as false alarms in the eval.\n",
         "| Issue | Filed | Candidate | Filed | Probability | Model's reason | Verdict |",
         "|---|---|---|---|---|---|---|",
         *(a_lines := [line(r, c, conf, False) for r, c, conf in sec[False]]),
         *[ln for (sct, ln) in old.values() if sct == "A"], "",
         f"## B. Known duplicates where the LLM picked a different earlier issue ({len(sec[True])})\n",
         "The query is a known duplicate of the listed original, but the LLM matched another candidate. "
         "It may be a second duplicate in the same cluster.\n",
         "| Issue | Filed | Candidate | Filed | Probability | Known original | Model's reason | Verdict |",
         "|---|---|---|---|---|---|---|---|",
         *(b_lines := [line(r, c, conf, True) for r, c, conf in sec[True]]),
         *[ln for (sct, ln) in old.values() if sct == "B"], ""]
    n_old = len(old)
    L[L.index(next(x for x in L if x.startswith("## A.")))] = f"## A. Random \"non-duplicate\" issues the LLM flagged ({len(a_lines) + sum(1 for v in old.values() if v[0] == 'A')})\n"
    L[L.index(next(x for x in L if x.startswith("## B.")))] = f"## B. Known duplicates where the LLM picked a different earlier issue ({len(b_lines) + sum(1 for v in old.values() if v[0] == 'B')})\n"
    if n_old:
        L.insert(2, f"Rows below the current run's rows ({n_old}) were flagged by an earlier version of the prompt "
                    "(categorical verdict: same_root_cause ≥ 0.8) and are kept until reviewed.\n")
    REVIEW.write_text("\n".join(L) + "\n")
    return len(sec[False]) + len(sec[True]) + n_old


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--pilot", type=int, help="run N label issues + 6 duplicate queries and print outputs")
    ap.add_argument("--sample", type=int, help="stratified sample of the label test set (warm-up kept)")
    ap.add_argument("--tasks", default="labels,dups")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--seed", type=int, default=SEED)
    args = ap.parse_args()
    tasks = set(args.tasks.split(","))
    t0 = time.time()

    with connect() as conn:
        data = load_data(conn, "loose")
        llm = LLM(dry_run=args.dry_run)
        jobs, meta = [], {}

        # ---- label requests
        if "labels" in tasks:
            if args.pilot:
                nums = sorted(random.Random(args.seed).sample(data.test, args.pilot), key=data.created)
            elif args.sample:
                nums = data.warm + stratified(data.test, data.created, args.sample, args.seed)
            else:
                nums = data.warm + data.test
            print(f"building {len(nums)} label prompts ...", flush=True)
            for i, n in enumerate(nums, 1):
                req = label_request(conn, n, data.neighbours(n, "hybrid", 10), data.predictable)
                jobs.append((("labels", n), req, LabelOutput))
                if i % 200 == 0:
                    print(f"  {i}/{len(nums)} ({time.time() - t0:.0f}s)", flush=True)

        # ---- duplicate rerank requests
        dup_rows = []
        if "dups" in tasks:
            pairs = [p for p in duplicate_pairs(conn) if p["testable"]]
            # one query per duplicate issue (a duplicate may name >1 original: any counts)
            pos = {}
            for p in pairs:
                pos.setdefault(p["duplicate"], dict(created=p["dup_created"], originals=set(), strong=False))
                pos[p["duplicate"]]["originals"].add(p["original"])
                pos[p["duplicate"]]["strong"] |= p["strong"]
            start = min(v["created"] for v in pos.values())
            end = data.snapshot - __import__("datetime").timedelta(days=TRUTH_DAYS)
            negs = duplicate_negatives(conn, len(pairs), start, end, args.seed)
            queries = [(n, True, v) for n, v in sorted(pos.items())] + [(n, False, None) for n in negs]
            if args.pilot:
                rng = random.Random(args.seed)
                queries = rng.sample([q for q in queries if q[1]], 3) + rng.sample([q for q in queries if not q[1]], 3)
            print(f"building {len(queries)} duplicate prompts ({sum(q[1] for q in queries)} duplicates, "
                  f"{sum(not q[1] for q in queries)} random non-duplicates) ...", flush=True)
            for n, positive, v in queries:
                as_of = data.created(n)
                cands = search(conn, n, k=5, mode="hybrid", as_of=as_of)
                req = dup_request(conn, n, cands)
                jobs.append((("dup", n), req, DupOutput))
                dup_rows.append(dict(query=n, positive=positive, originals=sorted(v["originals"]) if v else [],
                                     strong=v["strong"] if v else None, cands=[c.number for c in cands],
                                     top1_sim=cands[0].vector_sim if cands else None))
        print(f"prompts built in {time.time() - t0:.0f}s", flush=True)

        if args.dry_run:
            est = llm.estimate([j[1] for j in jobs], OUT_TOKENS)
            print(json.dumps(est, indent=2))
            return 0

        before = llm.spent()
        t1 = time.time()
        results, errors = run_calls(llm, jobs, args.workers)
        after = llm.spent()
        print(f"\n{len(results)}/{len(jobs)} results ({sum(r.cached for r in results.values())} from cache), "
              f"{len(errors)} errors, {time.time() - t1:.0f}s. Spent this run ${after - before:.4f}; "
              f"total recorded spend ${after:.4f} of ${llm.budget:.2f} budget.")
        for e in errors[:10]:
            print("  !", e)

        lab_keys = [j[0] for j in jobs if j[0][0] == "labels"]
        dup_keys = [j[0] for j in jobs if j[0][0] == "dup"]

        if args.pilot:
            for key in lab_keys:
                n = key[1]
                r = results.get(key)
                print(f"\n#{n} {data.created(n).date()} truth={sorted(data.truth[n])}")
                if r:
                    for g in sorted(r.parsed.labels, key=lambda g: -g.confidence):
                        print(f"   {g.confidence:.2f} {g.label:20s} {g.reason}")
                    print(f"   [{r.usage}, ${r.billed_usd:.5f}, {r.latency_s:.1f}s]")
            for row, key in zip(dup_rows, dup_keys):
                r = results.get(key)
                print(f"\n#{row['query']} {'DUPLICATE of ' + str(row['originals']) if row['positive'] else 'not a duplicate'}"
                      f"; candidates {row['cands']}")
                if r:
                    for c in r.parsed.candidates:
                        num = row["cands"][int(c.id[1:]) - 1]
                        mark = " <== original" if num in row["originals"] else ""
                        print(f"   {c.id} #{num}: p={c.probability:.2f} {c.reason}{mark}")
                    print(f"   [{r.usage}, ${r.billed_usd:.5f}, {r.latency_s:.1f}s]")
            print("\nlabels:", json.dumps(call_stats(results, lab_keys)))
            print("dups:  ", json.dumps(call_stats(results, dup_keys)))
            return 0

        cost = dict(model=llm.model, total_recorded_spend_usd=round(after, 4), budget_usd=llm.budget,
                    errors=errors)
        RESULTS.mkdir(exist_ok=True)
        suffix = f"_sample{args.sample}" if args.sample else ""

        if lab_keys:
            scores = {k[1]: results[k].parsed.scores() for k in lab_keys if k in results}
            stats = call_stats(results, lab_keys)
            for rule in ("loose", "strict"):
                d = data if rule == "loose" else load_data(conn, rule)
                if args.sample:
                    d.test = [n for n in d.test if n in scores]
                entry = evaluate_scores(d, scores, scored=True)
                entry["missing"] = sum(1 for n in d.test if n not in scores)
                out = dict(config=base_config(d, llm_model=llm.model, sample=args.sample, seed=args.seed,
                                              neighbours="hybrid k=10", output_tokens_estimate=OUT_TOKENS),
                           labels=dict(**label_config(d), predictors={LABEL_NAME: entry}),
                           cost=dict(**cost, calls=stats),
                           # per-issue label probabilities (numbers only), for tuning policy thresholds
                           scores={str(n): {l: round(v, 3) for l, v in sc.items()} for n, sc in sorted(scores.items())})
                (RESULTS / f"llm_labels_{rule}{suffix}.json").write_text(json.dumps(out, indent=2, default=str) + "\n")
                sl = entry["slices"]
                print(f"[{rule}] LLM labels macroF1 all {sl['all']['macro']['f1']:.3f} (n={sl['all']['n_issues']}), "
                      f"recent {sl['recent']['macro']['f1']:.3f} (n={sl['recent']['n_issues']}), "
                      f"post-cutoff {sl['post_cutoff']['macro']['f1']:.3f} (n={sl['post_cutoff']['n_issues']})")

        if dup_keys:
            base = duplicate_base_rate(conn)
            rows = []
            for row, key in zip(dup_rows, dup_keys):
                r = results.get(key)
                if r is None:
                    continue
                probs = {row["cands"][int(c.id[1:]) - 1]: c.probability for c in r.parsed.candidates}
                reasons = {row["cands"][int(c.id[1:]) - 1]: c.reason for c in r.parsed.candidates}
                # credit a flag on any known original of this duplicate
                orig = next((o for o in row["originals"] if o in row["cands"]), row["originals"][0] if row["originals"] else None)
                rows.append(dict(row, original=orig, probs=probs, reasons=reasons))
            per_month = issues_per_month(conn, data.snapshot)
            methods = {}
            for name in DUP_SCORERS:
                loo = cv_dup(rows, name, base, "loo")
                k5 = cv_dup(rows, name, base, "5fold", args.seed)
                methods[name] = dict(loo=loo, fold5=k5, policy=duplicate_policy(loo["cv"], base, per_month))
            pos_reach = [r for r in rows if r["positive"] and r["original"] in r["cands"]]
            out = dict(config=dict(llm_model=llm.model, candidates="hybrid top-5 at creation time", seed=args.seed,
                                   prompt="duplicate probability (maintainer would close one pointing to the other)",
                                   selection="threshold (and blend weight) maximising F1 on the training folds; "
                                             "ties -> higher precision, then higher threshold",
                                   base_rate=round(base, 4), generated=base_config(data)["generated"],
                                   git_commit=base_config(data)["git_commit"]),
                       n_pos=sum(r["positive"] for r in rows), n_neg=sum(not r["positive"] for r in rows),
                       ceiling=len(pos_reach),
                       llm_ranks_original_first=sum(1 for r in pos_reach if llm_best(r)[0] == r["original"]),
                       methods=methods,
                       cost=dict(**cost, calls=call_stats(results, dup_keys)),
                       queries=[dict(query=r["query"], positive=r["positive"], originals=r["originals"],
                                     cands=r["cands"], top1_sim=r["top1_sim"],
                                     probs={str(k): v for k, v in r["probs"].items()})
                                for r in rows])
            (RESULTS / "llm_duplicates.json").write_text(json.dumps(out, indent=2, default=str) + "\n")
            n_review = write_review(rows, data, llm.model)
            print(f"wrote {REVIEW.relative_to(PROJECT_ROOT)} ({n_review} candidate pairs)")
            print(f"ceiling (original in top 5) {out['ceiling']}/{out['n_pos']}; LLM ranks original first in "
                  f"{out['llm_ranks_original_first']}/{out['ceiling']}")
            for name, mth in methods.items():
                m, pol = mth["loo"]["cv"], mth["policy"]
                print(f"  {name:6s} LOO: P {m['precision']:.2f} ({m['correct']}/{m['flagged']}) R {m['correct']}/{m['n_pos']} "
                      f"({m['correct']}/{m['n_reachable']} reachable) FA {m['false_alarms']}/{m['n_neg']}; "
                      f"5-fold P {mth['fold5']['cv']['precision']:.2f} R {mth['fold5']['cv']['recall']:.2f}; "
                      f"thr med {mth['loo']['chosen_threshold_median']}; policy: {pol['point']['suggestions_per_month']}/mo, "
                      f"precision {pol['point']['precision']:.2f} -> {'speak' if pol['speak'] else 'silent'}")

    if not args.sample:
        sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
        import run_backtest
        run_backtest.write_doc()
        print("wrote docs/results.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
