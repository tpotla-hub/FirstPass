# Label ground truth: TRIAGE labels at creation + 7 days

Generated 2026-12-10 22:06 UTC by `scripts/build_label_truth.py`. Aggregates only.

## Rule

An issue's truth = TRIAGE-class labels (after alias mapping) that a maintainer added within 7 days of creation and that were still on the issue at creation + 7 days (net state: added then removed inside the window does not count). Maintainers = the derived `maintainers` table (OWNER/MEMBER/COLLABORATOR association, or labeled/closed others' issues).

## Alias map (`firstpass/labels.py`)

| Old name | Canonical |
|---|---|
| `documentation bug` | `documentation issue` |
| `documentation` | `documentation issue` |
| `Announcement` | `announcement` |
| `has test` | `Has a test` |
| `v1.7` | (dropped) |

Automatic rename inference (labels in events that no longer exist; share of their issues now carrying one current label never applied by an event):

| Old | Suggested | Issues | Share | Auto-accepted (≥90%) |
|---|---|---|---|---|
| `Announcement` | `announcement` | 4 | 100% | yes |
| `documentation` | `documentation issue` | 9 | 100% | yes |
| `documentation bug` | `documentation issue` | 26 | 100% | yes |
| `v1.7` | - | 4 | 0% | no |

`has test` → `Has a test` is a manual merge (both labels still exist).

## Classes (`firstpass/label_classes.toml`)

- TRIAGE: `announcement`, `bug`, `building`, `documentation issue`, `enhancement`, `enhancement-upstream`, `invalid`, `junk mail`, `not a bug`, `question`, `security`, `upstream bug`
- LIFECYCLE: `Fixed in next release`, `Has a test`, `Waiting for information`, `Works in rebased`, `duplicate`, `example required`, `fix developed`, `postpone`, `resolved`, `wontfix`

## Coverage

- Issues with ≥1 truth label: **1004 / 2549 (39.4%)**
- Of issues created after the first label event (2015-05-22): 1004 / 2546 (39.4%)
- Issues that ever got a TRIAGE label (any time, any actor): 1786; the 7-day maintainer rule keeps 1004 (56.2%)
- Truth rows: 1026; labels per labeled issue: 1.02
- Label events by non-maintainers: 993

| Year | Issues | With truth label | % |
|---|---|---|---|
| 2013 | 2 | 0 | 0% |
| 2015 | 30 | 23 | 77% |
| 2016 | 40 | 10 | 25% |
| 2017 | 28 | 7 | 25% |
| 2018 | 92 | 17 | 18% |
| 2019 | 159 | 39 | 25% |
| 2020 | 324 | 83 | 26% |
| 2021 | 335 | 126 | 38% |
| 2022 | 258 | 100 | 39% |
| 2023 | 321 | 116 | 36% |
| 2024 | 538 | 270 | 50% |
| 2025 | 250 | 134 | 54% |
| 2026 | 172 | 79 | 46% |

## Per-label counts

Labels with fewer than 15 truth examples are marked not predictable. 'Median delay' = days from issue creation to the label being added (all adds, any time), which shows how much each label is a day-1 decision.

| Label | Truth examples | Predictable | Median delay (days) | Adds within 7 d |
|---|---|---|---|---|
| `not a bug` | 455 | yes | 0.1 | 96% |
| `upstream bug` | 135 | yes | 0.7 | 86% |
| `bug` | 132 | yes | 0.0 | 98% |
| `enhancement` | 103 | yes | 0.0 | 97% |
| `question` | 96 | yes | 0.0 | 98% |
| `documentation issue` | 46 | yes | 0.1 | 94% |
| `invalid` | 33 | yes | 0.1 | 100% |
| `enhancement-upstream` | 14 | **no** (too few) | 2.0 | 67% |
| `announcement` | 7 | **no** (too few) | 0.0 | 89% |
| `building` | 3 | **no** (too few) | 0.5 | 100% |
| `junk mail` | 1 | **no** (too few) | 1.3 | 100% |
| `security` | 1 | **no** (too few) | 0.0 | 100% |

7 predictable TRIAGE labels; 1000 truth rows on them.

## Template auto-labels (excluded from truth; decision pending)

The old Markdown templates auto-applied a label at creation, with the reporter as the actor (all non-maintainer label events are these). Maintainers usually leave a correct auto-label in place rather than re-adding it, so the strict rule misses those confirmations. 'Kept after engagement' = the auto-label was still there at day 7 and a maintainer had commented or labeled within the window (and the label is not already truth).

| Label | Auto-applied | Kept after maintainer engagement | Truth now | Truth if counted |
|---|---|---|---|---|
| `bug` | 494 | 241 | 132 | 373 |
| `enhancement` | 302 | 234 | 103 | 337 |
| `question` | 187 | 178 | 96 | 274 |
