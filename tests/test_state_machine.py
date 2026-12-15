import pytest

from triage.models import CaseInput, Status
from triage.orchestrator import ALLOWED, InvalidTransition


def transitions(store, run_id):
    return [
        (e["detail"]["from"], e["detail"]["to"])
        for e in store.get_audit(run_id)
        if e["event"] == "state.transition"
    ]


def test_terminal_states_have_no_exits():
    for s in (Status.EXECUTED, Status.REJECTED, Status.FAILED):
        assert ALLOWED[s] == set()
    assert Status.EXECUTED not in ALLOWED[Status.PENDING_APPROVAL]  # must pass through approved


def test_gated_path_stops_at_pending_approval(orch, store):
    run = orch.start(CaseInput(transaction_id="txn_2001", ticket_id="tkt_701"))
    assert run.status == Status.PENDING_APPROVAL
    assert transitions(store, run.id) == [
        ("intake", "gathering"),
        ("gathering", "proposed"),
        ("proposed", "pending_approval"),
    ]
    orch.approve(run.id, "alice")
    assert transitions(store, run.id)[-2:] == [
        ("pending_approval", "approved"),
        ("approved", "executed"),
    ]


def test_auto_path_goes_proposed_to_executed(orch, store):
    run = orch.start(CaseInput(transaction_id="txn_2006", ticket_id="tkt_705"))
    assert run.status == Status.EXECUTED
    assert run.proposal.action == "decline" and run.approval_reasons == []
    assert transitions(store, run.id)[-1] == ("proposed", "executed")


def test_invalid_transition_rejected(orch):
    run = orch.start(CaseInput(transaction_id="txn_2006", ticket_id="tkt_705"))
    with pytest.raises(InvalidTransition):
        orch._transition(run, Status.GATHERING, "test")
    with pytest.raises(InvalidTransition):
        orch.approve(run.id, "alice")  # executed run cannot be approved


def test_tool_calls_are_recorded_in_transcript_and_audit(orch, store):
    run = orch.start(CaseInput(transaction_id="txn_2003", ticket_id="tkt_703"))
    tools = [t["tool"] for t in run.transcript if t["type"] == "tool_call"]
    assert tools == [
        "lookup_payment",
        "lookup_ticket",
        "search_comms",
        "match_customer",
        "compute_refund_eligibility",
        "recall_similar_cases",
    ]
    assert sum(e["event"] == "tool.called" for e in store.get_audit(run.id)) == 6
