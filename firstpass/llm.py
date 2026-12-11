"""The one gateway for LLM calls.

Every call goes through `LLM.call(request, OutputModel)`, which:
  1. looks the request up in an on-disk cache (data/llm_cache/, gitignored),
     keyed by sha256 of the exact request parameters (model, system, user
     message, schema, max_tokens, effort), so re-runs are free;
  2. enforces a HARD budget: before each API call it reserves the worst-case
     cost (estimated prompt priced as a cache write + max_tokens of output) and
     refuses if recorded spend + in-flight reservations + this call would exceed
     LLM_BUDGET_USD. Spend is the sum of llm_calls.cost_usd (all time);
  3. logs input/output/cache tokens, cost and latency to llm_calls (also failed
     or invalid replies, since they are billed);
  4. asks for structured JSON (output_config.format json_schema), validates it
     with pydantic, and retries once if it does not validate;
  5. marks the fixed system prompt with cache_control so repeated calls read it
     from Anthropic's prompt cache.

Dry-run mode (`LLM(dry_run=True)`) never builds a client: `estimate()` gives the
projected tokens and cost, and `call()` returns only cached results.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TypeVar

import anthropic
from pydantic import BaseModel, ValidationError

from firstpass.config import LLM_PRICES, PROJECT_ROOT, llm_settings
from firstpass.db import connect

CACHE_DIR = PROJECT_ROOT / "data" / "llm_cache"
# Characters per token used for dry-run estimates. Conservative for English +
# code on the current tokenizer; compared with real usage after the pilot.
CHARS_PER_TOKEN = 3.0
SCHEMA_OVERHEAD_TOKENS = 150   # structured-output grammar / formatting overhead (estimate)

T = TypeVar("T", bound=BaseModel)


class BudgetExceeded(RuntimeError):
    pass


class LLMError(RuntimeError):
    pass


@dataclass
class Request:
    purpose: str                 # e.g. "labels", "dup_rerank"
    system: str                  # fixed per task: cached with cache_control
    user: str                    # varies per issue
    schema: dict                 # JSON schema for output_config.format
    max_tokens: int = 2048       # room for adaptive thinking + the JSON answer
    effort: str = "low"
    context: dict = field(default_factory=dict)   # passed to pydantic validation, not sent

    def params(self, model: str) -> dict:
        return dict(
            model=model,
            max_tokens=self.max_tokens,
            system=[{"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": self.user}],
            output_config={"effort": self.effort,
                           "format": {"type": "json_schema", "schema": self.schema}},
        )

    def key(self, model: str) -> str:
        return hashlib.sha256(json.dumps(self.params(model), sort_keys=True).encode()).hexdigest()

    def est_tokens(self) -> tuple[int, int]:
        """(system tokens, other input tokens), estimated locally."""
        sys_t = int(len(self.system) / CHARS_PER_TOKEN)
        rest = int((len(self.user) + len(json.dumps(self.schema))) / CHARS_PER_TOKEN) + SCHEMA_OVERHEAD_TOKENS
        return sys_t, rest


@dataclass
class Result:
    parsed: BaseModel
    text: str
    cached: bool
    cost_usd: float
    latency_s: float | None
    usage: dict
    billed_usd: float = 0.0      # what the original API call cost (also for cache hits)


def price_card(model: str, prompt_tokens: int) -> dict:
    p = LLM_PRICES[model]
    return p["long"] if prompt_tokens > p["long_prompt_tokens"] else p


def cost_usd(model: str, usage: dict) -> float:
    prompt = usage["input_tokens"] + usage["cache_creation_input_tokens"] + usage["cache_read_input_tokens"]
    p = price_card(model, prompt)
    return (usage["input_tokens"] * p["input"] + usage["cache_creation_input_tokens"] * p["cache_write_5m"]
            + usage["cache_read_input_tokens"] * p["cache_read"] + usage["output_tokens"] * p["output"]) / 1e6


def _usage(resp) -> dict:
    u = resp.usage
    return dict(input_tokens=u.input_tokens or 0,
                cache_creation_input_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
                cache_read_input_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
                output_tokens=u.output_tokens or 0)


class LLM:
    def __init__(self, model: str | None = None, budget_usd: float | None = None, dry_run: bool = False,
                 cache_dir: Path = CACHE_DIR, database_url: str | None = None, daily_cap_usd: float | None = None,
                 daily_cap_prefix: str = ""):
        m, b = llm_settings()
        self.model = model or m
        if self.model not in LLM_PRICES:
            raise ValueError(f"no prices configured for {self.model!r}")
        self.budget = b if budget_usd is None else budget_usd
        self.daily_cap = daily_cap_usd     # optional second hard cap: spend since 00:00 UTC ...
        self.daily_cap_prefix = daily_cap_prefix   # ... on calls whose purpose starts with this
        self.dry_run = dry_run
        self.cache_dir = cache_dir
        self._client: anthropic.Anthropic | None = None
        self._lock = threading.Lock()
        self._reserved = 0.0
        self._conn = connect(database_url, vector=False)
        self._conn.autocommit = True

    # -- budget ------------------------------------------------------------

    def spent(self) -> float:
        return float(self._conn.execute("SELECT coalesce(sum(cost_usd), 0) FROM llm_calls").fetchone()[0])

    def spent_today(self) -> float:
        return float(self._conn.execute(
            "SELECT coalesce(sum(cost_usd), 0) FROM llm_calls "
            "WHERE called_at >= date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' "
            "AND purpose LIKE %s", (self.daily_cap_prefix + "%",)).fetchone()[0])

    def worst_case(self, req: Request) -> float:
        s, r = req.est_tokens()
        prompt = int((s + r) * 1.5)          # generous margin over the local estimate
        p = price_card(self.model, prompt)
        return (prompt * max(p["input"], p["cache_write_5m"]) + req.max_tokens * p["output"]) / 1e6

    def _reserve(self, amount: float) -> None:
        with self._lock:
            spent = self.spent()
            if spent + self._reserved + amount > self.budget:
                raise BudgetExceeded(f"refusing call: spent ${spent:.4f} + in flight ${self._reserved:.4f} "
                                     f"+ this call up to ${amount:.4f} > budget ${self.budget:.2f}")
            if self.daily_cap is not None:
                today = self.spent_today()
                if today + self._reserved + amount > self.daily_cap:
                    raise BudgetExceeded(f"refusing call: spent today ${today:.4f} + in flight ${self._reserved:.4f} "
                                         f"+ this call up to ${amount:.4f} > daily cap ${self.daily_cap:.2f}")
            self._reserved += amount

    def _release(self, amount: float) -> None:
        with self._lock:
            self._reserved -= amount

    # -- cache -------------------------------------------------------------

    def _path(self, key: str) -> Path:
        return self.cache_dir / key[:2] / f"{key}.json"

    def cached(self, req: Request, out: type[T]) -> Result | None:
        path = self._path(req.key(self.model))
        if not path.exists():
            return None
        d = json.loads(path.read_text())
        try:
            parsed = out.model_validate_json(d["text"], context=req.context)
        except ValidationError:
            return None
        return Result(parsed, d["text"], True, 0.0, d.get("latency_s"), d["usage"], d.get("cost_usd", 0.0))

    def _store(self, req: Request, text: str, usage: dict, cost: float, latency: float) -> None:
        path = self._path(req.key(self.model))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(model=self.model, purpose=req.purpose, text=text, usage=usage,
                                        cost_usd=cost, latency_s=latency,
                                        created=datetime.now(timezone.utc).isoformat(timespec="seconds"))))

    # -- logging -----------------------------------------------------------

    def _log(self, req: Request, usage: dict | None, cost: float, latency: float | None, stop: str | None,
             ok: bool, error: str | None, request_id: str | None) -> None:
        u = usage or dict(input_tokens=0, cache_creation_input_tokens=0, cache_read_input_tokens=0, output_tokens=0)
        with self._lock:
            self._conn.execute(
                """INSERT INTO llm_calls (model, purpose, cache_key, input_tokens, cache_creation_input_tokens,
                       cache_read_input_tokens, output_tokens, cost_usd, latency_ms, stop_reason, ok, error, request_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (self.model, req.purpose, req.key(self.model), u["input_tokens"], u["cache_creation_input_tokens"],
                 u["cache_read_input_tokens"], u["output_tokens"], round(cost, 6),
                 int(latency * 1000) if latency is not None else None, stop, ok, (error or "")[:500] or None,
                 request_id))

    # -- calls -------------------------------------------------------------

    def client(self) -> anthropic.Anthropic:
        if self.dry_run:
            raise LLMError("dry run: no API calls")
        if self._client is None:
            self._client = anthropic.Anthropic()   # ANTHROPIC_API_KEY from env / .env (loaded by llm_settings)
        return self._client

    def call(self, req: Request, out: type[T]) -> Result:
        hit = self.cached(req, out)
        if hit is not None:
            return hit
        if self.dry_run:
            raise LLMError("dry run: not cached")
        last_err = None
        for _attempt in range(2):                   # first try + one retry on invalid output
            worst = self.worst_case(req)
            self._reserve(worst)
            t0 = time.monotonic()
            try:
                resp = self.client().messages.create(**req.params(self.model))
            except anthropic.APIStatusError as e:
                self._log(req, None, 0.0, time.monotonic() - t0, None, False,
                          f"{type(e).__name__} {e.status_code}: {e.message}", e.request_id)
                raise
            except anthropic.APIConnectionError as e:
                self._log(req, None, 0.0, time.monotonic() - t0, None, False, f"connection: {e}", None)
                raise
            finally:
                self._release(worst)
            latency = time.monotonic() - t0
            usage = _usage(resp)
            cost = cost_usd(self.model, usage)
            text = "".join(b.text for b in resp.content if b.type == "text")
            if resp.stop_reason == "refusal":
                self._log(req, usage, cost, latency, resp.stop_reason, False, "refusal", resp._request_id)
                raise LLMError(f"refused ({req.purpose})")
            try:
                if resp.stop_reason == "max_tokens":
                    raise ValueError("hit max_tokens before a complete answer")
                parsed = out.model_validate_json(text, context=req.context)
            except (ValidationError, ValueError) as e:
                last_err = e
                self._log(req, usage, cost, latency, resp.stop_reason, False, f"invalid output: {e}",
                          resp._request_id)
                continue
            self._log(req, usage, cost, latency, resp.stop_reason, True, None, resp._request_id)
            self._store(req, text, usage, cost, latency)
            return Result(parsed, text, False, cost, latency, usage, cost)
        raise LLMError(f"invalid output after one retry ({req.purpose}): {last_err}")

    # -- dry run -----------------------------------------------------------

    def estimate(self, reqs: list[Request], out_tokens: dict[str, int]) -> dict:
        """Projected cost of the requests that are not cached yet. The system
        prompt of each purpose is written to the prompt cache once and read
        after that (assumes calls of one purpose run within 5 minutes of each
        other; if the cache expires the write is repeated, which costs little).
        `out_tokens` = expected output tokens (incl. thinking) per purpose."""
        todo, by_purpose = [], {}
        for r in reqs:
            if not self._path(r.key(self.model)).exists():
                todo.append(r)
        total = nocache = 0.0
        for r in todo:
            s, rest = r.est_tokens()
            p = price_card(self.model, s + rest)
            first = r.purpose not in by_purpose
            o = out_tokens.get(r.purpose, r.max_tokens)
            sys_cost = s * (p["cache_write_5m"] if first else p["cache_read"])
            c = (sys_cost + rest * p["input"] + o * p["output"]) / 1e6
            total += c
            nocache += ((s + rest) * p["input"] + o * p["output"]) / 1e6
            b = by_purpose.setdefault(r.purpose, dict(calls=0, system_tokens=s, input_tokens=0,
                                                      output_tokens=0, cost_usd=0.0))
            b["calls"] += 1
            b["input_tokens"] += s + rest
            b["output_tokens"] += o
            b["cost_usd"] += c
        return dict(model=self.model, requests=len(reqs), cached=len(reqs) - len(todo), to_call=len(todo),
                    by_purpose=by_purpose, projected_usd=round(total, 4),
                    projected_usd_without_prompt_cache=round(nocache, 4),
                    worst_case_usd=round(sum(self.worst_case(r) for r in todo), 4),
                    spent_so_far_usd=round(self.spent(), 4), budget_usd=self.budget)
