"""Aggregate stats over the loaded history -> docs/data_report.md (committed).

Only counts, rates and label names are written: never issue titles or bodies.
  uv run python scripts/data_report.py
"""

from __future__ import annotations

import re
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from itertools import combinations

from firstpass.config import PROJECT_ROOT, get_settings
from firstpass.db import connect

OUT = PROJECT_ROOT / "docs" / "data_report.md"
RARE = 15
DUP_SOURCES = ["state_reason", "marked_as_duplicate", "comment", "label"]
FIX_SOURCES = ["closing_reference", "pr_body", "cross_reference"]
REL_SOURCES = ["release_notes", "changes_txt", "pr_merge"]


def pct(a: int, b: int) -> str:
    return f"{100 * a / b:.1f}%" if b else "n/a"


def table(headers: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def fmt_hours(h: float | None) -> str:
    if h is None:
        return "n/a"
    return f"{h:.1f} h" if h < 48 else f"{h / 24:.1f} d"


def template_headings(docs: dict[str, str]) -> dict[str, list[str]]:
    """Headings each issue template leaves in a submitted body."""
    out = {}
    for path, content in docs.items():
        if not path.startswith(".github/ISSUE_TEMPLATE/"):
            continue
        name = path.rsplit("/", 1)[1]
        if name.endswith((".yml", ".yaml")):
            if name.startswith("config"):
                continue
            heads = [f"### {m.strip()}" for m in re.findall(r"^\s+label:\s*(.+)$", content, re.M)]
        else:
            body = content.split("---", 2)[-1] if content.startswith("---") else content
            heads = [l.strip() for l in body.splitlines()
                     if re.match(r"^\s*(#{1,6}\s+\S|\*\*[^*]+\*\*\s*:?\s*$)", l)]
        if heads:
            out[name] = heads
    return out


def main() -> int:
    repo = get_settings().target_repo
    with connect() as conn:
        q = lambda sql, *a: conn.execute(sql, a).fetchall()  # noqa: E731
        one = lambda sql, *a: conn.execute(sql, a).fetchone()[0]  # noqa: E731

        n_issues = one("SELECT count(*) FROM issues")
        if n_issues == 0:
            print("No issues loaded; run scripts/fetch_history.py first.")
            return 1
        n_prs = one("SELECT count(*) FROM pull_requests")
        n_merged = one("SELECT count(*) FROM pull_requests WHERE merged_at IS NOT NULL")
        n_comments = one("SELECT count(*) FROM comments")
        first, last = q("SELECT min(created_at), max(created_at) FROM issues")[0]
        fetched = one("SELECT max(fetched_at) FROM repo_docs")
        maint = {r[0] for r in q("SELECT login FROM maintainers")}
        maint_reasons = Counter(r[0].split(":")[0] for r in q("SELECT reason FROM maintainers"))

        L: list[str] = []
        L.append(f"# Data report: {repo}\n")
        L.append(f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC by "
                 f"`scripts/data_report.py` from the local DB (snapshot fetched "
                 f"{fetched:%Y-%m-%d}). Aggregates only; no issue text.\n")

        # ---- overview -------------------------------------------------------
        L.append("## Overview\n")
        L.append(table(["Item", "Count"], [
            ["Issues (excluding PRs)", n_issues],
            ["Pull requests (merged)", f"{n_prs} ({n_merged})"],
            ["Issue comments", n_comments],
            ["Label events (labeled/unlabeled)", one("SELECT count(*) FROM label_events")],
            ["Other timeline events kept", one("SELECT count(*) FROM timeline_events")],
            ["Releases on GitHub", one("SELECT count(*) FROM releases")],
            ["Repo docs fetched", one("SELECT count(*) FROM repo_docs")],
            ["Maintainers (derived)", f"{len(maint)} ("
             + ", ".join(f"{k}: {v}" for k, v in maint_reasons.most_common()) + ")"],
            ["Issue date range", f"{first:%Y-%m-%d} to {last:%Y-%m-%d}"],
        ]))
        L.append("")

        # ---- by year & state ------------------------------------------------
        L.append("## Issues by year and state\n")
        rows = q("""SELECT extract(year FROM created_at)::int y, count(*),
                      count(*) FILTER (WHERE state='open'),
                      count(*) FILTER (WHERE state='closed' AND state_reason='completed'),
                      count(*) FILTER (WHERE state='closed' AND state_reason='not_planned'),
                      count(*) FILTER (WHERE state='closed' AND state_reason='duplicate'),
                      count(*) FILTER (WHERE state='closed' AND (state_reason IS NULL OR
                                       state_reason NOT IN ('completed','not_planned','duplicate')))
                    FROM issues GROUP BY 1 ORDER BY 1""")
        tot = [sum(r[i] for r in rows) for i in range(1, 7)]
        explicit = q("""SELECT coalesce(state_reason, 'none given'), count(*) FROM timeline_events
                        WHERE event='closed' GROUP BY 1 ORDER BY 2 DESC""")
        L.append("Note: `completed` is GitHub's default. The close events in the timeline carry "
                 "an explicit reason only rarely ("
                 + ", ".join(f"{r}: {n}" for r, n in explicit)
                 + "), so 'completed' mostly means 'closed, reason unknown', not 'fixed'.\n")
        L.append(table(["Year", "Issues", "Open", "Closed: completed (default)", "Closed: not planned",
                        "Closed: duplicate", "Closed: no/other reason"],
                       [list(r) for r in rows] + [["**All**", *tot]]))
        L.append("")

        # ---- labels -----------------------------------------------------------
        L.append("## Labels\n")
        labeled_now = one("SELECT count(DISTINCT issue_number) FROM issue_labels")
        ever = one("SELECT count(DISTINCT issue_number) FROM label_events WHERE action='labeled'")
        bot_ev = one("SELECT count(*) FROM label_events WHERE actor LIKE %s", '%[bot]')
        n_le = one("SELECT count(*) FROM label_events")
        no_ev = one("""SELECT count(DISTINCT il.issue_number) FROM issue_labels il
                       WHERE NOT EXISTS (SELECT 1 FROM label_events e
                                         WHERE e.issue_number = il.issue_number)""")
        L.append(f"- Issues with ≥1 label now: **{labeled_now} / {n_issues} ({pct(labeled_now, n_issues)})**")
        L.append(f"- Issues that were ever labeled (timeline): {ever} ({pct(ever, n_issues)})")
        L.append(f"- Label events by bots: {bot_ev} / {n_le} ({pct(bot_ev, n_le)})")
        L.append(f"- Issues with current labels but no label events in their timeline: {no_ev}\n")
        rows = q("""SELECT l.name,
                       (SELECT count(*) FROM issue_labels il WHERE il.label=l.name) cur,
                       (SELECT count(DISTINCT issue_number) FROM label_events e
                        WHERE e.label=l.name AND e.action='labeled') ever,
                       (SELECT min(created_at) FROM label_events e WHERE e.label=l.name) first_use
                    FROM labels l ORDER BY cur DESC, ever DESC, l.name""")
        # labels that exist on issues/events but were deleted from the label list
        extra = q("""SELECT label, count(DISTINCT issue_number) FROM label_events
                     WHERE action='labeled' AND label NOT IN (SELECT name FROM labels)
                     GROUP BY 1 ORDER BY 2 DESC""")
        trows, rare, unused = [], 0, 0
        for name, cur, ev, fu in rows:
            if cur == 0 and ev == 0:
                unused += 1
                continue
            flag = "too rare to predict" if cur < RARE else ""
            rare += cur < RARE
            trows.append([f"`{name}`", cur, ev, f"{fu:%Y-%m}" if fu else "", flag])
        L.append(f"Label frequency (current = on the issue now; ever = labeled at some point). "
                 f"Labels on fewer than {RARE} issues are flagged.\n")
        L.append(table(["Label", "Issues now", "Ever labeled", "First event", "Flag"], trows))
        L.append(f"\n{len(trows)} labels in use, {len(trows) - rare} with ≥{RARE} issues; "
                 f"{unused} defined labels never used on an issue.")
        if extra:
            L.append(f"Labels seen in events that no longer exist under that name (renamed or "
                     f"deleted; events keep the old name): "
                     + ", ".join(f"`{n}` ({c})" for n, c in extra[:10]))
        L.append("")

        # ---- duplicates --------------------------------------------------------
        L.append("## Duplicates\n")
        dl = q("SELECT issue_number, duplicate_of, source, target_evidence FROM duplicate_links")
        issue_set = {r[0] for r in q("SELECT number FROM issues")}
        pr_set = {r[0] for r in q("SELECT number FROM pull_requests")}
        by_src: dict[str, set] = defaultdict(set)
        targets: dict[int, dict[str, set]] = defaultdict(lambda: defaultdict(set))
        for i, d, s, _ in dl:
            by_src[s].add(i)
            if d is not None:
                targets[i][s].add(d)
        union = set().union(*by_src.values()) if by_src else set()
        known = {i for i in union if any(targets[i].values())}

        L.append("Four sources, one row per signal (sources are kept even when they disagree). "
                 "`label` = the `duplicate` label (labeled events + current labels); when it names "
                 "no original, the original is taken from a `#N` that a maintainer mentions on the "
                 "issue within 7 days of the label (explicit 'duplicate of #N' preferred, then the "
                 "closest comment).\n")
        rows = []
        for s in DUP_SOURCES:
            n_rows = sum(1 for x in dl if x[2] == s)
            n_known = sum(1 for i in by_src[s] if targets[i].get(s))
            rows.append([s, n_rows, len(by_src[s]), n_known, pct(n_known, len(by_src[s]))])
        rows.append(["**any source**", len(dl), len(union), len(known), pct(len(known), len(union))])
        L.append(table(["Source", "Rows", "Issues", "Issues with known original", "%"], rows))
        L.append("")

        L.append("Overlap (issues flagged by both sources; diagonal = issues per source):\n")
        L.append(table(["", *DUP_SOURCES],
                       [[a, *[len(by_src[a] & by_src[b]) for b in DUP_SOURCES]] for a in DUP_SOURCES]))
        only = {s: len(by_src[s] - set().union(*(by_src[o] for o in DUP_SOURCES if o != s)))
                for s in DUP_SOURCES}
        L.append("\nFlagged by one source only: " + ", ".join(f"{k} {v}" for k, v in only.items()))
        L.append("")

        # The answer key: (duplicate, original) pairs with a known original.
        pairs = {(i, d) for i in known for ss in targets[i].values() for d in ss}
        multi = [i for i in known if len(targets[i]) >= 2]
        agree = sum(1 for i in multi if set.intersection(*targets[i].values()))
        conflicting = sum(1 for i in known if len(set().union(*targets[i].values())) > 1)
        label_only = sum(1 for i in known if set(targets[i]) == {"label"})
        orig_issue = sum(1 for _, d in pairs if d in issue_set)
        orig_pr = sum(1 for _, d in pairs if d in pr_set)
        orig_missing = len(pairs) - orig_issue - orig_pr
        older = sum(1 for i, d in pairs if d < i)
        L.append("### Answer key: duplicates with a known original\n")
        L.append(f"- **{len(known)} issues have a known original** "
                 f"({pct(len(known), len(union))} of {len(union)} duplicate-flagged issues), "
                 f"giving **{len(pairs)} (duplicate, original) pairs**.")
        L.append(f"- Known only through label + nearby maintainer comment: {label_only} "
                 f"(the weakest evidence; spot-check before trusting).")
        L.append(f"- Confirmed by ≥2 sources: {len(multi)}; those sources agree on {agree}. "
                 f"Issues with more than one candidate original: {conflicting}.")
        L.append(f"- Originals that are issues: {orig_issue}; PRs: {orig_pr}; "
                 f"not in this repo's data: {orig_missing}. Original older than the duplicate: "
                 f"{older} / {len(pairs)}.")
        L.append(f"- Duplicate-flagged with no known original: {len(union) - len(known)} "
                 f"(usable as 'is a duplicate' labels, not as retrieval pairs).")
        L.append("")

        # ---- fixes & releases ------------------------------------------------
        L.append("## Fixing PRs and releases\n")
        closed_done = one("SELECT count(*) FROM issues WHERE state='closed' AND "
                          "coalesce(state_reason,'completed')='completed'")
        rows = []
        for s in FIX_SOURCES:
            rows.append([s, one("SELECT count(DISTINCT issue_number) FROM issue_fixes WHERE source=%s", s),
                         one("SELECT count(DISTINCT pr_number) FROM issue_fixes WHERE source=%s", s)])
        any_fix = one("SELECT count(DISTINCT issue_number) FROM issue_fixes")
        rows.append(["**any**", any_fix, one("SELECT count(DISTINCT pr_number) FROM issue_fixes")])
        L.append(table(["Fix source", "Issues", "PRs"], rows))
        direct = one("""SELECT count(DISTINCT t.issue_number) FROM timeline_events t
                        WHERE t.event='closed' AND t.commit_id IS NOT NULL
                          AND t.commit_id NOT IN (SELECT merge_commit_sha FROM pull_requests
                                                  WHERE merge_commit_sha IS NOT NULL)""")
        refd = one("""SELECT count(DISTINCT issue_number) FROM timeline_events
                      WHERE event='referenced' AND commit_id IS NOT NULL""")
        L.append(f"\n- Issues with a known fixing PR: **{any_fix}** "
                 f"({pct(any_fix, closed_done)} of {closed_done} closed-as-completed/unspecified issues)")
        L.append(f"- Issues closed by a commit that is not a PR merge commit (direct push): {direct}")
        L.append(f"- Issues referenced from at least one commit message: {refd}\n")
        rows = []
        for s in REL_SOURCES:
            rows.append([s, one("SELECT count(DISTINCT issue_number) FROM issue_releases WHERE source=%s", s)])
        any_rel = one("SELECT count(DISTINCT issue_number) FROM issue_releases WHERE release_tag <> 'next'")
        nxt = one("SELECT count(DISTINCT issue_number) FROM issue_releases WHERE release_tag='next'")
        rows.append(["**any (released)**", any_rel])
        L.append(table(["Release source", "Issues"], rows))
        rel = defaultdict(dict)
        for i, tag, s in q("SELECT issue_number, release_tag, source FROM issue_releases"):
            rel[i].setdefault(s, set()).add(tag)
        both = [i for i in rel if "pr_merge" in rel[i] and ({"release_notes", "changes_txt"} & rel[i].keys())]
        agree = sum(1 for i in both if rel[i]["pr_merge"] & (rel[i].get("release_notes", set())
                                                            | rel[i].get("changes_txt", set())))
        L.append(f"\n- Issues with a known release: **{any_rel}** ({pct(any_rel, closed_done)} of "
                 f"closed-as-completed); {nxt} more listed under 'next version' (unreleased).")
        L.append(f"- Where both a PR-merge-derived release and a changelog release exist ({len(both)} "
                 f"issues), they agree on {agree} ({pct(agree, len(both))}).")
        L.append("")

        # ---- time to first maintainer comment --------------------------------
        L.append("## Time to first maintainer comment\n")
        rows = q("""SELECT i.number, i.created_at, i.author,
                       (SELECT min(c.created_at) FROM comments c
                        WHERE c.issue_number=i.number AND c.author = ANY(%s) AND c.author <> coalesce(i.author,''))
                    FROM issues i""", list(maint))
        per_year: dict[int, list[float]] = defaultdict(list)
        none_by_year: Counter = Counter()
        considered = Counter()
        for num, created, author, first_c in rows:
            if author in maint:
                continue  # maintainer-filed issues are not "incoming"
            considered[created.year] += 1
            if first_c is None:
                none_by_year[created.year] += 1
            else:
                per_year[created.year].append((first_c - created).total_seconds() / 3600)
        allv = [v for vs in per_year.values() for v in vs]
        n_cons = sum(considered.values())
        L.append(f"Issues not opened by a maintainer: {n_cons}. With a maintainer reply: {len(allv)} "
                 f"({pct(len(allv), n_cons)}). **Median time to first maintainer comment: "
                 f"{fmt_hours(statistics.median(allv) if allv else None)}** "
                 f"(p75 {fmt_hours(statistics.quantiles(allv, n=4)[2] if len(allv) > 3 else None)}).\n")
        L.append(table(["Year", "Issues", "Replied", "Median", "No maintainer comment"],
                       [[y, considered[y], len(per_year[y]),
                         fmt_hours(statistics.median(per_year[y]) if per_year[y] else None),
                         pct(none_by_year[y], considered[y])] for y in sorted(considered)]))
        L.append("\nMaintainer set is today's (see Overview), so early-year numbers may miss "
                 "people who have since left.\n")

        # ---- templates -------------------------------------------------------
        L.append("## Issue template usage\n")
        docs = dict(q("SELECT path, content FROM repo_docs"))
        heads = template_headings(docs)
        bodies = q("SELECT extract(year FROM created_at)::int, body FROM issues")
        use: dict[int, Counter] = defaultdict(Counter)
        for y, body in bodies:
            body = body or ""
            hit = "none"
            for name, hs in heads.items():
                if sum(h.lower() in body.lower() for h in hs) >= min(2, len(hs)):
                    hit = name
                    break
            use[y][hit] += 1
            use[y]["_n"] += 1
        names = list(heads) + ["none"]
        L.append("Template detected when the body contains at least 2 of the headings the "
                 "current template inserts (" + "; ".join(f"`{k}`: {len(v)} headings"
                                                          for k, v in heads.items()) + ").\n")
        tot = Counter()
        for y in use:
            tot.update(use[y])
        L.append(table(["Year", "Issues", *names],
                       [[y, use[y]["_n"], *[pct(use[y][n], use[y]["_n"]) for n in names]]
                        for y in sorted(use)]
                       + [["**All**", tot["_n"], *[pct(tot[n], tot["_n"]) for n in names]]]))
        L.append("")

        # ---- observations ----------------------------------------------------
        L.append("## Observations (computed)\n")
        obs = []
        no_reason = one("SELECT count(*) FROM issues WHERE state='closed' AND state_reason IS NULL")
        if no_reason:
            obs.append(f"{no_reason} closed issues have no state_reason (older closes predate the field).")
        if len(known) < len(union):
            obs.append(f"Only {len(known)} of {len(union)} duplicate-flagged issues have a known "
                       f"original; the other {len(union) - len(known)} cannot serve as positive "
                       f"pairs for duplicate retrieval without manual resolution.")
        if direct > any_fix:
            obs.append("More issues are closed by direct commits than by merged PRs: fixes "
                       "mostly bypass PRs, so PR-based fix links undercount real fixes.")
        if any_rel > any_fix:
            obs.append(f"The changelog (release notes + changes.txt) links {any_rel} issues to a "
                       f"release vs {any_fix} with a fixing PR: the changelog is the better "
                       f"'fixed in version X' source.")
        if extra:
            obs.append("Label renames are not reflected in old events (e.g. events for "
                       + ", ".join(f"`{n}`" for n, _ in extra[:3]) + "): the backtest needs a "
                       "label alias map to line up historical events with today's label names.")
        if no_ev:
            obs.append(f"{no_ev} issues carry labels with no labeled event in their timeline; "
                       f"for those the backtest cannot tell when the label appeared.")
        L += [f"- {o}" for o in obs] or ["- none"]
        L.append("")

    OUT.write_text("\n".join(L) + "\n")
    print("\n".join(L))
    print(f"\nwritten to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
