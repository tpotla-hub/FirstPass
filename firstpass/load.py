"""Load the raw JSON cache into Postgres and run the derivations.

The cache (data/raw/) is the source of truth: each load rebuilds all tables
in one transaction, so a load is idempotent and always reflects the cache.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import psycopg

from firstpass import derive
from firstpass.github_fetch import RAW_DIR, iter_cached_pages

# Timeline events stored elsewhere or not needed.
_SKIP_EVENTS = {"commented", "committed", "reviewed", "line-commented", "commit-commented",
                "labeled", "unlabeled", "subscribed", "mentioned"}


def ts(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def clean(s: str | None) -> str | None:
    return s.replace("\x00", "") if s is not None else None  # Postgres text rejects NUL


def login(user: dict | None) -> str | None:
    return user.get("login") if user else None


def latest_by(items, key: str):
    """Deduplicate API objects across cache runs, keeping the newest updated_at."""
    out: dict = {}
    for it in items:
        k = it[key]
        if k not in out or (it.get("updated_at") or "") >= (out[k].get("updated_at") or ""):
            out[k] = it
    return out


def read_cache(raw: Path, repo: str) -> dict:
    all_items = latest_by((it for page in iter_cached_pages("issues", raw) for it in page), "number")
    issues = [
        dict(number=i["number"], title=clean(i["title"]), body=clean(i.get("body")),
             state=i["state"], state_reason=i.get("state_reason"), author=login(i.get("user")),
             author_association=i.get("author_association"), created_at=ts(i["created_at"]),
             updated_at=ts(i["updated_at"]), closed_at=ts(i.get("closed_at")),
             comment_count=i.get("comments", 0), labels=[l["name"] for l in i.get("labels", [])])
        for i in all_items.values() if "pull_request" not in i
    ]
    issue_nos = {i["number"] for i in issues}

    pulls = latest_by((p for page in iter_cached_pages("pulls", raw) for p in page), "number")
    # PRs seen only in the issues list (should be rare) still get a row.
    for it in all_items.values():
        if "pull_request" in it and it["number"] not in pulls:
            pulls[it["number"]] = it | {"merged_at": it["pull_request"].get("merged_at")}
    prs = [
        dict(number=p["number"], title=clean(p["title"]), body=clean(p.get("body")),
             state=p["state"], author=login(p.get("user")), created_at=ts(p["created_at"]),
             updated_at=ts(p["updated_at"]), closed_at=ts(p.get("closed_at")),
             merged_at=ts(p.get("merged_at")), merge_commit_sha=p.get("merge_commit_sha"))
        for p in pulls.values()
    ]

    comments = []
    for c in latest_by((c for page in iter_cached_pages("comments", raw) for c in page), "id").values():
        n = int(c["issue_url"].rsplit("/", 1)[1])
        if n in issue_nos:
            comments.append(dict(id=c["id"], issue_number=n, author=login(c.get("user")),
                                 author_association=c.get("author_association"),
                                 body=clean(c.get("body")), created_at=ts(c["created_at"]),
                                 updated_at=ts(c.get("updated_at"))))

    labels = {l["name"]: dict(name=l["name"], description=clean(l.get("description")),
                              color=l.get("color"))
              for page in iter_cached_pages("labels", raw) for l in page}

    releases = [
        dict(tag=r["tag_name"], name=clean(r.get("name")), published_at=ts(r.get("published_at")),
             body=clean(r.get("body")), prerelease=bool(r.get("prerelease")),
             draft=bool(r.get("draft")))
        for r in latest_by(({**r, "updated_at": r.get("published_at")}
                            for page in iter_cached_pages("releases", raw) for r in page),
                           "tag_name").values()
    ]

    label_events, timeline_events = [], []
    for path in sorted((raw / "timeline").glob("*.json")) if (raw / "timeline").exists() else []:
        tl = json.loads(path.read_text())
        n = tl["issue_number"]
        if n not in issue_nos:
            continue
        for k, ev in enumerate(tl["data"]):
            kind = ev.get("event")
            if kind in ("labeled", "unlabeled"):
                label_events.append(dict(id=ev["id"], issue_number=n, label=ev["label"]["name"],
                                         action=kind, actor=login(ev.get("actor")),
                                         created_at=ts(ev["created_at"])))
                continue
            if kind in _SKIP_EVENTS or kind is None:
                continue
            src = (ev.get("source") or {}).get("issue") or {}
            created = ev.get("created_at") or ev.get("submitted_at")
            eid = ev.get("id") or ev.get("node_id") or f"{n}:{kind}:{created}:{k}"
            timeline_events.append(dict(
                id=str(eid), issue_number=n, event=kind, actor=login(ev.get("actor")),
                created_at=ts(created), commit_id=ev.get("commit_id"),
                state_reason=ev.get("state_reason"),
                source_repo=(src.get("repository") or {}).get("full_name"),
                source_number=src.get("number"),
                source_is_pr=("pull_request" in src) if src else None))

    docs = []
    for path in sorted((raw / "docs").glob("*.json")) if (raw / "docs").exists() else []:
        d = json.loads(path.read_text())
        docs.append(dict(path=d["path"], content=clean(d["content"]), sha=d.get("sha"),
                         fetched_at=ts(d["fetched_at"])))

    templates = read_template_history(raw)
    return dict(issues=issues, prs=prs, comments=comments, labels=list(labels.values()),
                releases=releases, label_events=label_events, timeline_events=timeline_events,
                docs=docs, templates=templates)


def read_template_history(raw: Path) -> list[dict]:
    base = raw / "template_history"
    if not (base / "listings").exists():
        return []
    seen: dict[str, dict] = {}
    for lp in (base / "listings").glob("*.json"):
        listing = json.loads(lp.read_text())
        when = ts(listing["date"])
        for entry in listing["data"]:
            bp = base / "blobs" / f"{entry.get('sha')}.json"
            if entry.get("type") != "file" or not bp.exists():
                continue
            row = seen.setdefault(entry["sha"], dict(
                blob_sha=entry["sha"], name=entry["name"],
                content=clean(json.loads(bp.read_text())["content"]),
                first_seen_at=when, last_seen_at=when))
            row["first_seen_at"] = min(row["first_seen_at"], when)
            row["last_seen_at"] = max(row["last_seen_at"], when)
    return list(seen.values())


def _insert(cur: psycopg.Cursor, table: str, rows: list[dict], cols: list[str]) -> None:
    if not rows:
        return
    sql = f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})"
    cur.executemany(sql, [tuple(r[c] for c in cols) for r in rows])


def load_and_derive(conn: psycopg.Connection, repo: str, raw: Path = RAW_DIR) -> dict[str, int]:
    d = read_cache(raw, repo)

    maintainers = derive.compute_maintainers(d["issues"], d["comments"], d["label_events"],
                                             d["timeline_events"])
    dups = derive.derive_duplicate_links(d["issues"], d["comments"], d["timeline_events"],
                                         d["label_events"], maintainers, repo)
    fixes = derive.derive_issue_fixes(d["issues"], d["prs"], d["timeline_events"], repo)
    changes = next((doc["content"] for doc in d["docs"] if doc["path"] == "changes.txt"), "")
    sections = derive.parse_changes_txt(changes, repo)
    rels = derive.derive_issue_releases(d["issues"], d["prs"], fixes, d["releases"], sections, repo)

    issue_labels = [dict(issue_number=i["number"], label=l) for i in d["issues"]
                    for l in dict.fromkeys(i["labels"])]

    with conn.transaction(), conn.cursor() as cur:
        cur.execute("TRUNCATE issues, pull_requests, comments, labels, issue_labels, label_events, "
                    "timeline_events, duplicate_links, issue_fixes, releases, issue_releases, "
                    "maintainers, repo_docs, issue_templates CASCADE")  # CASCADE also empties label_truth, parsed_issues: rebuild them after a load
        _insert(cur, "issues", d["issues"],
                ["number", "title", "body", "state", "state_reason", "author", "author_association",
                 "created_at", "updated_at", "closed_at", "comment_count"])
        _insert(cur, "pull_requests", d["prs"],
                ["number", "title", "body", "state", "author", "created_at", "updated_at",
                 "closed_at", "merged_at", "merge_commit_sha"])
        _insert(cur, "comments", d["comments"],
                ["id", "issue_number", "author", "author_association", "body", "created_at",
                 "updated_at"])
        _insert(cur, "labels", d["labels"], ["name", "description", "color"])
        _insert(cur, "issue_labels", issue_labels, ["issue_number", "label"])
        _insert(cur, "label_events", d["label_events"],
                ["id", "issue_number", "label", "action", "actor", "created_at"])
        _insert(cur, "timeline_events", d["timeline_events"],
                ["id", "issue_number", "event", "actor", "created_at", "commit_id", "state_reason",
                 "source_repo", "source_number", "source_is_pr"])
        _insert(cur, "releases", d["releases"],
                ["tag", "name", "published_at", "body", "prerelease", "draft"])
        _insert(cur, "repo_docs", d["docs"], ["path", "content", "sha", "fetched_at"])
        _insert(cur, "issue_templates", d["templates"],
                ["blob_sha", "name", "content", "first_seen_at", "last_seen_at"])
        _insert(cur, "maintainers", [dict(login=k, reason=v) for k, v in maintainers.items()],
                ["login", "reason"])
        _insert(cur, "duplicate_links", dups,
                ["issue_number", "duplicate_of", "source", "evidence", "target_evidence", "actor",
                 "actor_association", "created_at"])
        _insert(cur, "issue_fixes", fixes, ["issue_number", "pr_number", "source", "created_at"])
        _insert(cur, "issue_releases", rels,
                ["issue_number", "release_tag", "source", "released_at"])

    return {"issues": len(d["issues"]), "pull_requests": len(d["prs"]),
            "comments": len(d["comments"]), "labels": len(d["labels"]),
            "label_events": len(d["label_events"]), "timeline_events": len(d["timeline_events"]),
            "releases": len(d["releases"]), "repo_docs": len(d["docs"]),
            "issue_templates": len(d["templates"]),
            "maintainers": len(maintainers), "duplicate_links": len(dups),
            "issue_fixes": len(fixes), "issue_releases": len(rels)}
