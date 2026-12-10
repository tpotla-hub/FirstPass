"""Plain-code derivations: duplicates, fixing PRs, fixing releases, maintainers.

Pure functions over lists of dicts (shaped like the DB rows), so they are unit
testable without a database. firstpass.load wires them to Postgres.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime, timedelta

MAINTAINER_ASSOC = {"OWNER", "MEMBER", "COLLABORATOR"}


# --------------------------------------------------------------------------
# Text extraction
# --------------------------------------------------------------------------

def _ref(repo: str, capture: bool = True) -> str:
    owner, name = (re.escape(p) for p in repo.split("/"))
    num = r"(\d+)" if capture else r"\d+"
    return rf"(?:#|https?://github\.com/{owner}/{name}/issues/){num}\b"


def strip_quotes_and_code(text: str | None) -> str:
    """Drop fenced code blocks and '>' quoted lines: a quoted 'duplicate of #1'
    is someone else's words, and code can contain anything."""
    if not text:
        return ""
    text = re.sub(r"```.*?(?:```|\Z)", " ", text, flags=re.S)
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(">"))


_NEGATION = re.compile(r"\b(?:not|isn'?t|no|never|n't)\b[\w\s]{0,12}$", re.I)


def extract_duplicate_refs(text: str | None, repo: str) -> list[int]:
    """Issue numbers named as the original in 'duplicate of #N'-style text.

    Matches: 'Duplicate of #12', 'duplicates #12', 'dup of #12', 'dupe: #12',
    'duplicate of issue #12', 'closing as a duplicate of https://github.com/o/r/issues/12'.
    Skips negations ('not a duplicate of #12'), quoted lines and code blocks.
    """
    clean = strip_quotes_and_code(text)
    pat = re.compile(
        r"\b(?:duplicate[sd]?|dupe|dup)\b(?:\s+(?:of|to|with))?(?:\s+(?:issue|the\s+issue))?\s*:?\s*"
        + _ref(repo), re.I)
    out: list[int] = []
    for m in pat.finditer(clean):
        if _NEGATION.search(clean[max(0, m.start() - 25):m.start()]):
            continue
        n = int(m.group(1))
        if n not in out:
            out.append(n)
    return out


def extract_issue_mentions(text: str | None, repo: str) -> list[int]:
    """Every '#N' or this-repo issue URL, in order, outside quotes and code blocks."""
    clean = strip_quotes_and_code(text)
    owner, name = (re.escape(p) for p in repo.split("/"))
    pat = re.compile(rf"(?<![\w/&])#(\d+)\b|https?://github\.com/{owner}/{name}/issues/(\d+)\b", re.I)
    return list(dict.fromkeys(int(m.group(1) or m.group(2)) for m in pat.finditer(clean)))


LABEL_TARGET_WINDOW = timedelta(days=7)


def resolve_label_target(issue: dict, anchor: datetime | None, comments: list[dict],
                         maintainers: dict[str, str], issue_nos: set[int],
                         repo: str) -> tuple[int | None, str | None]:
    """Find the original for an issue labeled 'duplicate' with no named target.

    Looks at maintainer comments on the issue within LABEL_TARGET_WINDOW of the
    label time (anchor; falls back to any time when the anchor is unknown) and
    takes the '#N' mentions that are other issues in this repo. Preference:
    an explicit 'duplicate of #N' > closest comment in time > earliest mention,
    and an older issue over a newer one within a comment.
    Returns (issue_number, 'comment:<id>') or (None, None).
    """
    me = issue["number"]
    cands = []
    for c in comments:
        who = c.get("author")
        if not (c.get("author_association") in MAINTAINER_ASSOC or who in maintainers):
            continue
        dist = abs(c["created_at"] - anchor) if anchor else timedelta(0)
        if anchor and dist > LABEL_TARGET_WINDOW:
            continue
        explicit = [n for n in extract_duplicate_refs(c.get("body"), repo) if n != me]
        mentions = [n for n in extract_issue_mentions(c.get("body"), repo)
                    if n != me and n in issue_nos]
        if not (explicit or mentions):
            continue
        pick = explicit[0] if explicit else (next((n for n in mentions if n < me), mentions[0]))
        cands.append((not explicit, dist, c["created_at"], pick, c["id"]))
    if not cands:
        return None, None
    _, _, _, pick, cid = min(cands)
    return pick, f"comment:{cid}"


def extract_fix_refs(text: str | None, repo: str) -> list[int]:
    """Issue numbers after GitHub-style closing keywords: fix/fixes/fixed,
    close/closes/closed, resolve/resolves/resolved (+ optional 'for'/'issue'),
    including lists like 'fixes #1, #2 and #3'."""
    clean = strip_quotes_and_code(text)
    head = re.compile(
        r"\b(?:fix(?:e[sd])?|close[sd]?|resolve[sd]?)\b(?:\s+for)?\s*:?\s*(?:issues?\s+)?" + _ref(repo),
        re.I)
    tail = re.compile(r"\s*(?:,|\band\b|&|\+)\s*(?:issue\s+)?" + _ref(repo), re.I)
    out: list[int] = []
    for m in head.finditer(clean):
        nums = [int(m.group(1))]
        pos = m.end()
        while (t := tail.match(clean, pos)):
            nums.append(int(t.group(1)))
            pos = t.end()
        for n in nums:
            if n not in out:
                out.append(n)
    return out


def _changelog_refs(line: str, repo: str) -> list[int]:
    """Issue numbers on one changelog line. RST links to /issues/N count; links
    to /discussions/N do not (even though their text looks like '#N')."""
    owner, name = (re.escape(p) for p in repo.split("/"))
    out: list[int] = []
    issue_url = re.compile(rf"github\.com/{owner}/{name}/issues/(\d+)", re.I)

    def take_link(m: re.Match) -> str:
        for n in issue_url.findall(m.group(0)):
            out.append(int(n))
        return " "

    rest = re.sub(r"`[^`]*<[^>]*>`_*", take_link, line)  # rst links: consume entirely
    out += [int(n) for n in issue_url.findall(rest)]
    out += [int(n) for n in re.findall(r"(?<![\w/])#(\d+)\b", rest)]
    return list(dict.fromkeys(out))


_SUBHEADER = re.compile(r"^\s*([A-Za-z][A-Za-z ]{2,40}):\s*$")


def extract_release_fixed(body: str | None, repo: str) -> list[int]:
    """Issues listed as fixed in a release body / changelog section: lines
    containing 'Fixed', or any line under a 'Fixed issues:' sub-heading."""
    out: list[int] = []
    sub = ""
    for line in (body or "").splitlines():
        if (h := _SUBHEADER.match(line)):
            sub = h.group(1).lower()
            continue
        if "fix" in sub or re.search(r"\bfixed\b", line, re.I):
            out += _changelog_refs(line, repo)
    return list(dict.fromkeys(out))


_VERSION_HDR = re.compile(
    r"^\s*\*\*Changes in (?:[Vv]ersions?\s+(?P<ver>[0-9][\w.]*)|(?P<next>next) version)\*\*"
    r"(?:\s*\((?P<date>\d{4}-\d{2}-\d{2})\))?")


def parse_changes_txt(text: str, repo: str) -> list[dict]:
    """Split changes.txt into version sections -> [{version, date, fixed:[issue numbers]}].
    The unreleased section gets version 'next'."""
    sections: list[dict] = []
    cur: dict | None = None
    buf: list[str] = []

    def flush():
        if cur is not None:
            cur["fixed"] = extract_release_fixed("\n".join(buf), repo)
            sections.append(cur)

    for line in text.splitlines():
        if (m := _VERSION_HDR.match(line)):
            flush()
            cur = {"version": "next" if m.group("next") else m.group("ver"),
                   "date": m.group("date")}
            buf = []
        elif cur is not None:
            buf.append(line)
    flush()
    return sections


# --------------------------------------------------------------------------
# Maintainers
# --------------------------------------------------------------------------

def is_bot(login: str | None) -> bool:
    return bool(login) and login.endswith("[bot]")


def compute_maintainers(issues: list[dict], comments: list[dict],
                        label_events: list[dict], timeline_events: list[dict]) -> dict[str, str]:
    """login -> reason. A maintainer either has an OWNER/MEMBER/COLLABORATOR
    association, or has labeled/closed an issue they did not open (needs
    triage rights). The second rule catches org members whose membership is
    private and who therefore show up as CONTRIBUTOR."""
    out: dict[str, str] = {}
    for row in issues + comments:
        login = row.get("author")
        if login and not is_bot(login) and row.get("author_association") in MAINTAINER_ASSOC:
            out.setdefault(login, f"association:{row['author_association']}")
    author_of = {i["number"]: i.get("author") for i in issues}
    for ev in label_events:
        a = ev.get("actor")
        if a and not is_bot(a) and ev["action"] == "labeled" and a != author_of.get(ev["issue_number"]):
            out.setdefault(a, "labeled_others_issue")
    for ev in timeline_events:
        a = ev.get("actor")
        if (a and not is_bot(a) and ev["event"] == "closed"
                and a != author_of.get(ev["issue_number"])):
            out.setdefault(a, "closed_others_issue")
    return out


# --------------------------------------------------------------------------
# Duplicates
# --------------------------------------------------------------------------

def derive_duplicate_links(issues: list[dict], comments: list[dict], timeline_events: list[dict],
                           label_events: list[dict], maintainers: dict[str, str],
                           repo: str) -> list[dict]:
    """One row per duplicate signal. Sources:
      state_reason         issue closed with state_reason=duplicate (no target)
      marked_as_duplicate  timeline event; target resolved from the same actor's
                           'Duplicate of #N' comment within 5 minutes, if any
      comment              'duplicate of #N' text by a maintainer or the issue author
      label                a label containing 'duplicate' was applied (labeled event,
                           or the current label when no event exists); original
                           resolved via resolve_label_target(), else NULL
    target_evidence says where duplicate_of came from.
    """
    rows: list[dict] = []
    issue_by_no = {i["number"]: i for i in issues}

    comment_refs: dict[int, list[tuple[dict, list[int]]]] = defaultdict(list)
    for c in comments:
        refs = [n for n in extract_duplicate_refs(c.get("body"), repo) if n != c["issue_number"]]
        if refs:
            comment_refs[c["issue_number"]].append((c, refs))

    # state_reason
    closed_dup = {ev["issue_number"]: ev for ev in timeline_events
                  if ev["event"] == "closed" and ev.get("state_reason") == "duplicate"}
    for i in issues:
        if i.get("state_reason") == "duplicate":
            ev = closed_dup.get(i["number"], {})
            rows.append(dict(issue_number=i["number"], duplicate_of=None, source="state_reason",
                             evidence=f"issue:{i['number']}", target_evidence=None,
                             actor=ev.get("actor"),
                             actor_association=None,
                             created_at=ev.get("created_at") or i.get("closed_at")))

    # marked_as_duplicate
    for ev in timeline_events:
        if ev["event"] != "marked_as_duplicate":
            continue
        target, via = None, None
        t = ev.get("created_at")
        for c, refs in comment_refs.get(ev["issue_number"], []):
            same_actor = ev.get("actor") is None or c.get("author") == ev.get("actor")
            if same_actor and t and abs(c["created_at"] - t) <= timedelta(minutes=5):
                target, via = refs[0], f"comment:{c['id']}"
                break
        rows.append(dict(issue_number=ev["issue_number"], duplicate_of=target,
                         source="marked_as_duplicate", evidence=f"event:{ev['id']}",
                         target_evidence=via,
                         actor=ev.get("actor"), actor_association=None, created_at=t))

    # comment text
    for number, items in comment_refs.items():
        author = issue_by_no.get(number, {}).get("author")
        for c, refs in items:
            who = c.get("author")
            if not (c.get("author_association") in MAINTAINER_ASSOC or who in maintainers
                    or (who and who == author)):
                continue
            for n in refs:
                rows.append(dict(issue_number=number, duplicate_of=n, source="comment",
                                 evidence=f"comment:{c['id']}:{n}",
                                 target_evidence=f"comment:{c['id']}", actor=who,
                                 actor_association=c.get("author_association"),
                                 created_at=c["created_at"]))

    # label: labeled events, plus current labels with no event; resolve the
    # original from nearby maintainer comments when possible.
    issue_nos = set(issue_by_no)
    comments_by_issue: dict[int, list[dict]] = defaultdict(list)
    for c in comments:
        comments_by_issue[c["issue_number"]].append(c)

    def label_row(number, evidence, actor, at, anchor):
        issue = issue_by_no.get(number, {"number": number})
        target, via = resolve_label_target(issue, anchor, comments_by_issue.get(number, []),
                                           maintainers, issue_nos, repo)
        rows.append(dict(issue_number=number, duplicate_of=target, source="label",
                         evidence=evidence, target_evidence=via, actor=actor,
                         actor_association=None, created_at=at))

    labeled = set()
    for ev in label_events:
        if ev["action"] == "labeled" and "duplicate" in ev["label"].lower():
            labeled.add(ev["issue_number"])
            label_row(ev["issue_number"], f"event:{ev['id']}", ev.get("actor"),
                      ev["created_at"], ev["created_at"])
    for i in issues:  # current label without a timeline event (event history incomplete)
        if i["number"] not in labeled and any("duplicate" in l.lower() for l in i.get("labels", [])):
            label_row(i["number"], "current_label", None, None, i.get("closed_at"))
    return rows


# --------------------------------------------------------------------------
# Fixing PRs and releases
# --------------------------------------------------------------------------

def derive_issue_fixes(issues: list[dict], prs: list[dict], timeline_events: list[dict],
                       repo: str) -> list[dict]:
    """Merged PRs that fix an issue. Sources:
      closing_reference  the issue's 'closed' event carries the PR's merge commit
      pr_body            closing keyword + #N in a merged PR's title or body
      cross_reference    a merged PR in this repo referenced the issue (weak signal)
    """
    issue_nos = {i["number"] for i in issues}
    merged = {p["number"]: p for p in prs if p.get("merged_at")}
    by_sha = {p["merge_commit_sha"]: p for p in merged.values() if p.get("merge_commit_sha")}
    rows: dict[tuple, dict] = {}

    def add(issue, pr, source, at):
        rows.setdefault((issue, pr, source), dict(issue_number=issue, pr_number=pr,
                                                  source=source, created_at=at))

    for ev in timeline_events:
        if ev["issue_number"] not in issue_nos:
            continue
        if ev["event"] == "closed" and ev.get("commit_id") in by_sha:
            add(ev["issue_number"], by_sha[ev["commit_id"]]["number"], "closing_reference",
                ev.get("created_at"))
        elif (ev["event"] == "cross-referenced" and ev.get("source_is_pr")
              and (ev.get("source_repo") or "").lower() == repo.lower()
              and ev.get("source_number") in merged):
            add(ev["issue_number"], ev["source_number"], "cross_reference", ev.get("created_at"))

    for p in merged.values():
        text = f"{p.get('title') or ''}\n{p.get('body') or ''}"
        for n in extract_fix_refs(text, repo):
            if n in issue_nos:
                add(n, p["number"], "pr_body", p.get("created_at"))
    return list(rows.values())


def _release_tag_for_version(version: str, tags: set[str]) -> str | None:
    for cand in (version, f"v{version}"):
        if cand in tags:
            return cand
    return None


def derive_issue_releases(issues: list[dict], prs: list[dict], fixes: list[dict],
                          releases: list[dict], changes_sections: list[dict],
                          repo: str) -> list[dict]:
    """Release that shipped each fix. Sources:
      release_notes  issue listed as fixed in a GitHub release body
      changes_txt    issue listed as fixed in changes.txt (version 'next' = unreleased)
      pr_merge       first published, non-prerelease release after the fixing PR merged
    """
    issue_nos = {i["number"] for i in issues}
    rows: dict[tuple, dict] = {}

    def add(issue, tag, source, at):
        if issue in issue_nos:
            rows.setdefault((issue, tag, source), dict(issue_number=issue, release_tag=tag,
                                                       source=source, released_at=at))

    published = [r for r in releases if r.get("published_at") and not r.get("draft")]
    for r in published:
        for n in extract_release_fixed(r.get("body"), repo):
            add(n, r["tag"], "release_notes", r["published_at"])

    by_tag = {r["tag"]: r for r in published}
    for sec in changes_sections:
        if sec["version"] == "next":
            tag, at = "next", None
        else:
            tag = _release_tag_for_version(sec["version"], set(by_tag)) or sec["version"]
            at = by_tag[tag]["published_at"] if tag in by_tag else (
                datetime.fromisoformat(sec["date"] + "T00:00:00+00:00") if sec.get("date") else None)
        for n in sec["fixed"]:
            add(n, tag, "changes_txt", at)

    stable = sorted((r for r in published if not r.get("prerelease")), key=lambda r: r["published_at"])
    times = [r["published_at"] for r in stable]
    merged_at = {p["number"]: p["merged_at"] for p in prs if p.get("merged_at")}
    first_merge: dict[int, datetime] = {}
    for f in fixes:
        m = merged_at.get(f["pr_number"])
        if m and (f["issue_number"] not in first_merge or m < first_merge[f["issue_number"]]):
            first_merge[f["issue_number"]] = m
    for issue, m in first_merge.items():
        k = bisect_right(times, m)
        if k < len(stable):
            add(issue, stable[k]["tag"], "pr_merge", stable[k]["published_at"])
    return list(rows.values())
