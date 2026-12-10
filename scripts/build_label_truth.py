"""Materialize label_truth (+ label_truth_summary) and write docs/label_truth_report.md.

  uv run python scripts/build_label_truth.py [--days 7]

Aggregates only in the report; no issue text.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from firstpass.config import PROJECT_ROOT
from firstpass.db import connect, init_db
from firstpass.labels import (LABEL_ALIASES, MIN_EXAMPLES, canonical, infer_aliases,
                              labels_at_triage, load_label_classes)

OUT = PROJECT_ROOT / "docs" / "label_truth_report.md"


def table(headers, rows):
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    return "\n".join(out + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    args = ap.parse_args()
    classes = load_label_classes()
    init_db()
    with connect() as conn:
        issues = [dict(number=n, created_at=c, author=a) for n, c, a in
                  conn.execute("SELECT number, created_at, author FROM issues")]
        events = [dict(id=i, issue_number=n, label=l, action=a, actor=act, created_at=c)
                  for i, n, l, a, act, c in conn.execute(
                      "SELECT id, issue_number, label, action, actor, created_at FROM label_events")]
        current = defaultdict(set)
        for n, l in conn.execute("SELECT issue_number, label FROM issue_labels"):
            current[n].add(l)
        label_names = {r[0] for r in conn.execute("SELECT name FROM labels")}
        maintainers = {r[0] for r in conn.execute("SELECT login FROM maintainers")}

        # Every label in use must be classified after aliasing.
        in_use = {canonical(e["label"]) for e in events} | {canonical(l) for s in current.values() for l in s}
        in_use |= {canonical(l) for l in label_names}
        unclassified = sorted(l for l in in_use if l is not None and l not in classes)
        if unclassified:
            print(f"Unclassified labels (add them to label_classes.toml): {unclassified}")
            return 1

        by_issue = defaultdict(list)
        for e in events:
            by_issue[e["issue_number"]].append(e)
        truth_rows = []
        for i in issues:
            for label, info in labels_at_triage(i, by_issue[i["number"]], maintainers, classes,
                                                days=args.days).items():
                truth_rows.append((i["number"], label, info["labeled_at"], info["actor"], args.days))

        per_label = Counter(r[1] for r in truth_rows)
        summary = [(l, classes[l], per_label.get(l, 0), per_label.get(l, 0) >= MIN_EXAMPLES)
                   for l in sorted(classes) if classes[l] == "TRIAGE"]
        with conn.transaction():
            conn.execute("TRUNCATE label_truth, label_truth_summary")
            with conn.cursor() as cur:
                cur.executemany("INSERT INTO label_truth VALUES (%s, %s, %s, %s, %s)", truth_rows)
                cur.executemany("INSERT INTO label_truth_summary VALUES (%s, %s, %s, %s)", summary)

        # ---- report --------------------------------------------------------
        n_issues = len(issues)
        with_truth = {r[0] for r in truth_rows}
        first_event = min(e["created_at"] for e in events)
        eligible = [i for i in issues if i["created_at"] >= first_event]
        # Issues with any TRIAGE label ever (any actor, any time): how much the window rule drops
        ever_triage = {e["issue_number"] for e in events if e["action"] == "labeled"
                       and classes.get(canonical(e["label"]) or "") == "TRIAGE"}
        created_at = {i["number"]: i["created_at"] for i in issues}
        delays = defaultdict(list)
        for e in events:
            name = canonical(e["label"])
            if e["action"] == "labeled" and classes.get(name or "") == "TRIAGE":
                delays[name].append((e["created_at"] - created_at[e["issue_number"]]).total_seconds() / 86400)
        nonmaint = sum(1 for e in events if e["action"] == "labeled" and e["actor"] not in maintainers)

        suggestions = infer_aliases(events, current, label_names)
        L = [f"# Label ground truth: TRIAGE labels at creation + {args.days} days\n",
             f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC by "
             f"`scripts/build_label_truth.py`. Aggregates only.\n",
             "## Rule\n",
             f"An issue's truth = TRIAGE-class labels (after alias mapping) that a maintainer "
             f"added within {args.days} days of creation and that were still on the issue at "
             f"creation + {args.days} days (net state: added then removed inside the window does "
             f"not count). Maintainers = the derived `maintainers` table (OWNER/MEMBER/"
             f"COLLABORATOR association, or labeled/closed others' issues).\n",
             "## Alias map (`firstpass/labels.py`)\n",
             table(["Old name", "Canonical"], [[f"`{k}`", f"`{v}`" if v else "(dropped)"]
                                               for k, v in LABEL_ALIASES.items()]),
             "\nAutomatic rename inference (labels in events that no longer exist; share of "
             "their issues now carrying one current label never applied by an event):\n",
             table(["Old", "Suggested", "Issues", "Share", "Auto-accepted (≥90%)"],
                   [[f"`{s['old']}`", f"`{s['new']}`" if s['new'] else "-", s["issues"],
                     f"{100 * s['share']:.0f}%", "yes" if s["accepted"] else "no"]
                    for s in suggestions]),
             "\n`has test` → `Has a test` is a manual merge (both labels still exist).\n",
             "## Classes (`firstpass/label_classes.toml`)\n",
             "- TRIAGE: " + ", ".join(f"`{l}`" for l in sorted(classes) if classes[l] == "TRIAGE"),
             "- LIFECYCLE: " + ", ".join(f"`{l}`" for l in sorted(classes) if classes[l] == "LIFECYCLE"),
             "",
             "## Coverage\n",
             f"- Issues with ≥1 truth label: **{len(with_truth)} / {n_issues} "
             f"({100 * len(with_truth) / n_issues:.1f}%)**",
             f"- Of issues created after the first label event ({first_event:%Y-%m-%d}): "
             f"{len(with_truth)} / {len(eligible)} ({100 * len(with_truth) / len(eligible):.1f}%)",
             f"- Issues that ever got a TRIAGE label (any time, any actor): {len(ever_triage)}; "
             f"the {args.days}-day maintainer rule keeps {len(with_truth)} "
             f"({100 * len(with_truth) / max(1, len(ever_triage)):.1f}%)",
             f"- Truth rows: {len(truth_rows)}; labels per labeled issue: "
             f"{len(truth_rows) / max(1, len(with_truth)):.2f}",
             f"- Label events by non-maintainers: {nonmaint}",
             ""]
        by_year = defaultdict(lambda: [0, 0])
        for i in issues:
            by_year[i["created_at"].year][0] += 1
            by_year[i["created_at"].year][1] += i["number"] in with_truth
        L.append(table(["Year", "Issues", "With truth label", "%"],
                       [[y, a, b, f"{100 * b / a:.0f}%"] for y, (a, b) in sorted(by_year.items())]))
        L += ["", "## Per-label counts\n",
              f"Labels with fewer than {MIN_EXAMPLES} truth examples are marked not predictable. "
              f"'Median delay' = days from issue creation to the label being added (all adds, "
              f"any time), which shows how much each label is a day-1 decision.\n"]
        rows = []
        for l, _, n, ok in sorted(summary, key=lambda r: -r[2]):
            d = sorted(delays.get(l, []))
            med = f"{d[len(d) // 2]:.1f}" if d else "-"
            within = f"{100 * sum(x <= args.days for x in d) / len(d):.0f}%" if d else "-"
            rows.append([f"`{l}`", n, "yes" if ok else "**no** (too few)", med, within])
        L.append(table(["Label", "Truth examples", "Predictable", "Median delay (days)",
                        f"Adds within {args.days} d"], rows))
        n_pred = sum(1 for s in summary if s[3])

        L.append(f"\n{n_pred} predictable TRIAGE labels; "
                 f"{sum(1 for r in truth_rows if per_label[r[1]] >= MIN_EXAMPLES)} truth rows on them.")

        # ---- template auto-labels (not truth under the rule; shown for the decision) ----
        engaged = defaultdict(lambda: None)  # issue -> first maintainer comment/label time
        for n, c in conn.execute("""SELECT c.issue_number, min(c.created_at) FROM comments c
                                    JOIN maintainers m ON m.login = c.author GROUP BY 1"""):
            engaged[n] = c
        for e in events:
            if e["actor"] in maintainers and (engaged[e["issue_number"]] is None
                                              or e["created_at"] < engaged[e["issue_number"]]):
                engaged[e["issue_number"]] = e["created_at"]
        auto_kept, auto_any = Counter(), Counter()
        for i in issues:
            horizon = i["created_at"] + timedelta(days=args.days)
            evs = sorted(by_issue[i["number"]], key=lambda e: e["created_at"])
            autos = {canonical(e["label"]) for e in evs if e["action"] == "labeled"
                     and e["actor"] == i["author"] and e["actor"] not in maintainers
                     and (e["created_at"] - i["created_at"]).total_seconds() < 60}
            for l in autos:
                if classes.get(l or "") != "TRIAGE":
                    continue
                auto_any[l] += 1
                removed = any(canonical(e["label"]) == l and e["action"] == "unlabeled"
                              and e["created_at"] <= horizon for e in evs)
                eng = engaged[i["number"]]
                if not removed and eng is not None and eng <= horizon \
                        and l not in {r[1] for r in truth_rows if r[0] == i["number"]}:
                    auto_kept[l] += 1
        L += ["", "## Template auto-labels (excluded from truth; decision pending)\n",
              "The old Markdown templates auto-applied a label at creation, with the reporter as "
              "the actor (all non-maintainer label events are these). Maintainers usually leave a "
              "correct auto-label in place rather than re-adding it, so the strict rule misses "
              "those confirmations. 'Kept after engagement' = the auto-label was still there at "
              f"day {args.days} and a maintainer had commented or labeled within the window "
              "(and the label is not already truth).\n",
              table(["Label", "Auto-applied", "Kept after maintainer engagement",
                     "Truth now", "Truth if counted"],
                    [[f"`{l}`", auto_any[l], auto_kept[l], per_label.get(l, 0),
                      per_label.get(l, 0) + auto_kept[l]] for l in sorted(auto_any, key=lambda x: -auto_any[x])])]
    OUT.write_text("\n".join(L) + "\n")
    print("\n".join(L))
    print(f"\nwritten to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
