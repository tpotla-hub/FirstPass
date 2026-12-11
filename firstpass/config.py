"""Settings loaded from the environment (and a local .env file, if present)."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_FILE = PROJECT_ROOT / ".env"


class Settings(BaseModel):
    github_token: str = Field(min_length=1)
    database_url: str = Field(min_length=1)
    target_repo: str = "pymupdf/PyMuPDF"

    @field_validator("target_repo")
    @classmethod
    def _owner_slash_name(cls, v: str) -> str:
        parts = v.split("/")
        if len(parts) != 2 or not all(parts):
            raise ValueError(f"TARGET_REPO must look like 'owner/name', got {v!r}")
        return v


def load_settings(env_file: Path | str | None = DEFAULT_ENV_FILE) -> Settings:
    """Read settings. Real environment variables win over values in the .env file."""
    if env_file is not None:
        load_dotenv(env_file, override=False)
    return Settings(
        github_token=os.environ.get("GITHUB_TOKEN", ""),
        database_url=os.environ.get("DATABASE_URL", ""),
        target_repo=os.environ.get("TARGET_REPO") or "pymupdf/PyMuPDF",
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()


# --------------------------------------------------------------------------
# LLM (Prompt 5). Model ID and prices from Anthropic's docs, fetched 2026-12-10:
#   https://platform.claude.com/docs/en/about-claude/models/overview  (IDs, cutoffs)
#   https://platform.claude.com/docs/en/about-claude/pricing          (USD per million tokens)
# Claude Haiku 5.5 is priced by prompt length: the "long" rates apply to a
# request whose prompt (input + cache reads + cache writes) is over 100K tokens.
# --------------------------------------------------------------------------

DEFAULT_LLM_MODEL = "claude-haiku-5-5"      # cheapest current Claude model
DEFAULT_LLM_BUDGET_USD = 3.00               # hard cap on total recorded spend (project budget is $5)

LLM_PRICES: dict[str, dict] = {
    "claude-haiku-5-5": dict(
        input=0.10, cache_write_5m=0.125, cache_read=0.01, output=0.50,
        long_prompt_tokens=100_000,
        long=dict(input=0.50, cache_write_5m=0.625, cache_read=0.05, output=2.50),
        training_cutoff="2026-06",
    ),
}


def llm_settings() -> tuple[str, float]:
    """(model, budget_usd) from LLM_MODEL / LLM_BUDGET_USD, with the defaults above."""
    load_dotenv(DEFAULT_ENV_FILE, override=False)
    model = os.environ.get("LLM_MODEL") or DEFAULT_LLM_MODEL
    if model not in LLM_PRICES:
        raise ValueError(f"no prices configured for {model!r}; add it to LLM_PRICES first")
    return model, float(os.environ.get("LLM_BUDGET_USD") or DEFAULT_LLM_BUDGET_USD)
