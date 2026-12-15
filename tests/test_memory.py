from triage.models import CaseInput, Status
from triage.orchestrator import Orchestrator
from triage.store import Store


def test_seed_memory_is_marked_illustrative(store):
    cases = store.similar_cases("returned", "Acme Outdoor", 4999)
    assert cases and all(c["illustrative_seed"] for c in cases)


def test_paused_run_survives_restart(db_path):
    s1 = Store(db_path)
    run = Orchestrator(s1).start(CaseInput(transaction_id="txn_2001", ticket_id="tkt_701"))
    s1.close()
    s2 = Store(db_path)  # new process / restart
    o2 = Orchestrator(s2)
    loaded = o2.get(run.id)
    assert loaded.status == Status.PENDING_APPROVAL
    assert "compute_refund_eligibility" in loaded.observations  # short-term state persisted
    assert o2.approve(run.id, "alice").status == Status.EXECUTED
    s2.close()


def test_reviewer_decisions_are_remembered_and_retrievable(db_path):
    s1 = Store(db_path)
    o1 = Orchestrator(s1)
    run = o1.start(CaseInput(transaction_id="txn_2001", ticket_id="tkt_701"))
    o1.reject(run.id, "alice", "receipt missing")
    s1.close()
    s2 = Store(db_path)
    similar = s2.similar_cases("returned", "Acme Outdoor", 4999, k=5)
    mine = [c for c in similar if c["run_id"] == run.id]
    assert mine and mine[0]["outcome"] == "rejected" and mine[0]["reviewer"] == "alice"
    assert mine[0]["note"] == "receipt missing"
    s2.close()


def test_memory_influences_later_proposals(orch, store):
    # Two prior rejected 'returned' refunds at the same merchant outweigh the seeded approval.
    for _ in range(2):
        r = orch.start(CaseInput(transaction_id="txn_2001", ticket_id="tkt_701"))
        orch.reject(r.id, "alice", "policy change")
    run = orch.start(CaseInput(transaction_id="txn_2001", ticket_id="tkt_701"))
    assert run.proposal.action == "refund"
    assert run.proposal.confidence < 0.95
    assert "similar past refunds were rejected" in run.proposal.rationale


def test_similarity_ranking(store):
    store.remember_case(
        run_id="r1",
        reason_code="duplicate",
        merchant="Other Co",
        amount_minor=100000,
        action="refund",
        outcome="executed",
        reviewer="x",
        note=None,
        summary=None,
    )
    ranked = store.similar_cases("duplicate", "Fabrikam Streaming", 2599)
    assert ranked[0]["merchant"] == "Fabrikam Streaming"
    assert ranked[0]["similarity"] > ranked[1]["similarity"]
