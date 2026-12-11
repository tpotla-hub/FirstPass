"""Read-only GitHub fetcher with an on-disk JSON cache.

Only GET requests are ever made (GitHubClient exposes no other verb). Every
response is cached under data/raw/ so re-runs and interrupted runs resume
without re-downloading.

Cache layout (data/raw/):
  template_history/{commits,listings,blobs}/   issue templates at every commit that touched them
  <resource>/<run>/page-0001.json    list endpoints; run = "full" or "since-<ts>"
  timeline/<issue>.json              per-issue timeline, refetched when the issue's updated_at changes
  docs/<path>.json                   repo files (contents API)
Each file: {"url", "params", "fetched_at", "next", "data"}.
"""

from __future__ import annotations

import base64
import json
import math
import os
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from firstpass.config import PROJECT_ROOT

API = "https://api.github.com"
RAW_DIR = PROJECT_ROOT / "data" / "raw"
RETRY_STATUSES = {500, 502, 503, 504}
_LINK_NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_json_atomic(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False))
    os.replace(tmp, path)


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text())


@dataclass
class RateState:
    """Quota of the core REST bucket (the one we budget). Other buckets, such as
    search (30/min), are tracked in `other` with a small fixed reserve."""
    remaining: int | None = None
    reset: int | None = None
    calls: int = 0
    other: dict = field(default_factory=dict)  # bucket -> (remaining, reset)


class GitHubClient:
    """GET-only GitHub REST client with rate-limit handling and retries."""

    def __init__(self, token: str, *, reserve: int = 300, max_retries: int = 6, log=print):
        self._http = httpx.Client(
            base_url=API,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "firstpass-readonly-fetcher",
            },
            timeout=60,
        )
        self.reserve = reserve
        self.max_retries = max_retries
        self.rate = RateState()
        self.log = log

    def close(self) -> None:
        self._http.close()

    @staticmethod
    def _bucket(url: str) -> str:
        return "search" if url.startswith("/search") or "/search/" in url else "core"

    def _wait_for_quota(self, bucket: str) -> None:
        r = self.rate
        if bucket == "core":
            remaining, reset, reserve = r.remaining, r.reset, self.reserve
        else:
            remaining, reset = r.other.get(bucket, (None, None))
            reserve = 2
        if remaining is not None and reset is not None and remaining < reserve:
            wait = max(0, reset - time.time()) + 5
            self.log(f"  {bucket} rate limit: {remaining} left, sleeping {wait:.0f}s until reset")
            time.sleep(wait)
            if bucket == "core":
                r.remaining = None
            else:
                r.other.pop(bucket, None)

    def get(self, url: str, params: dict | None = None, headers: dict | None = None) -> httpx.Response | None:
        """GET with retries. Returns None on 404, the response on 200, and on 304 when conditional
        headers (If-None-Match / If-Modified-Since) were sent. Raises on other final errors."""
        bucket = self._bucket(url)
        for attempt in range(self.max_retries):
            self._wait_for_quota(bucket)
            try:
                resp = self._http.get(url, params=params, headers=headers)
            except httpx.TransportError as e:
                delay = min(2**attempt * 2, 120)
                self.log(f"  network error {type(e).__name__}, retry in {delay}s")
                time.sleep(delay)
                continue
            self.rate.calls += 1
            if "x-ratelimit-remaining" in resp.headers:
                rem = int(resp.headers["x-ratelimit-remaining"])
                rst = int(resp.headers["x-ratelimit-reset"])
                if resp.headers.get("x-ratelimit-resource", bucket) == "core":
                    self.rate.remaining, self.rate.reset = rem, rst
                else:
                    self.rate.other[resp.headers.get("x-ratelimit-resource", bucket)] = (rem, rst)
            if resp.status_code == 200 or (resp.status_code == 304 and headers):
                return resp
            if resp.status_code == 404:
                return None
            if resp.status_code in (403, 429):
                retry_after = resp.headers.get("retry-after")
                if retry_after:
                    delay = int(retry_after) + 1
                elif self.rate.remaining == 0 and self.rate.reset:
                    delay = max(0, self.rate.reset - time.time()) + 5
                elif "rate limit" in resp.text.lower():  # secondary rate limit, no header
                    delay = 60 * 2**attempt
                else:
                    resp.raise_for_status()
                self.log(f"  HTTP {resp.status_code} (rate limited), sleeping {delay:.0f}s")
                time.sleep(delay)
                continue
            if resp.status_code in RETRY_STATUSES:
                delay = min(2**attempt * 2, 120)
                self.log(f"  HTTP {resp.status_code}, retry in {delay}s")
                time.sleep(delay)
                continue
            resp.raise_for_status()
        raise RuntimeError(f"GET {url} failed after {self.max_retries} attempts")


def next_link(resp: httpx.Response) -> str | None:
    m = _LINK_NEXT.search(resp.headers.get("link", ""))
    return m.group(1) if m else None


def paginate_cached(
    client: GitHubClient, url: str, params: dict, cache_dir: Path, *, stop=None
) -> Iterator[list[dict]]:
    """Yield pages, reading from cache_dir when present, fetching otherwise.

    Resumable: each page file records the next URL, so an interrupted run
    continues from the last page it saved. `stop(page_items)` may return True
    to end pagination early (used for incremental PR fetches).
    """
    page_no, cur_url, cur_params = 1, url, params
    while cur_url:
        path = cache_dir / f"page-{page_no:04d}.json"
        if path.exists():
            cached = _read_json(path)
        else:
            resp = client.get(cur_url, params=cur_params)
            data = resp.json() if resp is not None else []
            cached = {
                "url": cur_url,
                "params": cur_params,
                "fetched_at": now_iso(),
                "next": next_link(resp) if resp is not None else None,
                "data": data,
            }
            _write_json_atomic(path, cached)
        yield cached["data"]
        if stop and stop(cached["data"]):
            break
        cur_url, cur_params = cached["next"], None  # next URL already carries the query
        page_no += 1


def run_key(since: str | None) -> str:
    return "full" if since is None else "since-" + since.replace(":", "")


def iter_cached_pages(resource: str, raw_dir: Path = RAW_DIR) -> Iterator[list[dict]]:
    """All cached pages of a list resource: the full run first, then since-runs oldest first."""
    base = raw_dir / resource
    if not base.exists():
        return
    runs = sorted(p for p in base.iterdir() if p.is_dir())
    runs.sort(key=lambda p: (p.name != "full", p.name))
    for run in runs:
        for page in sorted(run.glob("page-*.json")):
            yield _read_json(page)["data"]


class Fetcher:
    def __init__(self, client: GitHubClient, repo: str, raw_dir: Path = RAW_DIR, log=print):
        self.c, self.repo, self.raw, self.log = client, repo, raw_dir, log

    # ---- estimate -------------------------------------------------------
    def search_count(self, q: str) -> int:
        resp = self.c.get("/search/issues", params={"q": f"repo:{self.repo} {q}", "per_page": 1})
        return resp.json()["total_count"] if resp is not None else 0

    def rough_estimate(self) -> dict[str, int]:
        n_issues = self.search_count("type:issue")
        n_prs = self.search_count("type:pr")
        est = {
            "issues+PRs list": math.ceil((n_issues + n_prs) / 100),
            "pulls list": math.ceil(n_prs / 100),
            "comments (guess ~4/issue)": math.ceil((n_issues + n_prs) * 4 / 100),
            "timelines (1+/issue)": n_issues,
            "labels/releases/docs": 15,
        }
        est["_issues"], est["_prs"] = n_issues, n_prs
        return est

    # ---- list resources -------------------------------------------------
    def fetch_issues(self, since: str | None) -> list[dict]:
        params = {"state": "all", "per_page": 100, "sort": "created", "direction": "asc"}
        if since:
            params |= {"since": since, "sort": "updated"}
        out: list[dict] = []
        for page in paginate_cached(self.c, f"/repos/{self.repo}/issues", params,
                                    self.raw / "issues" / run_key(since)):
            out.extend(page)
        return out

    def fetch_pulls(self, since: str | None) -> None:
        params = {"state": "all", "per_page": 100, "sort": "created", "direction": "asc"}
        stop = None
        if since:
            # /pulls has no `since`: walk newest-updated first, stop once past the cutoff.
            params |= {"sort": "updated", "direction": "desc"}
            stop = lambda items: bool(items) and items[-1]["updated_at"] < since  # noqa: E731
        for _ in paginate_cached(self.c, f"/repos/{self.repo}/pulls", params,
                                 self.raw / "pulls" / run_key(since), stop=stop):
            pass

    def fetch_comments(self, since: str | None) -> None:
        params = {"per_page": 100, "sort": "created", "direction": "asc"}
        if since:
            params["since"] = since
        n = 0
        for page in paginate_cached(self.c, f"/repos/{self.repo}/issues/comments", params,
                                    self.raw / "comments" / run_key(since)):
            n += len(page)
            if n % 5000 < 100:
                self.log(f"  comments: {n} so far (api calls this run: {self.c.rate.calls})")

    def fetch_simple(self, resource: str, since: str | None) -> None:
        for _ in paginate_cached(self.c, f"/repos/{self.repo}/{resource}", {"per_page": 100},
                                 self.raw / resource / run_key(since)):
            pass

    # ---- timelines ------------------------------------------------------
    def timeline_path(self, number: int) -> Path:
        return self.raw / "timeline" / f"{number}.json"

    def timeline_is_fresh(self, issue: dict) -> bool:
        p = self.timeline_path(issue["number"])
        return p.exists() and _read_json(p)["issue_updated_at"] >= issue["updated_at"]

    def fetch_timeline(self, issue: dict) -> None:
        number = issue["number"]
        url: str | None = f"/repos/{self.repo}/issues/{number}/timeline"
        params: dict | None = {"per_page": 100}
        events: list[dict] = []
        while url:
            resp = self.c.get(url, params=params)
            if resp is None:
                break
            events.extend(resp.json())
            url, params = next_link(resp), None
        _write_json_atomic(self.timeline_path(number), {
            "issue_number": number,
            "issue_updated_at": issue["updated_at"],
            "fetched_at": now_iso(),
            "data": events,
        })

    # ---- docs -----------------------------------------------------------
    def list_dir(self, path: str) -> list[dict]:
        resp = self.c.get(f"/repos/{self.repo}/contents/{path}")
        data = resp.json() if resp is not None else []
        return data if isinstance(data, list) else []

    def fetch_docs(self) -> list[str]:
        wanted: list[str] = []
        for entry in self.list_dir(""):
            name = entry["name"].lower()
            if entry["type"] == "file" and (name.startswith(("readme", "contributing"))
                                            or name in ("changes.txt", "faq.md", "faq.rst")):
                wanted.append(entry["path"])
        for sub in (".github", ".github/ISSUE_TEMPLATE", "docs", "docs/faq"):
            for entry in self.list_dir(sub):
                name = entry["name"].lower()
                if entry["type"] != "file":
                    continue
                if (sub == ".github/ISSUE_TEMPLATE" or "faq" in sub or "faq" in name
                        or name.startswith("contributing") or "common-issues" in name):
                    wanted.append(entry["path"])
        for path in wanted:
            resp = self.c.get(f"/repos/{self.repo}/contents/{path}")
            if resp is None:
                continue
            j = resp.json()
            content = base64.b64decode(j.get("content", "")).decode("utf-8", errors="replace")
            _write_json_atomic(self.raw / "docs" / (path.replace("/", "__") + ".json"), {
                "path": path, "sha": j.get("sha"), "fetched_at": now_iso(), "content": content,
            })
        return wanted


    # ---- issue template history --------------------------------------------
    def fetch_template_history(self, folder: str = ".github/ISSUE_TEMPLATE") -> int:
        """Every distinct version of every issue template, from git history.

        Lists the commits touching `folder`, reads the folder at each commit and
        downloads each file blob once (deduplicated by blob sha). Cached in
        data/raw/template_history/, so a re-run only lists commits.
        """
        out_dir = self.raw / "template_history"
        commits: list[dict] = []
        for page in paginate_cached(self.c, f"/repos/{self.repo}/commits",
                                    {"path": folder, "per_page": 100},
                                    out_dir / "commits" / now_iso()[:10]):
            commits.extend(page)
        n_new = 0
        for cm in commits:
            sha, date = cm["sha"], cm["commit"]["committer"]["date"]
            listing_path = out_dir / "listings" / f"{sha}.json"
            if listing_path.exists():
                listing = _read_json(listing_path)["data"]
            else:
                resp = self.c.get(f"/repos/{self.repo}/contents/{folder}", params={"ref": sha})
                listing = resp.json() if resp is not None else []
                listing = listing if isinstance(listing, list) else []
                _write_json_atomic(listing_path, {"commit": sha, "date": date, "data": listing})
            for entry in listing:
                if entry.get("type") != "file":
                    continue
                blob_path = out_dir / "blobs" / f"{entry['sha']}.json"
                if blob_path.exists():
                    continue
                resp = self.c.get(f"/repos/{self.repo}/git/blobs/{entry['sha']}")
                if resp is None:
                    continue
                content = base64.b64decode(resp.json().get("content", "")).decode("utf-8", "replace")
                _write_json_atomic(blob_path, {"sha": entry["sha"], "path": entry["path"],
                                               "content": content})
                n_new += 1
        return n_new
