# Parse report

Generated 2026-12-10 22:13 UTC by `scripts/parse_report.py` over 2549 issues (parse_version: {5: 2549}). Title + body only. Aggregates and normalized error strings only; no issue text.

## Coverage

| Field | Issues | % |
|---|---|---|
| ≥1 error string | 424 | 16.6% |
| Python traceback (signature) | 167 | 6.6% |
| PyMuPDF version | 1331 | 52.2% |
| MuPDF version | 225 | 8.8% |
| Python version | 1351 | 53.0% |
| OS | 1445 | 56.7% |
| ≥1 fenced code block | 1268 | 49.7% |
| Any attachment | 1027 | 40.3% |
| PDF link/attachment | 629 | 24.7% |
| Image/screenshot | 565 | 22.2% |
| Template detected | 1334 | 52.3% |

PyMuPDF version source: form: 736, text: 321, fitz.__doc__: 205, config: 59, version tuple: 8, VersionBind: 2
OS: Linux: 614, Windows: 483, MacOS: 323, Other: 25

### By year

| Year | Issues | Error | Traceback | PyMuPDF ver | Python ver | OS | Attachment | Template |
|---|---|---|---|---|---|---|---|---|
| 2013 | 2 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% |
| 2015 | 30 | 6.7% | 0.0% | 0.0% | 3.3% | 23.3% | 10.0% | 0.0% |
| 2016 | 40 | 12.5% | 7.5% | 12.5% | 17.5% | 40.0% | 15.0% | 0.0% |
| 2017 | 28 | 21.4% | 14.3% | 14.3% | 28.6% | 46.4% | 25.0% | 0.0% |
| 2018 | 92 | 18.5% | 5.4% | 6.5% | 20.7% | 23.9% | 19.6% | 0.0% |
| 2019 | 159 | 17.6% | 8.8% | 30.8% | 34.0% | 34.6% | 27.7% | 23.3% |
| 2020 | 324 | 11.4% | 4.9% | 28.1% | 31.8% | 34.3% | 31.8% | 26.5% |
| 2021 | 335 | 13.7% | 4.2% | 40.6% | 43.0% | 48.1% | 39.1% | 43.0% |
| 2022 | 258 | 21.3% | 7.8% | 52.7% | 51.6% | 58.1% | 41.9% | 50.8% |
| 2023 | 321 | 17.1% | 7.8% | 47.4% | 47.0% | 50.2% | 46.7% | 53.9% |
| 2024 | 538 | 16.5% | 7.2% | 79.4% | 78.4% | 79.4% | 53.3% | 82.7% |
| 2025 | 250 | 19.2% | 7.6% | 74.4% | 72.0% | 72.8% | 47.2% | 76.4% |
| 2026 | 172 | 20.9% | 4.7% | 80.8% | 75.0% | 81.4% | 30.2% | 73.8% |

## Template sections

Status of each section of the detected template: filled, placeholder (template text left in), empty (blank or `_No response_`), missing (heading deleted).

### `bug_report.yml@2023-12`: 740 issues; 31 (4.2%) have a required section not filled

| Section | Filled | Placeholder | Empty | Missing |
|---|---|---|---|---|
| `### Python version` | 98.2% | 0.0% | 1.1% | 0.7% |
| `### PyMuPDF version` | 99.6% | 0.0% | 0.1% | 0.3% |
| `### Operating system` | 98.4% | 0.0% | 0.9% | 0.7% |
| `### Description of the bug` | 98.8% | 0.0% | 0.1% | 1.1% |
| `### How to reproduce the bug` | 98.2% | 0.0% | 0.7% | 1.1% |

### `bug_report.md@2019-09`: 255 issues; 51 (20.0%) have a required section not filled

| Section | Filled | Placeholder | Empty | Missing |
|---|---|---|---|---|
| `## Screenshots (optional)` | 27.8% | 16.9% | 5.9% | 49.4% |
| `## To Reproduce (mandatory)` | 89.0% | 5.9% | 0.8% | 4.3% |
| `## Describe the bug (mandatory)` | 90.2% | 3.1% | 0.8% | 5.9% |
| `## Expected behavior (optional)` | 59.2% | 11.4% | 2.0% | 27.5% |
| `## Additional context (optional)` | 29.8% | 17.3% | 3.5% | 49.4% |
| `## Your configuration (mandatory)` | 91.8% | 5.5% | 0.0% | 2.7% |

### `bug_report.md@2022-10`: 142 issues; 33 (23.2%) have a required section not filled

| Section | Filled | Placeholder | Empty | Missing |
|---|---|---|---|---|
| `## Screenshots (optional)` | 23.2% | 17.6% | 5.6% | 53.5% |
| `## To Reproduce (mandatory)` | 90.8% | 5.6% | 0.0% | 3.5% |
| `## Describe the bug (mandatory)` | 90.1% | 5.6% | 0.0% | 4.2% |
| `## Expected behavior (optional)` | 55.6% | 12.0% | 0.7% | 31.7% |
| `## Additional context (optional)` | 25.4% | 16.2% | 4.2% | 54.2% |
| `## Your configuration (mandatory)` | 85.9% | 5.6% | 0.0% | 8.5% |

### `feature_request.md@2019-07`: 113 issues; 0 (0.0%) have a required section not filled

| Section | Filled | Placeholder | Empty | Missing |
|---|---|---|---|---|
| `**Additional context**` | 32.7% | 23.0% | 9.7% | 34.5% |
| `**Describe the solution you'd like**` | 87.6% | 9.7% | 1.8% | 0.9% |
| `**Describe alternatives you've considered**` | 51.3% | 20.4% | 5.3% | 23.0% |
| `**Is your feature request related to a problem? Please describe.**` | 90.3% | 8.0% | 0.0% | 1.8% |

### `bug_report.md@2019-07`: 70 issues; 0 (0.0%) have a required section not filled

| Section | Filled | Placeholder | Empty | Missing |
|---|---|---|---|---|
| `**Screenshots**` | 18.6% | 0.0% | 0.0% | 81.4% |
| `**To Reproduce**` | 94.3% | 1.4% | 0.0% | 4.3% |
| `**Describe the bug**` | 72.9% | 0.0% | 0.0% | 27.1% |
| `**Expected behavior**` | 62.9% | 0.0% | 0.0% | 37.1% |
| `**Additional context**` | 21.4% | 0.0% | 0.0% | 78.6% |
| `**Desktop (please complete the following information):**` | 0.0% | 0.0% | 0.0% | 100.0% |

### `bug_report.md@2019-07#3`: 14 issues; 3 (21.4%) have a required section not filled

| Section | Filled | Placeholder | Empty | Missing |
|---|---|---|---|---|
| `## Screenshots (optional)` | 28.6% | 21.4% | 7.1% | 42.9% |
| `## To Reproduce (mandatory)` | 92.9% | 7.1% | 0.0% | 0.0% |
| `## Describe the bug (mandatory)` | 85.7% | 7.1% | 0.0% | 7.1% |
| `## Expected behavior (optional)` | 50.0% | 14.3% | 0.0% | 35.7% |
| `## Additional context (optional)` | 21.4% | 35.7% | 0.0% | 42.9% |
| `## Your configuration (mandatory)` | 85.7% | 14.3% | 0.0% | 0.0% |

## Errors

310 distinct normalized primary errors over 424 issues; 32 occur in more than one issue.

Top exception types (all error lines): `Crash` 79, `MuPDFError` 77, `AttributeError` 68, `RuntimeError` 62, `ValueError` 44, `TypeError` 42, `ImportError` 30, `FzErrorFormat` 13, `NameError` 13, `ModuleNotFoundError` 12, `AssertionError` 12, `IndexError` 12

### Top 20 normalized primary errors

| # | Issues | Normalized error |
|---|---|---|
| 1 | 71 | `Crash: segmentation fault` |
| 2 | 7 | `IndexError: list index out of range` |
| 3 | 4 | `RuntimeError: invalid key in dict` |
| 4 | 4 | `CalledProcessError: command <file> returned non-zero exit status <n>` |
| 5 | 3 | `AssertionError: self.py_limited_api=true and py_gil_disabled=<n> are not supported together as of <n>-<n>-<n>, e.g. see pep <n> and pep <n>` |
| 6 | 3 | `ValueError: orphaned object: parent is none` |
| 7 | 3 | `ModuleNotFoundError: no module named fitz` |
| 8 | 3 | `FileDataError: cannot open broken document` |
| 9 | 2 | `RuntimeError: exception stack overflow` |
| 10 | 2 | `ImportError: <file>: undefined symbol: jpeg_resync_to_restart` |
| 11 | 2 | `AttributeError: module fitz has no attribute __version__` |
| 12 | 2 | `ValueError: min() iterable argument is empty` |
| 13 | 2 | `AttributeError: swigpyobject object has no attribute thisown` |
| 14 | 2 | `NameError: name unix_build_type is not defined. did you mean: unix_build_dir?` |
| 15 | 2 | `ModuleNotFoundError: no module named frontend` |
| 16 | 2 | `ImportError: no module named _fitz` |
| 17 | 2 | `MuPDFError: cannot recognize xref format` |
| 18 | 2 | `ValueError: bad number of positional parameters` |
| 19 | 2 | `RuntimeError: directory static/ does not exist` |
| 20 | 2 | `RuntimeError: unknown image file format` |

Traceback signatures: 130 distinct over 167 issues; 16 shared by ≥2 issues.

## Exact-error matching on the duplicate answer key

Known (duplicate, original) pairs where both are issues: **48**.

| Signal | Pairs | % of pairs |
|---|---|---|
| Both sides have an error string | 12 | 25.0% |
| **Identical normalized primary error** | 6 | 12.5% |
| ... excluding the generic `Crash: segmentation fault` | 0 | 0.0% |
| Any shared normalized error line | 7 | 14.6% |
| Identical traceback signature | 0 | 0.0% |

Precision side: for the pairs that match exactly, the duplicate's primary error is shared with a median of 70.0 other issues (max 70), i.e. how many candidates exact matching would return.
