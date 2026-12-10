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
