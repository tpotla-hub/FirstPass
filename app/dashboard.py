"""Triagist dashboard: shadow-mode live feed, running precision vs the backtest, backtest tables, cost.

  uv run streamlit run app/dashboard.py

Reads the local Postgres (shadow_* tables, llm_calls) and results/*.json. Read-only.
The page itself is drawn by public_dashboard/triagist_view.py, shared with the public snapshot app.
"""

from __future__ import annotations

import sys

import streamlit as st

from triagist.config import PROJECT_ROOT
from triagist.dashboard_data import build_view

sys.path.insert(0, str(PROJECT_ROOT / "public_dashboard"))
from triagist_view import render  # noqa: E402

st.set_page_config(page_title="Triagist · shadow mode", page_icon="📮", layout="wide")


@st.cache_data(ttl=60)
def view() -> dict:
    return build_view()


render(view(), live=True)
