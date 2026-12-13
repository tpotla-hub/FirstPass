"""GitHub App authentication and the app's only write: one issue comment.

- The App authenticates with a short-lived JWT signed by its private key, then mints an
  installation token scoped to ONE repository and ONLY the `issues: write` permission.
- `InstallationClient` reads with GET and has exactly one write method, `post_issue_comment`,
  which refuses any repo that is not allowlisted and in `suggest` mode. There is no code path
  that applies labels, closes, locks, assigns or edits anything.
"""

from __future__ import annotations

import time
from datetime import datetime

import httpx
import jwt

from firstpass.app.config import PROTECTED_REPOS, AppConfig

API = "https://api.github.com"
HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
           "User-Agent": "firstpass-bot"}


class WriteRefused(RuntimeError):
    pass


def app_jwt(app_id: str, private_key_pem: str, now: float | None = None) -> str:
    now = int(now if now is not None else time.time())
    # iat 60 s in the past for clock drift; GitHub allows at most 10 minutes
    return jwt.encode({"iat": now - 60, "exp": now + 540, "iss": str(app_id)}, private_key_pem, algorithm="RS256")


class InstallationClient:
    def __init__(self, token: str, cfg: AppConfig, http: httpx.Client):
        self._token, self.cfg, self.http = token, cfg, http

    def _h(self) -> dict:
        return {**HEADERS, "Authorization": f"Bearer {self._token}"}

    def get_issue_comments(self, repo: str, number: int, max_pages: int = 10) -> list[dict]:
        out, url, params = [], f"{API}/repos/{repo}/issues/{number}/comments", {"per_page": 100}
        for _ in range(max_pages):
            r = self.http.get(url, params=params, headers=self._h())
            r.raise_for_status()
            out += r.json()
            nxt = r.links.get("next", {}).get("url")
            if not nxt:
                break
            url, params = nxt, None
        return out

    def post_issue_comment(self, repo: str, number: int, body: str) -> dict:
        if repo.lower() in PROTECTED_REPOS:
            raise WriteRefused(f"{repo} is read-only for firstpass")
        if not self.cfg.may_post(repo):
            raise WriteRefused(f"{repo} is not allowlisted in suggest mode")
        r = self.http.post(f"{API}/repos/{repo}/issues/{number}/comments", json={"body": body}, headers=self._h())
        r.raise_for_status()
        return r.json()


class GitHubApp:
    def __init__(self, cfg: AppConfig, http: httpx.Client | None = None):
        if not (cfg.app_id and cfg.private_key_path):
            raise RuntimeError("GITHUB_APP_ID and GITHUB_APP_PRIVATE_KEY_PATH must be set")
        self.cfg = cfg
        self._key = cfg.private_key_path.read_text()
        self.http = http or httpx.Client(timeout=30)
        self._tokens: dict[tuple[int, str], tuple[str, float]] = {}

    def jwt(self) -> str:
        return app_jwt(self.cfg.app_id, self._key)

    def get_app(self) -> dict:
        r = self.http.get(f"{API}/app", headers={**HEADERS, "Authorization": f"Bearer {self.jwt()}"})
        r.raise_for_status()
        return r.json()

    def installations(self) -> list[dict]:
        r = self.http.get(f"{API}/app/installations", headers={**HEADERS, "Authorization": f"Bearer {self.jwt()}"})
        r.raise_for_status()
        return r.json()

    def installation_client(self, installation_id: int, repo: str) -> InstallationClient:
        """Token limited to `repo` and issues:write (metadata:read is implied)."""
        if not self.cfg.allowed(repo):
            raise WriteRefused(f"{repo} is not in ALLOWED_REPOS")
        key = (int(installation_id), repo.lower())
        tok, exp = self._tokens.get(key, (None, 0.0))
        if not tok or exp - time.time() < 300:
            r = self.http.post(f"{API}/app/installations/{installation_id}/access_tokens",
                               headers={**HEADERS, "Authorization": f"Bearer {self.jwt()}"},
                               json={"repositories": [repo.split("/")[1]], "permissions": {"issues": "write"}})
            r.raise_for_status()
            d = r.json()
            tok = d["token"]
            exp = datetime.fromisoformat(d["expires_at"].replace("Z", "+00:00")).timestamp()
            self._tokens[key] = (tok, exp)
        return InstallationClient(tok, self.cfg, self.http)
