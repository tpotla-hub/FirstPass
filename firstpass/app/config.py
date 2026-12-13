"""GitHub App settings from the environment / .env, with the safety rails checked at load time.

  GITHUB_APP_ID                 numeric App ID
  GITHUB_APP_PRIVATE_KEY_PATH   path to the downloaded .pem (keep it outside the repo)
  GITHUB_WEBHOOK_SECRET         the secret set on the App's webhook
  ALLOWED_REPOS                 comma-separated owner/name; events from any other repo are ignored
  REPO_MODES                    comma-separated owner/name=mode, mode in {shadow, suggest}; default shadow
  KB_REPO                       repo whose history is the knowledge base (default TARGET_REPO)
  APP_DAILY_CAP_USD             daily LLM cap for the app (default 0.05)
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

from firstpass.config import DEFAULT_ENV_FILE, get_settings

MODES = ("shadow", "suggest")
DEFAULT_MODE = "shadow"
DEFAULT_APP_DAILY_CAP_USD = 0.05
# Repos the app must never write to, whatever ALLOWED_REPOS says. PyMuPDF is the knowledge base
# and is only ever read (GET), as in shadow mode.
PROTECTED_REPOS = frozenset({"pymupdf/pymupdf"})


class ConfigError(ValueError):
    pass


def _repo(s: str) -> str:
    s = s.strip()
    parts = s.split("/")
    if len(parts) != 2 or not all(parts):
        raise ConfigError(f"repo must look like 'owner/name', got {s!r}")
    return s.lower()


@dataclass(frozen=True)
class AppConfig:
    app_id: str | None
    private_key_path: Path | None
    webhook_secret: str | None = field(repr=False)
    allowed_repos: frozenset[str]
    modes: dict[str, str]
    kb_repo: str
    daily_cap_usd: float = DEFAULT_APP_DAILY_CAP_USD

    def __post_init__(self):
        if blocked := self.allowed_repos & PROTECTED_REPOS:
            raise ConfigError(f"{sorted(blocked)} can never be in ALLOWED_REPOS (read-only knowledge base)")
        for repo, mode in self.modes.items():
            if mode not in MODES:
                raise ConfigError(f"REPO_MODES: mode for {repo} must be one of {MODES}, got {mode!r}")
            if repo not in self.allowed_repos:
                raise ConfigError(f"REPO_MODES names {repo}, which is not in ALLOWED_REPOS")

    def allowed(self, repo: str) -> bool:
        r = repo.lower()
        return r in self.allowed_repos and r not in PROTECTED_REPOS

    def mode(self, repo: str) -> str:
        return self.modes.get(repo.lower(), DEFAULT_MODE)

    def may_post(self, repo: str) -> bool:
        return self.allowed(repo) and self.mode(repo) == "suggest"


def load_app_config(env_file: Path | str | None = DEFAULT_ENV_FILE) -> AppConfig:
    if env_file is not None:
        load_dotenv(env_file, override=False)
    allowed = frozenset(_repo(r) for r in (os.environ.get("ALLOWED_REPOS") or "").split(",") if r.strip())
    modes = {}
    for item in (os.environ.get("REPO_MODES") or "").split(","):
        if not item.strip():
            continue
        repo, sep, mode = item.partition("=")
        if not sep:
            raise ConfigError(f"REPO_MODES entries look like owner/name=suggest, got {item!r}")
        modes[_repo(repo)] = mode.strip().lower()
    target = get_settings().target_repo
    kb = os.environ.get("KB_REPO") or target
    if kb.lower() != target.lower():
        # The database holds one repo's history (TARGET_REPO); a different KB needs its own fetch first.
        raise ConfigError(f"KB_REPO={kb} but the database holds {target}; run the history fetch for {kb} first")
    key = os.environ.get("GITHUB_APP_PRIVATE_KEY_PATH")
    return AppConfig(
        app_id=os.environ.get("GITHUB_APP_ID") or None,
        private_key_path=Path(key).expanduser() if key else None,
        webhook_secret=os.environ.get("GITHUB_WEBHOOK_SECRET") or None,
        allowed_repos=allowed, modes=modes, kb_repo=kb,
        daily_cap_usd=float(os.environ.get("APP_DAILY_CAP_USD") or DEFAULT_APP_DAILY_CAP_USD),
    )
