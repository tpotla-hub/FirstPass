"""GitHub App settings from the environment / .env, with the safety rails checked at load time.

Bring your own keys: every secret comes only from the installer's environment or .env. Nothing
has a default. `require_complete` makes the server refuse to start, with one message listing every
missing or invalid setting.

  ANTHROPIC_API_KEY             your Anthropic API key (LLM calls)
  DATABASE_URL                  Postgres holding the knowledge base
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

from firstpass.config import DEFAULT_ENV_FILE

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
    database_url: str | None = field(default=None, repr=False)
    anthropic_api_key: str | None = field(default=None, repr=False)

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

    def problems(self) -> list[str]:
        """Every missing or invalid setting the server needs, as 'VAR: what is wrong'."""
        out = []
        for var, val, what in (("ANTHROPIC_API_KEY", self.anthropic_api_key, "your Anthropic API key"),
                               ("DATABASE_URL", self.database_url, "the Postgres URL of the knowledge base"),
                               ("GITHUB_APP_ID", self.app_id, "the App ID from your GitHub App's settings page"),
                               ("GITHUB_WEBHOOK_SECRET", self.webhook_secret, "the webhook secret you set on your App")):
            if not val:
                out.append(f"{var}: not set ({what})")
            elif _placeholder(val):
                out.append(f"{var}: still the placeholder from .env.example")
        if self.app_id and not _placeholder(self.app_id) and not self.app_id.isdigit():
            out.append("GITHUB_APP_ID: must be the numeric App ID")
        if self.webhook_secret and not _placeholder(self.webhook_secret) and len(self.webhook_secret) < 16:
            out.append("GITHUB_WEBHOOK_SECRET: too short (use e.g. `openssl rand -hex 32`)")
        k = self.private_key_path
        if k is None:
            out.append("GITHUB_APP_PRIVATE_KEY_PATH: not set (path to the .pem you downloaded from your App)")
        elif not k.is_file():
            out.append(f"GITHUB_APP_PRIVATE_KEY_PATH: no file at {k}")
        else:
            try:
                ok = "PRIVATE KEY-----" in k.read_text()
            except (OSError, UnicodeDecodeError):
                ok = False
            if not ok:
                out.append(f"GITHUB_APP_PRIVATE_KEY_PATH: {k} is not a readable PEM private key")
        if any(_placeholder(r) or "<" in r or ">" in r for r in self.allowed_repos):
            out.append("ALLOWED_REPOS: still the placeholder from .env.example")
        if not self.allowed_repos:
            out.append("ALLOWED_REPOS: empty (list the repos the App may handle, e.g. owner/name)")
        return out


def _placeholder(v: str) -> bool:
    v = v.strip()
    return (v.startswith("<") and v.endswith(">")) or "your_" in v or "your-" in v


def require_complete(cfg: AppConfig) -> None:
    if problems := cfg.problems():
        raise ConfigError("firstpass cannot start. Missing or invalid settings (set them in your environment "
                          "or .env; see .env.example and README 'Install on your repo'):\n  - "
                          + "\n  - ".join(problems))


def load_app_config(env_file: Path | str | None = DEFAULT_ENV_FILE) -> AppConfig:
    if env_file is not None:
        load_dotenv(env_file, override=False)
    allowed = frozenset(_repo(r) for r in (os.environ.get("ALLOWED_REPOS") or "").split(",") if r.strip())
    modes = {}
    for item in (os.environ.get("REPO_MODES") or "").split(","):
        if not item.strip():
            continue
        if item.strip().startswith("<"):
            raise ConfigError("REPO_MODES: still the placeholder from .env.example (use owner/name=shadow)")
        repo, sep, mode = item.partition("=")
        if not sep:
            raise ConfigError(f"REPO_MODES entries look like owner/name=suggest, got {item!r}")
        modes[_repo(repo)] = mode.strip().lower()
    target = os.environ.get("TARGET_REPO") or "pymupdf/PyMuPDF"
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
        database_url=os.environ.get("DATABASE_URL") or None,
        anthropic_api_key=os.environ.get("ANTHROPIC_API_KEY") or None,
    )
