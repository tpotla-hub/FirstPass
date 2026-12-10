"""Materialize label_truth (+ label_truth_stats) and write docs/label_truth_report.md.

  uv run python scripts/build_label_truth.py [--days 7]

label_truth holds the LOOSE rule; rows with source='maintainer' are the STRICT
rule. Aggregates only in the report; no issue text.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone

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
        mcomments = defaultdict(list)
        for n, c in conn.execute("""SELECT c.issue_number, c.created_at FROM comments c
                                    JOIN maintainers m ON m.login = c.author"""):
            mcomments[n].append(c)

        in_use = {canonical(e["label"]) for e in events} | {canonical(l) for l in label_names}
        in_use |= {canonical(l) for s in current.values() for l in s}
        unclassified = sorted(l for l in in_use if l is not None and l not in classes)
        if unclassified:
            print(f"Unclassified labels (add them to label_classes.toml): {unclassified}")
            return 1

        by_issue = defaultdict(list)
        for e in events:
            by_issue[e["issue_number"]].append(e)
        rows = []  # loose rule; strict = source == 'maintainer'
        for i in issues:
            for label, info in labels_at_triage(i, by_issue[i["number"]], maintainers, classes,
                                                days=args.days, rule="loose",
                                                maintainer_comment_times=mcomments[i["number"]]).items():
                rows.append((i["number"], label, info["labeled_at"], info["actor"], args.days,
                             info["source"]))
        per = {"loose": Counter(r[1] for r in rows),
               "strict": Counter(r[1] for r in rows if r[5] == "maintainer")}
        stats = [(l, rule, classes[l], per[rule].get(l, 0), per[rule].get(l, 0) >= MIN_EXAMPLES)
                 for rule in ("loose", "strict") for l in sorted(classes) if classes[l] == "TRIAGE"]
        with conn.transaction():
            conn.execute("TRUNCATE label_truth, label_truth_stats")
            with conn.cursor() as cur:
                cur.executemany("INSERT INTO label_truth (issue_number, label, labeled_at, actor, "
                                "window_days, source) VALUES (%s, %s, %s, %s, %s, %s)", rows)
                cur.executemany("INSERT INTO label_truth_stats VALUES (%s, %s, %s, %s, %s)", stats)

    # ---- report ---------------------------------------------------------------
    n = len(issues)
    with_l = {r[0] for r in rows}
    with_s = {r[0] for r in rows if r[5] == "maintainer"}
    created = {i["number"]: i["created_at"] for i in issues}
    delays = defaultdict(list)
    for e in events:
        name = canonical(e["label"])
        if e["action"] == "labeled" and classes.get(name or "") == "TRIAGE":
            delays[name].append((e["created_at"] - created[e["issue_number"]]).total_seconds() / 86400)
    auto_events = sum(1 for e in events if e["action"] == "labeled" and e["actor"] not in maintainers)
    suggestions = infer_aliases(events, current, label_names)

    L = [f"# Label ground truth: TRIAGE labels at creation + {args.days} days\n",
         f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC by `scripts/build_label_truth.py`. "
         "Aggregates only.\n",
         "## Rules\n",
         f"- **loose (default)**: TRIAGE labels (after alias mapping) present at creation + {args.days} d "
         f"that were either added by a maintainer within the window, or applied by the issue template "
         f"at creation (reporter as actor, ≤60 s) on an issue a maintainer commented on within the "
         f"window. Net state: added then removed inside the window does not count.",
         "- **strict**: only labels a maintainer added within the window (the Prompt 3 rule).",
         "- Maintainers = the derived `maintainers` table. "
         f"All {auto_events} non-maintainer label events are template auto-labels.\n",
         "## Alias map (`firstpass/labels.py`)\n",
         table(["Old name", "Canonical"], [[f"`{k}`", f"`{v}`" if v else "(dropped)"]
                                           for k, v in LABEL_ALIASES.items()]),
         "\nAutomatic rename inference (labels in events that no longer exist; share of their issues "
         "now carrying one current label never applied by an event):\n",
         table(["Old", "Suggested", "Issues", "Share", "Auto-accepted (≥90%)"],
               [[f"`{s['old']}`", f"`{s['new']}`" if s['new'] else "-", s["issues"],
                 f"{100 * s['share']:.0f}%", "yes" if s["accepted"] else "no"] for s in suggestions]),
         "\n`has test` → `Has a test` is a manual merge (both labels still exist).\n",
         "## Classes (`firstpass/label_classes.toml`)\n",
         "- TRIAGE: " + ", ".join(f"`{l}`" for l in sorted(classes) if classes[l] == "TRIAGE"),
         "- LIFECYCLE: " + ", ".join(f"`{l}`" for l in sorted(classes) if classes[l] == "LIFECYCLE"),
         "", "## Coverage\n",
         table(["Rule", "Issues with ≥1 truth label", "%", "Truth rows"], [
             ["loose", len(with_l), f"{100 * len(with_l) / n:.1f}%", len(rows)],
             ["strict", len(with_s), f"{100 * len(with_s) / n:.1f}%",
              sum(1 for r in rows if r[5] == "maintainer")]]),
         ""]
    by_year = defaultdict(lambda: [0, 0, 0])
    for i in issues:
        y = by_year[i["created_at"].year]
        y[0] += 1
        y[1] += i["number"] in with_l
        y[2] += i["number"] in with_s
    L.append(table(["Year", "Issues", "Loose", "Strict"],
                   [[y, a, f"{b} ({100 * b / a:.0f}%)", f"{c} ({100 * c / a:.0f}%)"]
                    for y, (a, b, c) in sorted(by_year.items())]))
    L += ["", "## Per-label counts\n",
          f"Labels with fewer than {MIN_EXAMPLES} truth examples under a rule are not predictable "
          "under that rule. 'Median delay' = days from creation to the label being added (all adds, "
          "any actor, any time).\n"]
    trows = []
    for l in sorted((l for l in classes if classes[l] == "TRIAGE"), key=lambda l: -per["loose"].get(l, 0)):
        d = sorted(delays.get(l, []))
        trows.append([f"`{l}`", per["loose"].get(l, 0),
                      "yes" if per["loose"].get(l, 0) >= MIN_EXAMPLES else "**no**",
                      per["strict"].get(l, 0),
                      "yes" if per["strict"].get(l, 0) >= MIN_EXAMPLES else "**no**",
                      f"{d[len(d) // 2]:.1f}" if d else "-"])
    L.append(table(["Label", "Loose examples", "Predictable (loose)", "Strict examples",
                    "Predictable (strict)", "Median delay (d)"], trows))
    for rule in ("loose", "strict"):
        k = sum(1 for l, c in per[rule].items() if c >= MIN_EXAMPLES)
        L.append(f"\n{rule}: {k} predictable TRIAGE labels.")
    OUT.write_text("\n".join(L) + "\n")
    print("\n".join(L))
    print(f"\nwritten to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
