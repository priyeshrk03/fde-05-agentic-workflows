"""Core types: case input, run state, planner steps, proposals, statuses."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field

ReasonCode = Literal["duplicate", "not_received", "returned", "unrecognised", "damaged", "other"]
Action = Literal["refund", "decline", "request_more_info", "escalate"]


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Status(StrEnum):
    INTAKE = "intake"
    GATHERING = "gathering"
    PROPOSED = "proposed"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    EXECUTED = "executed"
    REJECTED = "rejected"
    FAILED = "failed"


class CaseInput(BaseModel):
    transaction_id: str = Field(pattern=r"^txn_[A-Za-z0-9]+$", examples=["txn_2001"])
    ticket_id: str | None = Field(default=None, examples=["tkt_701"])
    customer_message: str | None = Field(default=None, max_length=2000)
    customer_contact: str | None = Field(default=None, description="email or phone")
    reason_code: ReasonCode | None = None


class ToolCall(BaseModel):
    kind: Literal["tool_call"] = "tool_call"
    name: str
    args: dict[str, Any] = Field(default_factory=dict)


class Proposal(BaseModel):
    kind: Literal["proposal"] = "proposal"
    action: Action
    amount_minor: int = Field(default=0, ge=0)
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str
    evidence: list[str] = Field(default_factory=list)


PlannerStep = ToolCall | Proposal


class RunState(BaseModel):
    id: str
    status: Status
    input: CaseInput
    planner: str = "mock"
    steps: int = 0
    observations: dict[str, Any] = Field(default_factory=dict)  # short-term working memory
    transcript: list[dict[str, Any]] = Field(default_factory=list)
    proposal: Proposal | None = None
    approval_reasons: list[str] = Field(default_factory=list)
    decision: dict[str, Any] | None = None
    execution: dict[str, Any] | None = None
    error: str | None = None
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)

    @classmethod
    def new(cls, case: CaseInput, planner: str) -> RunState:
        return cls(
            id=f"run_{uuid.uuid4().hex[:12]}", status=Status.INTAKE, input=case, planner=planner
        )


class PlannerView(BaseModel):
    """What the planner is allowed to see: the case and evidence gathered so far."""

    input: CaseInput
    observations: dict[str, Any]
    steps: int
    max_steps: int
