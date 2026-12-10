import os

import pytest
from pydantic import ValidationError

from firstpass.config import load_settings

KEYS = ("GITHUB_TOKEN", "DATABASE_URL", "TARGET_REPO")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """load_dotenv writes os.environ directly, which monkeypatch cannot undo:
    snapshot the keys and restore them, so fake values never leak into other tests."""
    saved = {k: os.environ.get(k) for k in KEYS}
    for k in KEYS:
        monkeypatch.delenv(k, raising=False)
    yield
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def test_loads_from_env_file(tmp_path):
    env = tmp_path / ".env"
    env.write_text(
        "GITHUB_TOKEN=fake-token\n"
        "DATABASE_URL=postgresql://u:p@localhost:5432/db\n"
        "TARGET_REPO=someone/somerepo\n"
    )
    s = load_settings(env)
    assert s.github_token == "fake-token"
    assert s.database_url == "postgresql://u:p@localhost:5432/db"
    assert s.target_repo == "someone/somerepo"


def test_target_repo_defaults_and_real_env_wins(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("GITHUB_TOKEN=from-file\nDATABASE_URL=postgresql://x\n")
    monkeypatch.setenv("GITHUB_TOKEN", "from-environment")
    s = load_settings(env)
    assert s.github_token == "from-environment"
    assert s.target_repo == "pymupdf/PyMuPDF"


def test_missing_token_fails(tmp_path):
    env = tmp_path / ".env"
    env.write_text("DATABASE_URL=postgresql://x\n")
    with pytest.raises(ValidationError):
        load_settings(env)


def test_bad_target_repo_fails(tmp_path):
    env = tmp_path / ".env"
    env.write_text("GITHUB_TOKEN=t\nDATABASE_URL=postgresql://x\nTARGET_REPO=nope\n")
    with pytest.raises(ValidationError):
        load_settings(env)
