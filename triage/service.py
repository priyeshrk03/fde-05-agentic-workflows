"""Builds the orchestrator from environment variables."""

from __future__ import annotations

import os

from .llm import make_planner
from .orchestrator import Orchestrator
from .store import Store


def build_orchestrator(db_path: str | None = None) -> Orchestrator:
    store = Store(db_path or os.environ.get("TRIAGE_DB", "triage.db"))
    return Orchestrator(store, make_planner())
