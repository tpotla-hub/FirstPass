"""The client is GET-only and tracks rate-limit buckets separately (no network)."""

import httpx

from firstpass.github_fetch import GitHubClient, next_link


def _client(handler):
    c = GitHubClient("fake", reserve=300, log=lambda *_: None)
    c._http = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))
    return c


def test_only_get_requests_and_bucket_tracking():
    methods = []

    def handler(req):
        methods.append(req.method)
        res = "search" if req.url.path.startswith("/search") else "core"
        return httpx.Response(200, json={}, headers={
            "x-ratelimit-remaining": "1" if res == "search" else "4000",
            "x-ratelimit-reset": "0", "x-ratelimit-resource": res})

    c = _client(handler)
    c.get("/search/issues")
    c.get("/repos/o/r/issues")
    assert methods == ["GET", "GET"]
    assert c.rate.remaining == 4000            # core unaffected by search quota
    assert c.rate.other["search"] == (1, 0)
    assert not any(hasattr(c, m) for m in ("post", "put", "patch", "delete"))


def test_retries_5xx_then_succeeds(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    calls = iter([502, 503, 200])
    c = _client(lambda req: httpx.Response(next(calls), json={"ok": True}))
    assert c.get("/repos/o/r").json() == {"ok": True}
    assert c.rate.calls == 3


def test_404_returns_none():
    c = _client(lambda req: httpx.Response(404, json={}))
    assert c.get("/repos/o/r/contents/missing") is None


def test_next_link():
    r = httpx.Response(200, headers={"link": '<https://api.github.com/x?page=2>; rel="next", '
                                             '<https://api.github.com/x?page=9>; rel="last"'})
    assert next_link(r) == "https://api.github.com/x?page=2"
