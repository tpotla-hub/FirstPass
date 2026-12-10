# Label ground truth: TRIAGE labels at creation + 7 days

Generated 2026-12-10 23:29 UTC by `scripts/build_label_truth.py`. Aggregates only.

## Rules

- **loose (default)**: TRIAGE labels (after alias mapping) present at creation + 7 d that were either added by a maintainer within the window, or applied by the issue template at creation (reporter as actor, ≤60 s) on an issue a maintainer commented on within the window. Net state: added then removed inside the window does not count.
- **strict**: only labels a maintainer added within the window (the Prompt 3 rule).
- Maintainers = the derived `maintainers` table. All 993 non-maintainer label events are template auto-labels.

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

| Rule | Issues with ≥1 truth label | % | Truth rows |
|---|---|---|---|
| loose | 1634 | 64.1% | 1676 |
| strict | 1004 | 39.4% | 1026 |

| Year | Issues | Loose | Strict |
|---|---|---|---|
| 2013 | 2 | 0 (0%) | 0 (0%) |
| 2015 | 30 | 23 (77%) | 23 (77%) |
| 2016 | 40 | 10 (25%) | 10 (25%) |
| 2017 | 28 | 7 (25%) | 7 (25%) |
| 2018 | 92 | 17 (18%) | 17 (18%) |
| 2019 | 159 | 112 (70%) | 39 (25%) |
| 2020 | 324 | 306 (94%) | 83 (26%) |
| 2021 | 335 | 250 (75%) | 126 (38%) |
| 2022 | 258 | 183 (71%) | 100 (39%) |
| 2023 | 321 | 164 (51%) | 116 (36%) |
| 2024 | 538 | 323 (60%) | 270 (50%) |
| 2025 | 250 | 151 (60%) | 134 (54%) |
| 2026 | 172 | 88 (51%) | 79 (46%) |

## Per-label counts

Labels with fewer than 15 truth examples under a rule are not predictable under that rule. 'Median delay' = days from creation to the label being added (all adds, any actor, any time).

| Label | Loose examples | Predictable (loose) | Strict examples | Predictable (strict) | Median delay (d) |
|---|---|---|---|---|---|
| `not a bug` | 455 | yes | 455 | yes | 0.1 |
| `bug` | 373 | yes | 132 | yes | 0.0 |
| `enhancement` | 336 | yes | 103 | yes | 0.0 |
| `question` | 272 | yes | 96 | yes | 0.0 |
| `upstream bug` | 135 | yes | 135 | yes | 0.7 |
| `documentation issue` | 46 | yes | 46 | yes | 0.1 |
| `invalid` | 33 | yes | 33 | yes | 0.1 |
| `enhancement-upstream` | 14 | **no** | 14 | **no** | 2.0 |
| `announcement` | 7 | **no** | 7 | **no** | 0.0 |
| `building` | 3 | **no** | 3 | **no** | 0.5 |
| `security` | 1 | **no** | 1 | **no** | 0.0 |
| `junk mail` | 1 | **no** | 1 | **no** | 1.3 |

loose: 7 predictable TRIAGE labels.

strict: 7 predictable TRIAGE labels.
