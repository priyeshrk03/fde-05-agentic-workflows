"""Approval policy: which proposals must pause for a human reviewer."""

from __future__ import annotations

from .models import Proposal

MONEY_MOVING_ACTIONS = frozenset({"refund"})
HIGH_VALUE_MINOR = 50_000  # 500.00 in the transaction currency (ILLUSTRATIVE threshold)
MIN_AUTO_CONFIDENCE = 0.75


def approval_reasons(proposal: Proposal, case_value_minor: int) -> list[str]:
    reasons = []
    if proposal.action in MONEY_MOVING_ACTIONS:
        reasons.append("moves_money")
    if max(case_value_minor, proposal.amount_minor) >= HIGH_VALUE_MINOR:
        reasons.append("high_value")
    if proposal.confidence < MIN_AUTO_CONFIDENCE:
        reasons.append("low_confidence")
    return reasons
