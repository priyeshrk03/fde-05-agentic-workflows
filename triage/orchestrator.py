"""Explicit state machine driving a dispute-triage run.

intake -> gathering (planner <-> tools loop) -> proposed -> pending_approval -> approved
-> executed, with rejected / failed as other terminal states. Proposals that need no
approval (non-money, below high-value, confident) go proposed -> executed.
"""

from __future__ import annotations

from .data import AS_OF, Dataset
from .models import CaseInput, PlannerView, Proposal, RunState, Status, ToolCall, now_iso
from .planner import Planner, RuleBasedPlanner
from .policy import approval_reasons
from .store import Store
from .tools import ToolContext, ToolError, ToolRegistry

ALLOWED: dict[Status, set[Status]] = {
    Status.INTAKE: {Status.GATHERING},
    Status.GATHERING: {Status.PROPOSED, Status.FAILED},
    Status.PROPOSED: {Status.PENDING_APPROVAL, Status.EXECUTED},
    Status.PENDING_APPROVAL: {Status.APPROVED, Status.REJECTED},
    Status.APPROVED: {Status.EXECUTED, Status.FAILED},
    Status.EXECUTED: set(),
    Status.REJECTED: set(),
    Status.FAILED: set(),
}


class InvalidTransition(Exception):
    pass


class ApprovalRequired(Exception):
    pass


class RunNotFound(KeyError):
    pass


class Orchestrator:
    def __init__(
        self,
        store: Store,
        planner: Planner | None = None,
        registry: ToolRegistry | None = None,
        *,
        data: Dataset | None = None,
        as_of=AS_OF,
        max_steps: int = 10,
    ):
        self.store = store
        self.planner = planner or RuleBasedPlanner()
        self.registry = registry or ToolRegistry()
        self.ctx = ToolContext(store=store, data=data or Dataset(), as_of=as_of)
        self.max_steps = max_steps

    # ---- state machine ----
    def _transition(self, run: RunState, new: Status, actor: str, **detail) -> None:
        if new not in ALLOWED[run.status]:
            raise InvalidTransition(f"{run.status.value} -> {new.value} is not allowed")
        old = run.status
        run.status = new
        try:
            self.store.save_run(run, expected_status=old)
        except Exception:
            run.status = old
            raise
        self.store.audit(
            run.id, actor, "state.transition", {"from": old.value, "to": new.value, **detail}
        )

    def get(self, run_id: str) -> RunState:
        run = self.store.get_run(run_id)
        if run is None:
            raise RunNotFound(run_id)
        return run

    # ---- public API ----
    def start(self, case: CaseInput, actor: str = "intake") -> RunState:
        run = RunState.new(case, planner=getattr(self.planner, "name", "custom"))
        self.store.create_run(run)
        self.store.audit(run.id, actor, "run.created", case.model_dump())
        self._transition(run, Status.GATHERING, actor)
        return self._drive(run)

    def approve(self, run_id: str, reviewer: str, note: str | None = None) -> RunState:
        run = self.get(run_id)
        if run.status != Status.PENDING_APPROVAL:
            raise InvalidTransition(f"run is {run.status.value}, not pending_approval")
        run.decision = {"decision": "approved", "by": reviewer, "note": note, "at": now_iso()}
        self._transition(run, Status.APPROVED, reviewer, note=note)
        return self._execute(run, actor=reviewer)

    def reject(self, run_id: str, reviewer: str, note: str | None = None) -> RunState:
        run = self.get(run_id)
        if run.status != Status.PENDING_APPROVAL:
            raise InvalidTransition(f"run is {run.status.value}, not pending_approval")
        run.decision = {"decision": "rejected", "by": reviewer, "note": note, "at": now_iso()}
        self._transition(run, Status.REJECTED, reviewer, note=note)
        self._remember(run, outcome="rejected", reviewer=reviewer, note=note)
        return run

    # ---- internals ----
    def _drive(self, run: RunState) -> RunState:
        while run.status == Status.GATHERING:
            if run.steps >= self.max_steps:
                self._propose(
                    run,
                    Proposal(
                        action="escalate",
                        confidence=0.0,
                        rationale=f"Planner did not finish within {self.max_steps} steps.",
                    ),
                )
                break
            run.steps += 1
            view = PlannerView(
                input=run.input,
                observations=run.observations,
                steps=run.steps,
                max_steps=self.max_steps,
            )
            try:
                step = self.planner.next_step(view, self.registry.specs())
            except Exception as exc:  # noqa: BLE001 - any planner failure fails the run safely
                run.error = f"planner error: {exc}"
                self._transition(run, Status.FAILED, "orchestrator", error=run.error)
                return run
            if isinstance(step, ToolCall):
                self._call_tool(run, step)
            else:
                self._propose(run, step)

        if run.status == Status.PROPOSED:
            assert run.proposal is not None
            payment = run.observations.get("lookup_payment") or {}
            case_value = payment.get("amount_minor", 0) if "error" not in payment else 0
            run.approval_reasons = approval_reasons(run.proposal, case_value)
            if run.approval_reasons:
                self._transition(
                    run, Status.PENDING_APPROVAL, "policy", reasons=run.approval_reasons
                )
                self.store.audit(
                    run.id,
                    "policy",
                    "approval.requested",
                    {"reasons": run.approval_reasons, "proposal": run.proposal.model_dump()},
                )
            else:
                self._execute(run, actor="auto-policy")
        return run

    def _call_tool(self, run: RunState, call: ToolCall) -> None:
        try:
            result = self.registry.call(call.name, call.args, self.ctx)
            ok = True
        except ToolError as exc:
            result, ok = {"error": str(exc)}, False
        run.observations[call.name] = result
        run.transcript.append(
            {"step": run.steps, "type": "tool_call", "tool": call.name, "args": call.args, "ok": ok}
        )
        self.store.save_run(run, expected_status=Status.GATHERING)
        self.store.audit(
            run.id, run.planner, "tool.called", {"tool": call.name, "args": call.args, "ok": ok}
        )

    def _guard(self, run: RunState, p: Proposal) -> Proposal:
        """Deterministic guardrails applied to any planner's proposal (LLM or mock)."""
        if p.action != "refund":
            return p.model_copy(update={"amount_minor": 0})
        payment = run.observations.get("lookup_payment") or {}
        if not payment or "error" in payment:
            return Proposal(
                action="escalate",
                confidence=0.0,
                evidence=p.evidence,
                rationale="Guardrail: refund proposed without a verified payment.",
            )
        refundable = payment["amount_minor"] - payment.get("refunded_minor", 0)
        if not 0 < p.amount_minor <= refundable:
            return Proposal(
                action="escalate",
                confidence=0.0,
                evidence=p.evidence,
                rationale=f"Guardrail: refund amount {p.amount_minor} is outside "
                f"the refundable range (0, {refundable}].",
            )
        return p

    def _propose(self, run: RunState, proposal: Proposal) -> None:
        guarded = self._guard(run, proposal)
        run.proposal = guarded
        run.transcript.append(
            {
                "step": run.steps,
                "type": "proposal",
                "proposal": guarded.model_dump(),
                "guardrail_applied": guarded != proposal,
            }
        )
        self._transition(run, Status.PROPOSED, run.planner, action=guarded.action)

    def _execute(self, run: RunState, actor: str) -> RunState:
        """The ONLY place actions run. Refuses anything that has not cleared the gate."""
        auto_ok = run.status == Status.PROPOSED and not run.approval_reasons
        if not (run.status == Status.APPROVED or auto_ok):
            raise ApprovalRequired(f"run {run.id} is {run.status.value}; approval required")
        assert run.proposal is not None
        payment = run.observations.get("lookup_payment") or {}
        # Simulated side effect: a refund instruction or a customer/agent notification.
        run.execution = self.store.record_execution(
            run_id=run.id,
            action=run.proposal.action,
            transaction_id=run.input.transaction_id,
            amount_minor=run.proposal.amount_minor,
            currency=payment.get("currency"),
            executed_by=actor,
        )
        self._transition(run, Status.EXECUTED, actor, action=run.proposal.action)
        self._remember(
            run,
            outcome="executed",
            reviewer=(run.decision or {}).get("by"),
            note=(run.decision or {}).get("note"),
        )
        return run

    def _remember(
        self, run: RunState, outcome: str, reviewer: str | None, note: str | None
    ) -> None:
        elig = run.observations.get("compute_refund_eligibility") or {}
        ticket = run.observations.get("lookup_ticket") or {}
        payment = run.observations.get("lookup_payment") or {}
        self.store.remember_case(
            run_id=run.id,
            reason_code=elig.get("reason_code") or run.input.reason_code or "other",
            merchant=payment.get("merchant"),
            amount_minor=payment.get("amount_minor", 0),
            action=run.proposal.action if run.proposal else "none",
            outcome=outcome,
            reviewer=reviewer,
            note=note,
            summary=ticket.get("subject") or run.input.customer_message,
        )
