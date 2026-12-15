"""HTTP API. Run: uvicorn triage.api:create_app --factory --reload"""

from __future__ import annotations

import hmac
import logging
import os

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

from .models import CaseInput, RunState, Status
from .orchestrator import InvalidTransition, Orchestrator, RunNotFound
from .service import build_orchestrator
from .store import ConcurrentModification

log = logging.getLogger(__name__)
DEV_REVIEWER_TOKEN = "dev-reviewer-token"


class Decision(BaseModel):
    reviewer: str = Field(min_length=2, max_length=64)
    note: str | None = Field(default=None, max_length=1000)


def create_app(
    orchestrator: Orchestrator | None = None, reviewer_token: str | None = None
) -> FastAPI:
    orch = orchestrator or build_orchestrator()
    token = reviewer_token or os.environ.get("REVIEWER_TOKEN")
    if not token:
        log.warning("REVIEWER_TOKEN not set; using the development token (do not deploy).")
        token = DEV_REVIEWER_TOKEN

    app = FastAPI(
        title="FDE-05 Dispute Triage Agent",
        version="0.1.0",
        description="Agentic dispute triage with tool calling, memory, an explicit state "
        "machine and human approval gates (FDE portfolio project 5 of 7). "
        "All data is ILLUSTRATIVE.",
    )
    app.state.orchestrator = orch

    def require_reviewer(x_reviewer_token: str | None = Header(default=None)) -> None:
        if not x_reviewer_token or not hmac.compare_digest(x_reviewer_token, token):
            raise HTTPException(401, "valid X-Reviewer-Token header required")

    def load(run_id: str) -> RunState:
        try:
            return orch.get(run_id)
        except RunNotFound as exc:
            raise HTTPException(404, "run not found") from exc

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "planner": orch.planner.name}

    @app.post("/runs", status_code=201, response_model=RunState)
    def start_run(case: CaseInput) -> RunState:
        return orch.start(case, actor="api")

    @app.get("/runs", response_model=list[RunState])
    def list_runs(
        status: Status | None = None,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> list[RunState]:
        return orch.store.list_runs(status.value if status else None, limit, offset)

    @app.get("/runs/{run_id}", response_model=RunState)
    def get_run(run_id: str) -> RunState:
        return load(run_id)

    @app.get("/runs/{run_id}/audit")
    def run_audit(run_id: str) -> list[dict]:
        load(run_id)
        return orch.store.get_audit(run_id)

    def decide(run_id: str, body: Decision, approve: bool) -> RunState:
        load(run_id)
        try:
            if approve:
                return orch.approve(run_id, body.reviewer, body.note)
            return orch.reject(run_id, body.reviewer, body.note)
        except (InvalidTransition, ConcurrentModification) as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post(
        "/runs/{run_id}/approve", response_model=RunState, dependencies=[Depends(require_reviewer)]
    )
    def approve(run_id: str, body: Decision) -> RunState:
        return decide(run_id, body, approve=True)

    @app.post(
        "/runs/{run_id}/reject", response_model=RunState, dependencies=[Depends(require_reviewer)]
    )
    def reject(run_id: str, body: Decision) -> RunState:
        return decide(run_id, body, approve=False)

    @app.get("/memory/similar")
    def similar(
        reason_code: str,
        merchant: str | None = None,
        amount_minor: int | None = None,
        k: int = Query(3, ge=1, le=10),
    ) -> list[dict]:
        return orch.store.similar_cases(reason_code, merchant, amount_minor, k)

    @app.get("/executions")
    def executions() -> list[dict]:
        return orch.store.executions()

    return app
