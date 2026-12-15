"""Triagist public dashboard: a read-only snapshot for Streamlit Community Cloud.

  uv run --no-project --with-requirements public_dashboard/requirements.txt streamlit run public_dashboard/app.py

Reads only data/snapshot.json next to this file. No database, no secrets, no .env, no triagist package.
Refresh the data with `uv run python scripts/export_snapshot.py`, then commit and push.
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import streamlit as st

from triagist_view import render

SNAPSHOT = Path(__file__).resolve().parent / "data" / "snapshot.json"
REPO_URL = "https://github.com/tpotla-hub/Triagist"

st.set_page_config(page_title="Triagist · read-only snapshot", page_icon="📮", layout="wide")


@st.cache_data
def load() -> dict:
    return json.loads(SNAPSHOT.read_text())


snap = load()
updated = pd.Timestamp(snap["snapshot_generated_at"]).strftime("%Y-%m-%d %H:%M UTC")
render(snap, live=False,
       snapshot_note=(f"Read-only snapshot, last updated {updated}. Triagist never posts on PyMuPDF. "
                      f'Code: <a href="{REPO_URL}">tpotla-hub/Triagist</a>.'))
