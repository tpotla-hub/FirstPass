# Data report: pymupdf/PyMuPDF

Generated 2026-12-10 21:57 UTC by `scripts/data_report.py` from the local DB (snapshot fetched 2026-12-10). Aggregates only; no issue text.

## Overview

| Item | Count |
|---|---|
| Issues (excluding PRs) | 2549 |
| Pull requests (merged) | 1124 (941) |
| Issue comments | 12290 |
| Label events (labeled/unlabeled) | 4075 |
| Other timeline events kept | 5259 |
| Releases on GitHub | 176 |
| Repo docs fetched | 8 |
| Maintainers (derived) | 8 (association: 7, labeled_others_issue: 1) |
| Issue date range | 2013-09-23 to 2026-12-10 |

## Issues by year and state

Note: `completed` is GitHub's default. The close events in the timeline carry an explicit reason only rarely (none given: 2246, not_planned: 36, duplicate: 6), so 'completed' mostly means 'closed, reason unknown', not 'fixed'.

| Year | Issues | Open | Closed: completed (default) | Closed: not planned | Closed: duplicate | Closed: no/other reason |
|---|---|---|---|---|---|---|
| 2013 | 2 | 0 | 2 | 0 | 0 | 0 |
| 2015 | 30 | 0 | 30 | 0 | 0 | 0 |
| 2016 | 40 | 0 | 40 | 0 | 0 | 0 |
| 2017 | 28 | 0 | 28 | 0 | 0 | 0 |
| 2018 | 92 | 0 | 92 | 0 | 0 | 0 |
| 2019 | 159 | 0 | 159 | 0 | 0 | 0 |
| 2020 | 324 | 0 | 324 | 0 | 0 | 0 |
| 2021 | 335 | 0 | 335 | 0 | 0 | 0 |
| 2022 | 258 | 0 | 249 | 9 | 0 | 0 |
| 2023 | 321 | 0 | 315 | 6 | 0 | 0 |
| 2024 | 538 | 6 | 520 | 12 | 0 | 0 |
| 2025 | 250 | 10 | 234 | 4 | 2 | 0 |
| 2026 | 172 | 45 | 120 | 3 | 4 | 0 |
| **All** | 2549 | 61 | 2448 | 34 | 6 | 0 |

## Labels

- Issues with ≥1 label now: **1987 / 2549 (78.0%)**
- Issues that were ever labeled (timeline): 2039 (80.0%)
- Label events by bots: 0 / 4075 (0.0%)
- Issues with current labels but no label events in their timeline: 1

Label frequency (current = on the issue now; ever = labeled at some point). Labels on fewer than 15 issues are flagged.

| Label | Issues now | Ever labeled | First event | Flag |
|---|---|---|---|---|
| `not a bug` | 489 | 483 | 2020-11 |  |
| `bug` | 400 | 647 | 2015-05 |  |
| `enhancement` | 386 | 422 | 2015-05 |  |
| `question` | 280 | 292 | 2015-05 |  |
| `wontfix` | 189 | 196 | 2016-12 |  |
| `fix developed` | 183 | 203 | 2023-11 |  |
| `Fixed in next release` | 174 | 266 | 2022-10 |  |
| `upstream bug` | 142 | 168 | 2019-04 |  |
| `resolved` | 122 | 124 | 2020-07 |  |
| `Waiting for information` | 82 | 175 | 2023-09 |  |
| `example required` | 62 | 137 | 2019-03 |  |
| `documentation issue` | 49 | 14 | 2024-03 |  |
| `duplicate` | 39 | 46 | 2019-11 |  |
| `postpone` | 38 | 47 | 2018-11 |  |
| `Has a test` | 23 | 23 | 2026-09 |  |
| `enhancement-upstream` | 20 | 21 | 2023-12 |  |
| `invalid` | 16 | 37 | 2019-03 |  |
| `has test` | 13 | 13 | 2025-08 | too rare to predict |
| `announcement` | 8 | 5 | 2019-06 | too rare to predict |
| `building` | 3 | 3 | 2015-05 | too rare to predict |
| `Works in rebased` | 3 | 3 | 2023-12 | too rare to predict |
| `junk mail` | 1 | 1 | 2026-12 | too rare to predict |
| `security` | 1 | 1 | 2024-04 | too rare to predict |

23 labels in use, 17 with ≥15 issues; 0 defined labels never used on an issue.
Labels seen in events that no longer exist under that name (renamed or deleted; events keep the old name): `documentation bug` (26), `documentation` (9), `Announcement` (4), `v1.7` (4)

## Duplicates

Four sources, one row per signal (sources are kept even when they disagree). `label` = the `duplicate` label (labeled events + current labels); when it names no original, the original is taken from a `#N` that a maintainer mentions on the issue within 7 days of the label (explicit 'duplicate of #N' preferred, then the closest comment).

| Source | Rows | Issues | Issues with known original | % |
|---|---|---|---|---|
| state_reason | 6 | 6 | 0 | 0.0% |
| marked_as_duplicate | 14 | 13 | 8 | 61.5% |
| comment | 47 | 43 | 43 | 100.0% |
| label | 46 | 46 | 39 | 84.8% |
| **any source** | 113 | 67 | 51 | 76.1% |

Overlap (issues flagged by both sources; diagonal = issues per source):

|  | state_reason | marked_as_duplicate | comment | label |
|---|---|---|---|---|
| state_reason | 6 | 1 | 1 | 1 |
| marked_as_duplicate | 1 | 13 | 8 | 4 |
| comment | 1 | 8 | 43 | 31 |
| label | 1 | 4 | 31 | 46 |

Flagged by one source only: state_reason 4, marked_as_duplicate 5, comment 8, label 14

### Answer key: duplicates with a known original

- **51 issues have a known original** (76.1% of 67 duplicate-flagged issues), giving **51 (duplicate, original) pairs**.
- Known only through label + nearby maintainer comment: 8 (the weakest evidence; spot-check before trusting).
- Confirmed by ≥2 sources: 35; those sources agree on 35. Issues with more than one candidate original: 0.
- Originals that are issues: 48; PRs: 0; not in this repo's data: 3. Original older than the duplicate: 46 / 51.
- Duplicate-flagged with no known original: 16 (usable as 'is a duplicate' labels, not as retrieval pairs).

## Fixing PRs and releases

| Fix source | Issues | PRs |
|---|---|---|
| closing_reference | 9 | 10 |
| pr_body | 47 | 47 |
| cross_reference | 0 | 0 |
| **any** | 47 | 48 |

- Issues with a known fixing PR: **47** (1.9% of 2448 closed-as-completed/unspecified issues)
- Issues closed by a commit that is not a PR merge commit (direct push): 15
- Issues referenced from at least one commit message: 318

| Release source | Issues |
|---|---|
| release_notes | 418 |
| changes_txt | 518 |
| pr_merge | 43 |
| **any (released)** | 542 |

- Issues with a known release: **542** (22.1% of closed-as-completed); 5 more listed under 'next version' (unreleased).
- Where both a PR-merge-derived release and a changelog release exist (36 issues), they agree on 34 (94.4%).

## Time to first maintainer comment

Issues not opened by a maintainer: 2458. With a maintainer reply: 2315 (94.2%). **Median time to first maintainer comment: 2.2 h** (p75 7.5 h).

| Year | Issues | Replied | Median | No maintainer comment |
|---|---|---|---|---|
| 2013 | 2 | 2 | 462.4 d | 0.0% |
| 2015 | 4 | 4 | 10.9 h | 0.0% |
| 2016 | 29 | 29 | 3.3 h | 0.0% |
| 2017 | 25 | 25 | 3.6 h | 0.0% |
| 2018 | 85 | 84 | 2.4 h | 1.2% |
| 2019 | 159 | 157 | 2.6 h | 1.3% |
| 2020 | 320 | 314 | 1.4 h | 1.9% |
| 2021 | 329 | 291 | 1.5 h | 11.6% |
| 2022 | 257 | 234 | 1.4 h | 8.9% |
| 2023 | 318 | 303 | 2.5 h | 4.7% |
| 2024 | 522 | 493 | 2.9 h | 5.6% |
| 2025 | 243 | 232 | 2.6 h | 4.5% |
| 2026 | 165 | 147 | 13.1 h | 10.9% |

Maintainer set is today's (see Overview), so early-year numbers may miss people who have since left.

## Issue template usage

Template detected when the body contains at least 2 of the headings the current template inserts (`bug_report.yml`: 5 headings; `feature_request.md`: 4 headings).

| Year | Issues | bug_report.yml | feature_request.md | none |
|---|---|---|---|---|
| 2013 | 2 | 0.0% | 0.0% | 100.0% |
| 2015 | 30 | 0.0% | 0.0% | 100.0% |
| 2016 | 40 | 0.0% | 0.0% | 100.0% |
| 2017 | 28 | 0.0% | 0.0% | 100.0% |
| 2018 | 92 | 0.0% | 0.0% | 100.0% |
| 2019 | 159 | 0.0% | 3.1% | 96.9% |
| 2020 | 324 | 0.0% | 2.2% | 97.8% |
| 2021 | 335 | 0.0% | 4.8% | 95.2% |
| 2022 | 258 | 0.0% | 6.2% | 93.8% |
| 2023 | 321 | 7.2% | 7.5% | 85.4% |
| 2024 | 538 | 77.7% | 5.0% | 17.3% |
| 2025 | 250 | 70.8% | 4.8% | 24.4% |
| 2026 | 172 | 69.2% | 4.1% | 26.7% |
| **All** | 2549 | 28.9% | 4.5% | 66.6% |

## Observations (computed)

- Only 51 of 67 duplicate-flagged issues have a known original; the other 16 cannot serve as positive pairs for duplicate retrieval without manual resolution.
- The changelog (release notes + changes.txt) links 542 issues to a release vs 47 with a fixing PR: the changelog is the better 'fixed in version X' source.
- Label renames are not reflected in old events (e.g. events for `documentation bug`, `documentation`, `Announcement`): the backtest needs a label alias map to line up historical events with today's label names.
- 1 issues carry labels with no labeled event in their timeline; for those the backtest cannot tell when the label appeared.

