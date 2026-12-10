"""Aggregate quality stats for parsed_issues -> docs/parse_report.md (no issue text).

  uv run python scripts/parse_report.py
"""

from __future__ import annotations

import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone

from firstpass.config import PROJECT_ROOT
from firstpass.db import connect

OUT = PROJECT_ROOT / "docs" / "parse_report.md"


def pct(a, b):
    return f"{100 * a / b:.1f}%" if b else "n/a"


def table(headers, rows):
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    return "\n".join(out + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows])


def main() -> int:
    with connect() as conn:
        rows = conn.execute("""
            SELECT p.issue_number, extract(year FROM i.created_at)::int, p.parse_version,
                   p.error_lines, p.primary_error, p.traceback_signature, p.pymupdf_version,
                   p.pymupdf_version_source, p.mupdf_version, p.python_version, p.os,
                   p.code_block_count, p.has_attachment, p.has_pdf, p.has_image, p.template,
                   p.template_sections, p.required_missing
            FROM parsed_issues p JOIN issues i ON i.number = p.issue_number""").fetchall()
        pairs = conn.execute("""
            SELECT DISTINCT d.issue_number, d.duplicate_of FROM duplicate_links d
            WHERE d.duplicate_of IS NOT NULL""").fetchall()
    if not rows:
        print("parsed_issues is empty; run scripts/parse_issues.py")
        return 1
    P = {r[0]: r for r in rows}
    n = len(rows)
    versions = Counter(r[2] for r in rows)
    has = lambda idx: sum(1 for r in rows if r[idx])  # noqa: E731

    L = ["# Parse report\n",
         f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC by `scripts/parse_report.py` "
         f"over {n} issues (parse_version: {dict(versions)}). Title + body only. Aggregates and "
         "normalized error strings only; no issue text.\n",
         "## Coverage\n"]
    any_err = sum(1 for r in rows if r[3])
    L.append(table(["Field", "Issues", "%"], [
        ["≥1 error string", any_err, pct(any_err, n)],
        ["Python traceback (signature)", has(5), pct(has(5), n)],
        ["PyMuPDF version", has(6), pct(has(6), n)],
        ["MuPDF version", has(8), pct(has(8), n)],
        ["Python version", has(9), pct(has(9), n)],
        ["OS", has(10), pct(has(10), n)],
        ["≥1 fenced code block", sum(1 for r in rows if r[11]), pct(sum(1 for r in rows if r[11]), n)],
        ["Any attachment", has(12), pct(has(12), n)],
        ["PDF link/attachment", has(13), pct(has(13), n)],
        ["Image/screenshot", has(14), pct(has(14), n)],
        ["Template detected", has(15), pct(has(15), n)],
    ]))
    L.append("\nPyMuPDF version source: " + ", ".join(
        f"{k}: {v}" for k, v in Counter(r[7] for r in rows if r[7]).most_common()))
    L.append("OS: " + ", ".join(f"{k}: {v}" for k, v in Counter(r[10] for r in rows if r[10]).most_common()))

    by_year = defaultdict(list)
    for r in rows:
        by_year[r[1]].append(r)
    L += ["", "### By year\n", table(
        ["Year", "Issues", "Error", "Traceback", "PyMuPDF ver", "Python ver", "OS", "Attachment", "Template"],
        [[y, len(rs), *[pct(sum(1 for r in rs if r[i]), len(rs)) for i in (3, 5, 6, 9, 10, 12, 15)]]
         for y, rs in sorted(by_year.items())])]

    # ---- templates --------------------------------------------------------
    L += ["", "## Template sections\n",
          "Status of each section of the detected template: filled, placeholder (template text "
          "left in), empty (blank or `_No response_`), missing (heading deleted).\n"]
    by_tpl = defaultdict(list)
    for r in rows:
        if r[15]:
            by_tpl[r[15]].append(r)
    for tpl, rs in sorted(by_tpl.items(), key=lambda kv: -len(kv[1])):
        stats: dict[str, Counter] = defaultdict(Counter)
        for r in rs:
            for h, st in (r[16] or {}).items():
                stats[h][st] += 1
        req_bad = sum(1 for r in rs if r[17])
        L.append(f"### `{tpl}`: {len(rs)} issues; {req_bad} ({pct(req_bad, len(rs))}) have a required "
                 f"section not filled\n")
        L.append(table(["Section", "Filled", "Placeholder", "Empty", "Missing"],
                       [[f"`{h}`", *[pct(c[s], len(rs)) for s in ("filled", "placeholder", "empty", "missing")]]
                        for h, c in stats.items()]))
        L.append("")

    # ---- errors -----------------------------------------------------------
    prim = Counter(r[4] for r in rows if r[4])
    types = Counter(e["type"] for r in rows for e in (r[3] or []))
    L += ["## Errors\n",
          f"{len(prim)} distinct normalized primary errors over {sum(prim.values())} issues; "
          f"{sum(1 for c in prim.values() if c > 1)} occur in more than one issue.\n",
          "Top exception types (all error lines): " + ", ".join(f"`{t}` {c}" for t, c in types.most_common(12)),
          "", "### Top 20 normalized primary errors\n",
          table(["#", "Issues", "Normalized error"],
                [[i + 1, c, "`" + e.replace("|", "\\|")[:140] + "`"] for i, (e, c) in enumerate(prim.most_common(20))])]
    sig = Counter(r[5] for r in rows if r[5])
    L.append(f"\nTraceback signatures: {len(sig)} distinct over {sum(sig.values())} issues; "
             f"{sum(1 for c in sig.values() if c > 1)} shared by ≥2 issues.")

    # ---- duplicate pairs ----------------------------------------------------
    pairs = [(a, b) for a, b in pairs if a in P and b in P]
    both_err = [(a, b) for a, b in pairs if P[a][4] and P[b][4]]
    same_prim = [(a, b) for a, b in both_err if P[a][4] == P[b][4]]
    any_overlap = [(a, b) for a, b in pairs
                   if {e["normalized"] for e in P[a][3] or []} & {e["normalized"] for e in P[b][3] or []}]
    same_specific = [(a, b) for a, b in same_prim if not P[a][4].startswith("Crash:")]
    same_sig = [(a, b) for a, b in pairs if P[a][5] and P[a][5] == P[b][5]]
    cand = [prim[P[a][4]] - 1 for a, _ in same_prim]
    L += ["", "## Exact-error matching on the duplicate answer key\n",
          f"Known (duplicate, original) pairs where both are issues: **{len(pairs)}**.\n",
          table(["Signal", "Pairs", "% of pairs"], [
              ["Both sides have an error string", len(both_err), pct(len(both_err), len(pairs))],
              ["**Identical normalized primary error**", len(same_prim), pct(len(same_prim), len(pairs))],
              ["... excluding the generic `Crash: segmentation fault`", len(same_specific),
               pct(len(same_specific), len(pairs))],
              ["Any shared normalized error line", len(any_overlap), pct(len(any_overlap), len(pairs))],
              ["Identical traceback signature", len(same_sig), pct(len(same_sig), len(pairs))],
          ]),
          f"\nPrecision side: for the pairs that match exactly, the duplicate's primary error is "
          f"shared with a median of {statistics.median(cand) if cand else 'n/a'} other issues "
          f"(max {max(cand) if cand else 'n/a'}), i.e. how many candidates exact matching would return."]
    OUT.write_text("\n".join(L) + "\n")
    print("\n".join(L))
    print(f"\nwritten to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
