"""GitHub App: signature check, allowlist, no double comment, modes, write guard. No network, no LLM."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from triagist.app.config import AppConfig, ConfigError, load_app_config, require_complete
from triagist.app.github_app import InstallationClient, WriteRefused
from triagist.app.handler import Handler
from triagist.app.pipeline import MARKER, Draft, comment_body, qualify_refs
from triagist.app.server import create_app, verify_signature
from triagist.config import get_settings
from triagist.db import connect

SECRET = "test-secret"
SANDBOX = "example-org/triagist-sandbox"


def cfg(mode: str | None = "suggest", allowed=(SANDBOX,)) -> AppConfig:
    allowed = frozenset(r.lower() for r in allowed)
    return AppConfig(app_id="1", private_key_path=Path("/dev/null"), webhook_secret=SECRET,
                     allowed_repos=allowed, modes={SANDBOX.lower(): mode} if mode else {},
                     kb_repo="pymupdf/PyMuPDF")


def payload(n=1, repo=SANDBOX, action="opened", user=None, **issue):
    return dict(action=action, installation=dict(id=42), repository=dict(full_name=repo),
                issue=dict(number=n, title="get_text() crashes on my file", body="See test.pdf",
                           created_at="2026-12-11T10:00:00Z", user=user or dict(login="alice", type="User"), **issue))


def sign(body: bytes, secret=SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class FakeGitHub:
    def __init__(self, existing=()):
        self.existing, self.posted, self.reads = list(existing), [], 0

    def installation_client(self, installation_id, repo):
        return self

    def get_issue_comments(self, repo, n):
        self.reads += 1
        return self.existing

    def post_issue_comment(self, repo, n, body):
        self.posted.append((repo, n, body))
        return dict(id=len(self.posted), html_url=f"https://github.com/{repo}/issues/{n}#c")

    def __getattr__(self, name):
        raise AssertionError(f"the app may only read comments and post one, tried {name}")


class FakePipeline:
    def __init__(self, reply="Thank you. This may be a bug report."):
        self.reply, self.calls = reply, 0

    def __call__(self, conn, *, number, title, body, created, repo):
        self.calls += 1
        if self.reply is None:
            return Draft(plan=dict(post=False), reply=None)
        return Draft(plan=dict(post=True), reply=comment_body(self.reply), cost_usd=0.0001)


@pytest.fixture()
def db():
    try:
        c = connect(get_settings().database_url, vector=False)
    except Exception as e:  # pragma: no cover
        pytest.skip(f"Postgres not available: {e}")
    schema = "test_app_" + uuid.uuid4().hex[:8]
    c.execute(f"CREATE SCHEMA {schema}")
    for t in ("app_deliveries", "app_issues"):
        c.execute(f"CREATE TABLE {schema}.{t} (LIKE public.{t} INCLUDING ALL)")
    c.commit()

    @contextmanager
    def conn_factory():
        k = connect(get_settings().database_url, vector=False)
        k.execute(f"SET search_path = {schema}")
        try:
            yield k
        finally:
            k.close()

    yield conn_factory
    c.execute(f"DROP SCHEMA {schema} CASCADE")
    c.commit()
    c.close()


def make(db, mode="suggest", gh=None, pipe=None, allowed=(SANDBOX,)):
    gh, pipe = gh or FakeGitHub(), pipe or FakePipeline()
    c = cfg(mode, allowed)
    h = Handler(c, connect=db, github=gh, pipeline=pipe, bot_login="triagist-bot[bot]", log=lambda *_: None)
    return TestClient(create_app(c, h)), gh, pipe, h


def deliver(client, body: dict, event="issues", delivery=None, secret=SECRET):
    raw = json.dumps(body).encode()
    return client.post("/webhook", content=raw, headers={
        "X-GitHub-Event": event, "X-GitHub-Delivery": delivery or uuid.uuid4().hex,
        "X-Hub-Signature-256": sign(raw, secret), "Content-Type": "application/json"})


def rows(db):
    with db() as k:
        return k.execute("SELECT repo, issue_number, mode, status, draft_reply FROM app_issues").fetchall()


# --- signature ------------------------------------------------------------------

def test_verify_signature():
    body = b'{"a": 1}'
    assert verify_signature(SECRET, body, sign(body))
    assert not verify_signature(SECRET, body, sign(body, "other"))
    assert not verify_signature(SECRET, body + b" ", sign(body))
    assert not verify_signature(SECRET, body, None)
    assert not verify_signature(SECRET, body, sign(body).replace("sha256=", "sha1="))
    assert not verify_signature(None, body, sign(body))           # no secret configured: reject all


def test_bad_or_missing_signature_is_rejected_before_anything_runs(db):
    client, gh, pipe, _ = make(db)
    raw = json.dumps(payload()).encode()
    for sig in (None, sign(raw, "wrong"), "sha256=00"):
        headers = {"X-GitHub-Event": "issues"} | ({"X-Hub-Signature-256": sig} if sig else {})
        assert client.post("/webhook", content=raw, headers=headers).status_code == 401
    assert pipe.calls == 0 and gh.posted == [] and rows(db) == []


def test_server_refuses_to_start_without_secret(db):
    c = AppConfig(app_id="1", private_key_path=None, webhook_secret=None, allowed_repos=frozenset(),
                  modes={}, kb_repo="pymupdf/PyMuPDF")
    with pytest.raises(RuntimeError):
        create_app(c, handler=object())


def test_ping_and_other_events_are_not_processed(db):
    client, gh, pipe, _ = make(db)
    assert deliver(client, {"zen": "hi"}, event="ping").json()["pong"]
    assert deliver(client, payload(action="edited")).status_code == 202
    assert deliver(client, payload(), event="issue_comment").status_code == 202
    assert pipe.calls == 0 and gh.posted == []


# --- allowlist ------------------------------------------------------------------

def test_event_from_other_repo_is_ignored(db):
    client, gh, pipe, _ = make(db)
    r = deliver(client, payload(repo="someone/else"))
    assert r.status_code == 202 and r.json() == {"ignored": "repo not allowed"}
    assert pipe.calls == 0 and gh.reads == 0 and gh.posted == [] and rows(db) == []


def test_allowlist_is_case_insensitive(db):
    client, gh, *_ = make(db)
    deliver(client, payload(repo="Example-Org/Triagist-Sandbox"))
    assert len(gh.posted) == 1


def test_pymupdf_can_never_be_allowlisted():
    with pytest.raises(ConfigError):
        cfg(allowed=(SANDBOX, "pymupdf/PyMuPDF"))
    with pytest.raises(ConfigError):              # a mode for a repo that is not allowlisted
        AppConfig(app_id="1", private_key_path=None, webhook_secret=SECRET, allowed_repos=frozenset(),
                  modes={"x/y": "suggest"}, kb_repo="pymupdf/PyMuPDF")
    with pytest.raises(ConfigError):
        cfg(mode="post")


def test_write_client_refuses_other_repos_before_any_request():
    sent = []
    http = httpx.Client(transport=httpx.MockTransport(lambda req: sent.append(req) or httpx.Response(201, json={})))
    gh = InstallationClient("tok", cfg("suggest"), http)
    for repo in ("pymupdf/PyMuPDF", "someone/else"):
        with pytest.raises(WriteRefused):
            gh.post_issue_comment(repo, 1, "hi")
    with pytest.raises(WriteRefused):             # allowlisted but in shadow mode
        InstallationClient("tok", cfg("shadow"), http).post_issue_comment(SANDBOX, 1, "hi")
    assert sent == []
    gh.post_issue_comment(SANDBOX, 1, "hi")
    assert [(r.method, r.url.path) for r in sent] == [("POST", f"/repos/{SANDBOX}/issues/1/comments")]


# --- no double comment ------------------------------------------------------------

def test_same_issue_twice_posts_once(db):
    client, gh, pipe, _ = make(db)
    deliver(client, payload(n=7))
    deliver(client, payload(n=7))                  # e.g. a manual redelivery with a new id
    assert len(gh.posted) == 1 and pipe.calls == 1
    assert [r[3] for r in rows(db)] == ["posted"]


def test_redelivery_with_same_id_is_dropped(db):
    client, gh, pipe, _ = make(db)
    deliver(client, payload(n=8), delivery="abc")
    deliver(client, payload(n=8), delivery="abc")
    assert len(gh.posted) == 1 and pipe.calls == 1


def test_existing_comment_from_the_app_blocks_posting(db):
    for existing in ([dict(user=dict(login="triagist-bot[bot]"), body="hello")],
                     [dict(user=dict(login="someone"), body="old\n" + MARKER)]):
        gh = FakeGitHub(existing)
        client, *_ = make(db, gh=gh)
        deliver(client, payload(n=len(existing[0]["body"])))
        assert gh.posted == []
    assert {r[3] for r in rows(db)} == {"already_commented"}


def test_comments_posted_before_the_rename_still_count_as_ours(db):
    gh = FakeGitHub([dict(user=dict(login="someone"), body="old comment\n<!-- firstpass -->")])
    client, *_ = make(db, gh=gh)
    deliver(client, payload(n=30))
    assert gh.posted == [] and [r[3] for r in rows(db)] == ["already_commented"]


def test_human_comments_do_not_block(db):
    gh = FakeGitHub([dict(user=dict(login="alice"), body="more details")])
    client, *_ = make(db, gh=gh)
    deliver(client, payload(n=9))
    assert len(gh.posted) == 1


def test_issues_opened_by_bots_and_prs_are_skipped(db):
    client, gh, pipe, _ = make(db)
    deliver(client, payload(n=10, user=dict(login="dependabot[bot]", type="Bot")))
    deliver(client, payload(n=11, user=dict(login="renovate", type="Bot")))
    deliver(client, payload(n=12, pull_request={}))
    assert pipe.calls == 0 and gh.posted == [] and rows(db) == []


def test_pipeline_error_fails_closed_and_is_not_retried(db):
    def boom(*a, **k):
        raise RuntimeError("embedding model missing")
    client, gh, _, _ = make(db, pipe=boom)
    deliver(client, payload(n=13))
    deliver(client, payload(n=13))
    assert gh.posted == [] and [r[3] for r in rows(db)] == ["error"]


# --- modes ------------------------------------------------------------------

def test_default_mode_is_shadow_and_never_touches_github(db):
    client, gh, pipe, h = make(db, mode=None)
    assert h.cfg.mode(SANDBOX) == "shadow"
    deliver(client, payload(n=20))
    assert pipe.calls == 1 and gh.reads == 0 and gh.posted == []
    (repo, n, mode, status, draft), = rows(db)
    assert (mode, status) == ("shadow", "stored") and draft.endswith(MARKER)


def test_suggest_mode_posts_one_comment_with_footer_and_marker(db):
    client, gh, *_ = make(db, mode="suggest")
    r = deliver(client, payload(n=21))
    assert r.status_code == 202
    (repo, n, body), = gh.posted
    assert (repo, n) == (SANDBOX, 21)
    assert "please ignore if not helpful" in body and body.endswith(MARKER)


def test_suggest_mode_stays_silent_when_policy_passes_nothing(db):
    client, gh, *_ = make(db, pipe=FakePipeline(reply=None))
    deliver(client, payload(n=22))
    assert gh.posted == [] and gh.reads == 0 and [r[3] for r in rows(db)] == ["silent"]


def test_handler_has_no_label_close_or_edit_paths():
    import triagist.app.github_app as g
    import triagist.app.handler as h
    src = Path(g.__file__).read_text() + Path(h.__file__).read_text()
    for verb in (".patch(", ".put(", ".delete(", "/labels", "/lock", "/assignees", '"state"'):
        assert verb not in src


# --- pipeline helpers -------------------------------------------------------------

def test_cited_kb_issues_are_qualified_in_other_repos():
    t = "This may be a bug report (similar: #4150, #4151). See also #3."
    out = qualify_refs(t, {4150, 4151}, "pymupdf/PyMuPDF", SANDBOX)
    assert out == "This may be a bug report (similar: pymupdf/PyMuPDF#4150, pymupdf/PyMuPDF#4151). See also #3."
    assert qualify_refs(t, {4150}, "pymupdf/PyMuPDF", "pymupdf/pymupdf") == t


# --- bring your own keys: fail at startup ------------------------------------------

APP_VARS = ("ANTHROPIC_API_KEY", "DATABASE_URL", "GITHUB_APP_ID", "GITHUB_APP_PRIVATE_KEY_PATH", "GITHUB_WEBHOOK_SECRET",
            "ALLOWED_REPOS", "REPO_MODES", "KB_REPO", "TARGET_REPO", "GITHUB_TOKEN", "APP_DAILY_CAP_USD")


@pytest.fixture()
def clean_env(monkeypatch):
    for v in APP_VARS:
        monkeypatch.delenv(v, raising=False)
    return monkeypatch


def full_env(env, tmp_path):
    key = tmp_path / "app.pem"
    kind = "RSA " + "PRIVATE KEY"                  # built in pieces so secret scanners don't flag a fake key
    key.write_text(f"-----BEGIN {kind}-----\nnot-a-real-key\n-----END {kind}-----\n")
    for k, v in dict(ANTHROPIC_API_KEY="sk-test-not-real", DATABASE_URL="postgresql://u:p@localhost/db",
                     GITHUB_APP_ID="123456", GITHUB_APP_PRIVATE_KEY_PATH=str(key),
                     GITHUB_WEBHOOK_SECRET="0123456789abcdef0123", ALLOWED_REPOS=SANDBOX).items():
        env.setenv(k, v)


def test_server_refuses_to_start_and_names_every_missing_key(clean_env):
    clean_env.setenv("GITHUB_WEBHOOK_SECRET", "0123456789abcdef0123")   # past the first guard
    with pytest.raises(ConfigError) as e:
        create_app(load_app_config(env_file=None))      # no injected handler = real startup path
    msg = str(e.value)
    for var in ("ANTHROPIC_API_KEY", "DATABASE_URL", "GITHUB_APP_ID", "GITHUB_APP_PRIVATE_KEY_PATH", "ALLOWED_REPOS"):
        assert var in msg
    assert "GITHUB_WEBHOOK_SECRET" not in msg and "README" in msg


def test_each_key_is_required(clean_env, tmp_path):
    full_env(clean_env, tmp_path)
    require_complete(load_app_config(env_file=None))                    # complete: no error, no PAT needed
    for var in ("ANTHROPIC_API_KEY", "DATABASE_URL", "GITHUB_APP_ID", "GITHUB_APP_PRIVATE_KEY_PATH"):
        clean_env.delenv(var)
        with pytest.raises(ConfigError, match=var):
            require_complete(load_app_config(env_file=None))
        full_env(clean_env, tmp_path)


def test_placeholders_bad_key_file_and_weak_secret_are_rejected(clean_env, tmp_path):
    full_env(clean_env, tmp_path)
    clean_env.setenv("ANTHROPIC_API_KEY", "<your-anthropic-api-key>")
    clean_env.setenv("GITHUB_APP_ID", "my-app")
    clean_env.setenv("GITHUB_WEBHOOK_SECRET", "short")
    bad = tmp_path / "not-a-key.pem"
    bad.write_text("hello")
    clean_env.setenv("GITHUB_APP_PRIVATE_KEY_PATH", str(bad))
    problems = "\n".join(load_app_config(env_file=None).problems())
    assert "ANTHROPIC_API_KEY: still the placeholder" in problems
    assert "GITHUB_APP_ID: must be the numeric App ID" in problems
    assert "GITHUB_WEBHOOK_SECRET: too short" in problems
    assert "not a readable PEM private key" in problems
    clean_env.setenv("ALLOWED_REPOS", "<owner/name>")
    assert any(p.startswith("ALLOWED_REPOS: still the placeholder") for p in load_app_config(env_file=None).problems())
    clean_env.setenv("REPO_MODES", "<owner/name=shadow-or-suggest>")
    with pytest.raises(ConfigError, match="REPO_MODES: still the placeholder"):
        load_app_config(env_file=None)


def test_startup_error_never_contains_secret_values(clean_env, tmp_path):
    full_env(clean_env, tmp_path)
    clean_env.setenv("GITHUB_APP_ID", "abc")
    with pytest.raises(ConfigError) as e:
        require_complete(load_app_config(env_file=None))
    assert "sk-test-not-real" not in str(e.value) and "0123456789abcdef0123" not in str(e.value)
    assert "sk-test-not-real" not in repr(load_app_config(env_file=None))


def test_env_example_has_placeholders_only():
    from triagist.config import PROJECT_ROOT
    text = (PROJECT_ROOT / ".env.example").read_text()
    for line in text.splitlines():
        line = line.lstrip("# ").strip()
        if "=" not in line or line.startswith(("Optional", "GitHub", "Matches")):
            continue
        var, _, val = line.partition("=")
        val = val.split("#")[0].strip()
        if var in ("ANTHROPIC_API_KEY", "GITHUB_TOKEN", "GITHUB_APP_ID", "GITHUB_WEBHOOK_SECRET",
                   "GITHUB_APP_PRIVATE_KEY_PATH", "SMEE_URL", "ALLOWED_REPOS", "REPO_MODES"):
            assert val.startswith("<") and val.endswith(">"), f"{var} in .env.example must be a <placeholder>"
