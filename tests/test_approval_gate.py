import pytest
from fastapi.testclient import TestClient

from triage.api import create_app
from triage.models import CaseInput, Status
from triage.orchestrator import ApprovalRequired, InvalidTransition


def test_refund_pauses_and_nothing_executes_before_approval(orch, store):
    run = orch.start(CaseInput(transaction_id="txn_2001", ticket_id="tkt_701"))
    assert run.status == Status.PENDING_APPROVAL
    assert run.proposal.action == "refund" and run.proposal.amount_minor == 4999
    assert "moves_money" in run.approval_reasons
    assert store.executions() == []
    with pytest.raises(ApprovalRequired):
        orch._execute(orch.get(run.id), actor="sneaky")
    assert store.executions() == []


def test_approval_executes_exactly_once(orch, store):
    run = orch.start(CaseInput(transaction_id="txn_2003", ticket_id="tkt_703"))
    done = orch.approve(run.id, "alice", "duplicate confirmed")
    assert done.status == Status.EXECUTED
    [row] = store.executions()
    assert row["run_id"] == run.id and row["action"] == "refund" and row["amount_minor"] == 2599
    assert row["executed_by"] == "alice"
    with pytest.raises(InvalidTransition):
        orch.approve(run.id, "bob")
    assert len(store.executions()) == 1


def test_rejection_path_records_decision_and_never_executes(orch, store):
    run = orch.start(CaseInput(transaction_id="txn_2001", ticket_id="tkt_701"))
    rejected = orch.reject(run.id, "alice", "need warehouse receipt")
    assert rejected.status == Status.REJECTED
    assert rejected.decision["by"] == "alice"
    assert store.executions() == []
    events = [e["event"] for e in store.get_audit(run.id)]
    assert "approval.requested" in events and events[-1] == "state.transition"


def test_high_value_and_low_confidence_are_gated(orch):
    high = orch.start(CaseInput(transaction_id="txn_2002", ticket_id="tkt_702"))
    assert high.proposal.action == "decline"  # carrier confirmed delivery
    assert high.status == Status.PENDING_APPROVAL and high.approval_reasons == ["high_value"]
    amb = orch.start(CaseInput(transaction_id="txn_2005", ticket_id="tkt_704"))
    assert amb.proposal.action == "request_more_info"
    assert amb.status == Status.PENDING_APPROVAL and "low_confidence" in amb.approval_reasons


def test_api_requires_reviewer_token(orch):
    client = TestClient(create_app(orch, reviewer_token="test-reviewer-token"))
    run = client.post("/runs", json={"transaction_id": "txn_2001", "ticket_id": "tkt_701"}).json()
    assert run["status"] == "pending_approval"
    body = {"reviewer": "alice", "note": "ok"}
    assert client.post(f"/runs/{run['id']}/approve", json=body).status_code == 401
    assert (
        client.post(
            f"/runs/{run['id']}/approve", json=body, headers={"X-Reviewer-Token": "wrong"}
        ).status_code
        == 401
    )
    assert client.get("/executions").json() == []
    ok = client.post(
        f"/runs/{run['id']}/approve", json=body, headers={"X-Reviewer-Token": "test-reviewer-token"}
    )
    assert ok.status_code == 200 and ok.json()["status"] == "executed"
    again = client.post(
        f"/runs/{run['id']}/reject", json=body, headers={"X-Reviewer-Token": "test-reviewer-token"}
    )
    assert again.status_code == 409
    assert len(client.get("/executions").json()) == 1
    pending = client.get("/runs?status=pending_approval").json()
    assert pending == []
    assert client.get("/runs/run_nope").status_code == 404
