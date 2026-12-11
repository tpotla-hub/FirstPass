"""Policy + reply composer on recent issues.

  uv run python scripts/compose_replies.py --dry-run     # projected cost, calls nothing
  uv run python scripts/compose_replies.py               # -> results/policy.json, results/replies.json,
                                                         #    docs/sample_replies.md, data/sample_replies_full.md

1. Builds the policy config (results/policy.json) from the backtest results. Label thresholds are tuned
   on issues filed more than 12 months before the snapshot and checked on the last 12 months.
2. Runs the policy on the held-out recent eval issues (cached label scores) to measure how often
   firstpass would comment and how often its suggested labels are right.
3. For the N most recent issues that got a maintainer reply: label call (Haiku, cached if already in the
   eval), missing-info and fixed-in analyzers, policy decision, and, if anything passes, the composer
   call. Everything uses only data from before each issue's creation.

docs/sample_replies.md (committed) shows the maintainer's actual reply as a link plus what it did (asked
for, labels, outcome), not its text; data/sample_replies_full.md (git-ignored) also quotes the reply.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import timedelta

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
from run_llm import call_stats, run_calls  # noqa: E402

from firstpass.analyzers import (FIELD_NAMES, asked_fields, fixed_truth, maintainer_comments, parsed_rows,  # noqa: E402
                                 predict_missing, release_dates, suggest_fixed)
from firstpass.backtest import MERGE, TRUTH_DAYS, base_config, load_data  # noqa: E402
from firstpass.config import PROJECT_ROOT, get_settings  # noqa: E402
from firstpass.db import connect  # noqa: E402
from firstpass.llm import LLM  # noqa: E402
from firstpass.llm_tasks import FOOTER, ComposeOutput, LabelOutput, compose_request, label_request  # noqa: E402
from firstpass.policy import Plan, build_config, decide  # noqa: E402
from firstpass.retrieve import search  # noqa: E402

RESULTS = PROJECT_ROOT / "results"
DOC = PROJECT_ROOT / "docs" / "sample_replies.md"
FULL = PROJECT_ROOT / "data" / "sample_replies_full.md"
OUT_TOKENS = {"labels": 400, "compose": 450}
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    t0 = time.time()
    repo = get_settings().target_repo
    url = f"https://github.com/{repo}/issues/"

    with connect() as conn:
        data = load_data(conn, "loose")
        lab = json.loads((RESULTS / "llm_labels_loose.json").read_text())
        scores = {int(n): sc for n, sc in lab["scores"].items()}
        analyzers = json.loads((RESULTS / "analyzers.json").read_text())
        dups = json.loads((RESULTS / "llm_duplicates.json").read_text())
        cut = data.snapshot - timedelta(days=365)
        tune = [n for n in data.warm + data.test if n in scores and data.created(n) + timedelta(days=TRUTH_DAYS) < cut]
        held = [n for n in data.test if n in scores and data.created(n) >= cut]
        cfg = build_config(scores=scores, truth=data.truth, labels=data.predictable, tune=tune, held_out=held,
                           cut=cut, analyzers=analyzers, duplicates=dups)
        parsed = parsed_rows(conn)
        titles = dict(conn.execute("SELECT number, title FROM issues"))
        rels = release_dates(conn)
        tags = {t: t for (t,) in conn.execute("SELECT tag FROM releases")}

        # ---- policy on the held-out recent eval issues (label scores from the eval; no new calls)
        sim = []
        for n in held:
            ev = {l: [c.number for c in data.neighbours(n, "hybrid", 10) if l in c.triage_labels][:3]
                  for l in scores[n]}
            fix = suggest_fixed(search(conn, n, k=5, mode="hybrid", as_of=data.created(n)),
                                parsed.get(n, {}).get("pymupdf_version"))
            p = decide(cfg, n, label_scores=scores[n], label_evidence=ev,
                       missing_fields=predict_missing(parsed[n], titles[n]) if n in parsed else set(),
                       template=(parsed.get(n) or {}).get("template"), fix=fix)
            sim.append((n, p))
        lab_sugg = [(n, l["label"]) for n, p in sim for l in p.labels]
        mtruth = {n: {MERGE.get(t, t) for t in data.truth[n]} for n in held}    # policy suggests merged labels
        right = sum(1 for n, l in lab_sugg if l in mtruth[n])
        held_summary = dict(n=len(held), posted=sum(1 for _, p in sim if p.post),
                            with_labels=sum(1 for _, p in sim if p.labels),
                            with_missing=sum(1 for _, p in sim if p.missing),
                            with_fixed=sum(1 for _, p in sim if p.fixed_in),
                            labels_suggested=len(lab_sugg), labels_right=right,
                            label_precision=round(right / len(lab_sugg), 4) if lab_sugg else None,
                            truth_labels=sum(len(mtruth[n]) for n in held))
        print(f"policy on {len(held)} held-out recent eval issues: posts on {held_summary['posted']}, "
              f"{len(lab_sugg)} label suggestions, {right} right", flush=True)

        # ---- sample: most recent issues with a maintainer reply
        comments = maintainer_comments(conn, days=3650)
        sample = sorted((n for n in data.issues if n in comments and n in parsed), key=data.created)[-args.n:]
        llm = LLM(dry_run=args.dry_run)
        lab_jobs = []
        for n in sample:
            req = label_request(conn, n, data.neighbours(n, "hybrid", 10), data.predictable)
            lab_jobs.append((("labels", n), req, LabelOutput))
        if args.dry_run:
            # composer prompts depend on the label output; estimate with every issue posting,
            # each with two labels citing three issues (an upper bound on prompt size)
            comp = []
            for n in sample:
                p = Plan(n, labels=[dict(label="bug", confidence=0.9, similar=[1, 2, 3])] * 2,
                         missing=[dict(field=f, name=FIELD_NAMES[f]) for f in predict_missing(parsed[n], titles[n])])
                comp.append(compose_request(p, titles[n], repo, tags))
            est = llm.estimate([j[1] for j in lab_jobs] + comp, OUT_TOKENS)
            print(json.dumps(est, indent=2))
            return 0
        res, errors = run_calls(llm, lab_jobs, args.workers)
        plans, comp_jobs, comp_ctx = {}, [], {}
        for n in sample:
            r = res.get(("labels", n))
            if r is None:
                continue
            nb = data.neighbours(n, "hybrid", 10)
            sc = r.parsed.scores()
            fix = suggest_fixed(search(conn, n, k=5, mode="hybrid", as_of=data.created(n)),
                                parsed[n]["pymupdf_version"])
            p = decide(cfg, n, label_scores=sc, label_evidence=label_evidence(r.parsed.labels, nb),
                       missing_fields=predict_missing(parsed[n], titles[n]), template=parsed[n]["template"], fix=fix)
            plans[n] = (p, sc)
            if p.post:
                creq = compose_request(p, titles[n], repo, tags)
                comp_ctx[n] = creq.context["order"]
                comp_jobs.append((("compose", n), creq, ComposeOutput))
        res2, errors2 = run_calls(llm, comp_jobs, args.workers)
        res.update(res2)
        errors += errors2
        print(f"{len(sample)} issues, {len(comp_jobs)} replies composed, {len(errors)} errors; "
              f"total recorded spend ${llm.spent():.4f}", flush=True)
        for e in errors:
            print("  !", e)

        # ---- what the maintainer actually did (derived facts; text only in the git-ignored file)
        lab_by = {}
        for n, l, at in conn.execute("""SELECT e.issue_number, e.label, e.created_at FROM label_events e
                                        JOIN maintainers m ON m.login = e.actor WHERE e.action = 'labeled'
                                          AND e.issue_number = ANY(%s)""", (sample,)):
            lab_by.setdefault(n, []).append(l)
        state = {n: (s, r) for n, s, r in conn.execute(
            "SELECT number, state, state_reason FROM issues WHERE number = ANY(%s)", (sample,))}
        rows = []
        for n in sample:
            if n not in plans:
                continue
            p, sc = plans[n]
            first = comments[n][0]
            comp = res.get(("compose", n))
            rows.append(dict(
                number=n, created=str(data.created(n).date()), plan=p.as_dict(),
                label_scores={l: round(v, 2) for l, v in sorted(sc.items(), key=lambda kv: -kv[1])},
                reply=(comp.parsed.text(list(comp_ctx[n])) + FOOTER) if comp else None,
                reply_error=next((e for e in errors if f"'compose', {n})" in e), None),
                maintainer=dict(first_reply_id=first["id"], first_reply_at=str(first["created_at"].date()),
                                asked=sorted(asked_fields(first["body"])),
                                said_fixed=fixed_truth(first["body"], data.created(n), rels),
                                labels_added=sorted(set(lab_by.get(n, []))),
                                state="/".join(x for x in state[n] if x))))
        out = dict(config=base_config(data, n=len(rows)), policy=cfg, held_out_policy=held_summary,
                   cost=dict(labels=call_stats(res, [j[0] for j in lab_jobs]),
                             compose=call_stats(res, [j[0] for j in comp_jobs]),
                             total_recorded_spend_usd=round(llm.spent(), 4)),
                   replies=rows)
        (RESULTS / "policy.json").write_text(json.dumps(cfg, indent=2) + "\n")
        (RESULTS / "replies.json").write_text(json.dumps(out, indent=2, default=str) + "\n")

        # ---- docs
        def block(r, full: bool) -> list[str]:
            n, p, m = r["number"], r["plan"], r["maintainer"]
            L = [f"## [#{n}]({url}{n}) (filed {r['created']})\n"]
            sugg = ", ".join(f"`{l['label']}` {l['confidence']:.2f}" for l in p["labels"]) or "none"
            L.append(f"**Policy:** labels: {sugg}; asks: "
                     f"{', '.join(x['field'] for x in p['missing']) or 'none'}; fixed-in: "
                     f"{p['fixed_in']['release'] if p['fixed_in'] else 'none'}; duplicates: never.  ")
            if p["skipped"]:
                L.append("Left out: " + "; ".join(p["skipped"]) + ".\n")
            else:
                L.append("")
            if r["reply"]:
                L += ["**firstpass would post:**\n", "\n".join("> " + x for x in r["reply"].splitlines()), ""]
            elif r["reply_error"]:
                L += [f"**firstpass would post nothing** (composer output failed validation: {r['reply_error']}).\n"]
            else:
                L += ["**firstpass would post nothing** (no component passed the policy).\n"]
            did = [f"asked for {', '.join(m['asked'])}" if m["asked"] else "no ask for information",
                   f"labels {', '.join(f'`{x}`' for x in m['labels_added'])}" if m["labels_added"] else "no labels",
                   {"specific": "pointed to an earlier release", "generic": "suggested upgrading"}.get(
                       m["said_fixed"] or "", ""),
                   f"issue now {m['state']}"]
            L.append(f"**Maintainer's first reply** ([{m['first_reply_at']}]({url}{n}#issuecomment-{m['first_reply_id']})): "
                     + "; ".join(x for x in did if x) + ".\n")
            if full:
                body = next(c["body"] for c in comments[n] if c["id"] == m["first_reply_id"]) or ""
                L += ["\n".join("> " + x for x in body.strip().splitlines()), ""]
            return L

        head = ["# Sample replies (shadow mode: nothing was posted)\n",
                f"Generated by `scripts/compose_replies.py` for the {len(rows)} most recent issues with a maintainer "
                f"reply. For each: what the policy let through (`results/policy.json`), the comment the composer "
                f"(`{llm.model}`) wrote from it, and what the maintainer's first reply did. The maintainer's text is "
                "not reproduced here (raw issue text is not committed); follow the link, or see "
                "`data/sample_replies_full.md` locally. Inputs use only data from before each issue was filed.\n"]
        DOC.write_text("\n".join(head + [x for r in rows for x in block(r, False)]) + "\n")
        FULL.parent.mkdir(exist_ok=True)
        FULL.write_text("\n".join(head + [x for r in rows for x in block(r, True)]) + "\n")

    sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
    import run_backtest
    run_backtest.write_doc()
    print(f"done in {time.time() - t0:.0f}s; wrote results/policy.json, results/replies.json, {DOC.name}, "
          f"data/{FULL.name}, docs/results.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
