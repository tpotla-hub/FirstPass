"""firstpass GitHub App webhook server (FastAPI).

  uv run uvicorn --factory firstpass.app.server:create_app --port 8000

POST /webhook  GitHub deliveries. Every request must carry a valid X-Hub-Signature-256
               (HMAC-SHA256 of the raw body with GITHUB_WEBHOOK_SECRET); otherwise 401.
               Only `issues` / `opened` from an allowlisted repo is processed, in the
               background, so GitHub gets its answer within its 10 s timeout.
GET  /healthz  liveness + non-secret config summary.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from firstpass.app.config import AppConfig, load_app_config, require_complete
from firstpass.app.handler import Handler

log = logging.getLogger("firstpass.app")


def verify_signature(secret: str | None, body: bytes, header: str | None) -> bool:
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header)


def default_handler(cfg: AppConfig) -> Handler:
    from firstpass.app.github_app import GitHubApp
    from firstpass.app.pipeline import APP_PURPOSE, Pipeline
    from firstpass.db import connect
    from firstpass.llm import LLM

    gh = GitHubApp(cfg)
    slug = gh.get_app()["slug"]          # fails here if the App ID and private key don't match
    llm = LLM(daily_cap_usd=cfg.daily_cap_usd, daily_cap_prefix=APP_PURPOSE, database_url=cfg.database_url)
    return Handler(cfg, connect=lambda: connect(cfg.database_url), github=gh, pipeline=Pipeline(cfg.kb_repo, llm),
                   bot_login=f"{slug}[bot]", log=log.info)


def create_app(cfg: AppConfig | None = None, handler: Handler | None = None) -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = cfg or load_app_config()
    if not cfg.webhook_secret:
        raise RuntimeError("GITHUB_WEBHOOK_SECRET is not set; refusing to start")
    if handler is None:                  # real startup (tests inject a handler): every key must be present
        require_complete(cfg)
        handler = default_handler(cfg)
    app = FastAPI(title="firstpass-bot", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/healthz")
    def healthz():
        return {"ok": True, "allowed_repos": sorted(cfg.allowed_repos),
                "modes": {r: cfg.mode(r) for r in sorted(cfg.allowed_repos)}, "kb_repo": cfg.kb_repo}

    @app.post("/webhook")
    async def webhook(request: Request, background: BackgroundTasks):
        body = await request.body()
        if not verify_signature(cfg.webhook_secret, body, request.headers.get("X-Hub-Signature-256")):
            raise HTTPException(status_code=401, detail="bad signature")
        event = request.headers.get("X-GitHub-Event", "")
        delivery = request.headers.get("X-GitHub-Delivery")
        if event == "ping":
            return {"ok": True, "pong": True}
        try:
            payload = json.loads(body)
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid JSON")
        repo = (payload.get("repository") or {}).get("full_name", "")
        if event != "issues" or payload.get("action") != "opened":
            return JSONResponse({"ignored": f"{event}.{payload.get('action')}"}, status_code=202)
        if not cfg.allowed(repo):
            log.info("ignored event from %s (not in ALLOWED_REPOS)", repo)
            return JSONResponse({"ignored": "repo not allowed"}, status_code=202)
        background.add_task(handler.handle_issue_opened, payload, delivery)
        return JSONResponse({"accepted": f"{repo}#{payload['issue']['number']}"}, status_code=202)

    return app
