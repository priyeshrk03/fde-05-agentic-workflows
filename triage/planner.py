"""Planner interface and the deterministic rule-based (mock) planner used by default."""

from __future__ import annotations

import re
from typing import Protocol

from .models import PlannerStep, PlannerView, Proposal, ToolCall


class PlannerError(Exception):
    pass


class Planner(Protocol):
    name: str

    def next_step(self, view: PlannerView, tools: list[dict]) -> PlannerStep: ...


REASON_PATTERNS = [
    ("duplicate", r"\b(twice|duplicate|double|two identical)\b"),
    ("not_received", r"(never arrived|not received|didn't arrive|did not arrive)"),
    ("returned", r"\b(returned|return shipped)\b"),
    ("unrecognised", r"(don't recogni[sz]e|do not recogni[sz]e|unrecogni[sz]ed|who charged)"),
    ("damaged", r"\b(damaged|broken|torn)\b"),
]


def infer_reason(*texts: str | None) -> str:
    blob = " ".join(t for t in texts if t).lower()
    for code, pattern in REASON_PATTERNS:
        if re.search(pattern, blob):
            return code
    return "other"


def _ok(obs: dict | None) -> dict | None:
    return obs if obs and "error" not in obs else None


class RuleBasedPlanner:
    """Deterministic planner: fixed evidence-gathering order, then rule-based proposal.

    Its confidence values are heuristics for routing (approve vs auto), not calibrated
    probabilities.
    """

    name = "mock"

    def next_step(self, view: PlannerView, tools: list[dict]) -> PlannerStep:
        case, obs = view.input, view.observations
        if "lookup_payment" not in obs:
            return ToolCall(name="lookup_payment", args={"transaction_id": case.transaction_id})
        payment = _ok(obs["lookup_payment"])
        if payment is None:
            return Proposal(
                action="escalate",
                confidence=0.3,
                rationale=f"Could not load the transaction: {obs['lookup_payment'].get('error')}",
            )
        if case.ticket_id and "lookup_ticket" not in obs:
            return ToolCall(name="lookup_ticket", args={"ticket_id": case.ticket_id})
        ticket = _ok(obs.get("lookup_ticket")) or {}

        identity = {
            "name": ticket.get("requester_name"),
            "email": ticket.get("requester_email"),
            "phone": ticket.get("requester_phone"),
        }
        if case.customer_contact:
            key = "email" if "@" in case.customer_contact else "phone"
            identity[key] = identity[key] or case.customer_contact
        if "search_comms" not in obs:
            contact = identity["email"] or identity["phone"]
            args = {"transaction_id": case.transaction_id}
            if contact:
                args["contact"] = contact
            return ToolCall(name="search_comms", args=args)
        if "match_customer" not in obs:
            if not any(identity.values()):
                msgs = (_ok(obs.get("search_comms")) or {}).get("messages", [])
                contact = msgs[0]["contact"] if msgs else None
                if contact:
                    identity["email" if "@" in contact else "phone"] = contact
            if not any(identity.values()):
                return Proposal(
                    action="request_more_info",
                    confidence=0.5,
                    rationale="No customer identity available to verify the payer.",
                )
            return ToolCall(name="match_customer", args={k: v for k, v in identity.items() if v})
        reason = case.reason_code or infer_reason(
            ticket.get("subject"), ticket.get("body"), case.customer_message
        )
        if "compute_refund_eligibility" not in obs:
            return ToolCall(
                name="compute_refund_eligibility",
                args={
                    "transaction_id": case.transaction_id,
                    "reason_code": reason,
                    "evidence": ticket.get("evidence", {}),
                },
            )
        if "recall_similar_cases" not in obs:
            return ToolCall(
                name="recall_similar_cases",
                args={
                    "reason_code": reason,
                    "merchant": payment["merchant"],
                    "amount_minor": payment["amount_minor"],
                },
            )
        return self._propose(payment, obs)

    def _propose(self, payment: dict, obs: dict) -> Proposal:
        match = _ok(obs["match_customer"]) or {"ambiguous": True, "confidence": 0.0}
        elig = _ok(obs["compute_refund_eligibility"])
        similar = (_ok(obs["recall_similar_cases"]) or {}).get("cases", [])
        evidence = [f"payment {payment['id']}"]
        if elig is None:
            return Proposal(
                action="escalate",
                confidence=0.3,
                evidence=evidence,
                rationale="Eligibility could not be computed.",
            )
        evidence += elig["reasons"]

        if match.get("ambiguous"):
            return Proposal(
                action="request_more_info",
                confidence=0.4,
                evidence=evidence,
                rationale="Customer identity is ambiguous across accounts "
                f"({', '.join(c['customer_id'] for c in match['candidates'][:2])}); "
                "verify which account made the payment before acting.",
            )
        if match.get("best_customer_id") != payment["customer_id"]:
            return Proposal(
                action="request_more_info",
                confidence=0.4,
                evidence=evidence,
                rationale=f"Requester matched {match.get('best_customer_id')} but the payment "
                f"belongs to {payment['customer_id']}; possible wrong-transaction link.",
            )

        conf = float(match["confidence"])
        if elig["eligible"]:
            conf *= 1.0 if elig["decisive"] else 0.8
            rejected = [
                c for c in similar if c["action"] == "refund" and c["outcome"] == "rejected"
            ]
            note = ""
            if similar and len(rejected) > len(similar) / 2:
                conf -= 0.15
                note = f" Note: {len(rejected)}/{len(similar)} similar past refunds were rejected."
            return Proposal(
                action="refund",
                amount_minor=elig["refundable_minor"],
                confidence=round(max(conf, 0.0), 2),
                evidence=evidence,
                rationale=f"Eligible: {'; '.join(elig['reasons'])}.{note}",
            )
        if elig["decisive"]:
            return Proposal(
                action="decline",
                confidence=round(0.9 * conf, 2),
                evidence=evidence,
                rationale=f"Not eligible: {'; '.join(elig['reasons'])}.",
            )
        return Proposal(
            action="request_more_info",
            confidence=0.6,
            evidence=evidence,
            rationale=f"Insufficient evidence: {'; '.join(elig['reasons'])}.",
        )
