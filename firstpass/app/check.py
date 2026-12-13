"""Check the GitHub App setup without printing any secret.

  uv run python -m firstpass.app.check

Prints: which settings are present, the App's slug/permissions/events (GET /app), where it is
installed and which repositories each installation can see. Exits non-zero on a problem.
Only GETs, plus minting short-lived installation tokens (needed to list an installation's repos).
"""

from __future__ import annotations

import sys

import httpx

from firstpass.app.config import ConfigError, load_app_config
from firstpass.app.github_app import API, HEADERS, GitHubApp

WANT_PERMS = {"issues": "write", "metadata": "read"}


def main() -> int:
    problems = []
    try:
        cfg = load_app_config()
    except ConfigError as e:
        print(f"config error: {e}")
        return 1
    key_ok = bool(cfg.private_key_path and cfg.private_key_path.is_file())
    print(f"GITHUB_APP_ID               {'set' if cfg.app_id else 'MISSING'}")
    print(f"GITHUB_APP_PRIVATE_KEY_PATH {'file found' if key_ok else 'MISSING or not a file'}")
    print(f"GITHUB_WEBHOOK_SECRET       {'set (%d chars)' % len(cfg.webhook_secret) if cfg.webhook_secret else 'MISSING'}")
    print(f"ALLOWED_REPOS               {', '.join(sorted(cfg.allowed_repos)) or 'NONE (all events ignored)'}")
    for r in sorted(cfg.allowed_repos):
        print(f"  mode {r}: {cfg.mode(r)}")
    print(f"KB_REPO                     {cfg.kb_repo}")
    print(f"APP_DAILY_CAP_USD           {cfg.daily_cap_usd:.2f}")
    print(f"ANTHROPIC_API_KEY           {'set' if cfg.anthropic_api_key else 'MISSING'}")
    print(f"DATABASE_URL                {'set' if cfg.database_url else 'MISSING'}")
    if missing := cfg.problems():
        print()
        for m in missing:
            print(f"MISSING/INVALID: {m}")
        return 1
    if key_ok and (cfg.private_key_path.stat().st_mode & 0o077):
        problems.append(f"private key is readable by others: chmod 600 {cfg.private_key_path}")
    gh = GitHubApp(cfg)
    try:
        app = gh.get_app()
    except httpx.HTTPStatusError as e:
        print(f"GET /app failed: HTTP {e.response.status_code} (wrong App ID or key?)")
        return 1
    perms, events = app.get("permissions", {}), app.get("events", [])
    print(f"\nApp: {app['slug']} (bot login {app['slug']}[bot]), owner {app['owner']['login']}")
    print(f"  permissions: {perms}")
    print(f"  events:      {events}")
    if perms != WANT_PERMS:
        problems.append(f"permissions should be exactly {WANT_PERMS}")
    if "issues" not in events:
        problems.append("the App is not subscribed to Issues events")
    insts = gh.installations()
    print(f"\nInstallations: {len(insts)}")
    for i in insts:
        tok = gh.http.post(f"{API}/app/installations/{i['id']}/access_tokens",
                           headers={**HEADERS, "Authorization": f"Bearer {gh.jwt()}"}, json={}).json()["token"]
        repos = gh.http.get(f"{API}/installation/repositories", params={"per_page": 100},
                            headers={**HEADERS, "Authorization": f"Bearer {tok}"}).json()["repositories"]
        names = [r["full_name"] for r in repos]
        print(f"  {i['account']['login']}: repository_selection={i['repository_selection']} repos={names}")
        if i["repository_selection"] != "selected":
            problems.append(f"installation on {i['account']['login']} has access to ALL repos; select only the sandbox")
        if extra := [n for n in names if n.lower() not in cfg.allowed_repos]:
            problems.append(f"installed on repos not in ALLOWED_REPOS: {extra} (events from them are ignored)")
    print()
    for p in problems:
        print(f"PROBLEM: {p}")
    print("OK" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
