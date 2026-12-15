"""Typed, read-only tools the planner may call. Inputs are validated with Pydantic and
exported as JSON Schema for LLM tool calling. Side-effecting actions are NOT tools: they are
only run by the executor after the approval gate."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, Field, ValidationError, model_validator

from . import matching
from .data import AS_OF, Dataset
from .models import ReasonCode
from .store import Store

DISPUTE_WINDOW_DAYS = 120  # ILLUSTRATIVE policy value
DUPLICATE_WINDOW_SECONDS = 600


class ToolError(Exception):
    pass


@dataclass
class ToolContext:
    store: Store
    data: Dataset = field(default_factory=Dataset)
    as_of: date = AS_OF


class LookupPaymentIn(BaseModel):
    transaction_id: str = Field(description="Payment transaction id, e.g. txn_2001")


class LookupTicketIn(BaseModel):
    ticket_id: str = Field(description="Support ticket id, e.g. tkt_701")


class SearchCommsIn(BaseModel):
    transaction_id: str | None = Field(default=None, description="Transaction referenced")
    contact: str | None = Field(default=None, description="Customer email or phone")
    query: str | None = Field(default=None, description="Free-text keywords")

    @model_validator(mode="after")
    def at_least_one(self) -> SearchCommsIn:
        if not (self.transaction_id or self.contact or self.query):
            raise ValueError("provide transaction_id, contact or query")
        return self


class MatchCustomerIn(BaseModel):
    name: str | None = None
    email: str | None = None
    phone: str | None = None

    @model_validator(mode="after")
    def has_identifier(self) -> MatchCustomerIn:
        if not (self.email or self.phone or self.name):
            raise ValueError("provide at least one of name, email, phone")
        return self


class RefundEligibilityIn(BaseModel):
    transaction_id: str
    reason_code: ReasonCode
    evidence: dict[str, bool | str] = Field(
        default_factory=dict, description="Evidence flags from the ticket"
    )


class RecallSimilarIn(BaseModel):
    reason_code: ReasonCode
    merchant: str | None = None
    amount_minor: int | None = Field(default=None, ge=0)
    k: int = Field(default=3, ge=1, le=10)


def lookup_payment(ctx: ToolContext, a: LookupPaymentIn) -> dict:
    p = ctx.data.payments.get(a.transaction_id)
    if p is None:
        raise ToolError(f"transaction {a.transaction_id} not found")
    customer = ctx.data.customers.get(p["customer_id"], {})
    return {**p, "customer": customer}


def lookup_ticket(ctx: ToolContext, a: LookupTicketIn) -> dict:
    t = ctx.data.tickets.get(a.ticket_id)
    if t is None:
        raise ToolError(f"ticket {a.ticket_id} not found")
    return dict(t)


def search_comms(ctx: ToolContext, a: SearchCommsIn) -> dict:
    contact = matching.normalize_contact(a.contact)
    words = set(re.findall(r"[a-z0-9]+", (a.query or "").lower()))
    hits = []
    for m in ctx.data.comms:
        if (
            (a.transaction_id and m["transaction_ref"] == a.transaction_id)
            or (contact and matching.normalize_contact(m["contact"]) == contact)
            or (words and words & set(re.findall(r"[a-z0-9]+", m["text"].lower())))
        ):
            hits.append(m)
    return {"count": len(hits), "messages": hits}


def match_customer(ctx: ToolContext, a: MatchCustomerIn) -> dict:
    return matching.match(a.model_dump(), ctx.data.customers)


def compute_refund_eligibility(ctx: ToolContext, a: RefundEligibilityIn) -> dict:
    p = ctx.data.payments.get(a.transaction_id)
    if p is None:
        raise ToolError(f"transaction {a.transaction_id} not found")
    created = datetime.fromisoformat(p["created_at"])
    age = (ctx.as_of - created.date()).days
    refundable = p["amount_minor"] - p.get("refunded_minor", 0)
    out = {
        "transaction_id": p["id"],
        "reason_code": a.reason_code,
        "age_days": age,
        "window_days": DISPUTE_WINDOW_DAYS,
    }

    def result(eligible: bool, decisive: bool, *reasons: str) -> dict:
        return {
            **out,
            "eligible": eligible,
            "decisive": decisive,
            "refundable_minor": refundable if eligible else 0,
            "reasons": list(reasons),
        }

    if refundable <= 0:
        return result(False, True, "already fully refunded")
    if age > DISPUTE_WINDOW_DAYS:
        return result(False, True, f"outside {DISPUTE_WINDOW_DAYS}-day window (age {age} days)")
    ev = a.evidence
    if a.reason_code == "duplicate":
        for other in ctx.data.payments.values():
            if (
                other["id"] != p["id"]
                and other["customer_id"] == p["customer_id"]
                and other["merchant"] == p["merchant"]
                and other["amount_minor"] == p["amount_minor"]
                and abs((datetime.fromisoformat(other["created_at"]) - created).total_seconds())
                <= DUPLICATE_WINDOW_SECONDS
            ):
                return result(True, True, f"duplicate of {other['id']} (same amount/merchant)")
        return result(False, False, "no matching duplicate charge found")
    if a.reason_code == "not_received":
        if ev.get("carrier_delivery_confirmed"):
            signed = ev.get("signed_by")
            return result(
                False,
                True,
                "carrier confirmed delivery" + (f" (signed by {signed})" if signed else ""),
            )
        return result(True, False, "no delivery confirmation on file")
    if a.reason_code == "returned":
        if ev.get("return_received"):
            return result(True, True, "merchant confirmed return received")
        return result(False, False, "return not yet confirmed")
    if a.reason_code == "unrecognised":
        return result(False, False, "verify customer identity and transaction first")
    return result(False, False, "requires manual review of evidence")


def recall_similar_cases(ctx: ToolContext, a: RecallSimilarIn) -> dict:
    cases = ctx.store.similar_cases(a.reason_code, a.merchant, a.amount_minor, a.k)
    return {"count": len(cases), "cases": cases}


@dataclass
class Tool:
    name: str
    description: str
    input_model: type[BaseModel]
    fn: Callable[[ToolContext, Any], dict]

    def json_schema(self) -> dict:
        return clean_schema(self.input_model.model_json_schema())

    def spec(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.json_schema(),
        }


def clean_schema(schema: dict) -> dict:
    """Inline $defs and simplify Optional/anyOf so the schema works across LLM providers."""
    defs = schema.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(defs[node["$ref"].split("/")[-1]])
            if "anyOf" in node:
                non_null = [x for x in node["anyOf"] if x.get("type") != "null"]
                base = walk(non_null[0]) if len(non_null) == 1 else {"type": "string"}
                extra = {
                    k: walk(v) for k, v in node.items() if k not in {"anyOf", "title", "default"}
                }
                return {**base, **extra}
            return {
                k: walk(v)
                for k, v in node.items()
                if k not in {"title", "default", "$defs", "additionalProperties"}
            }
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    return walk(schema)


class ToolRegistry:
    def __init__(self, tools: list[Tool] | None = None):
        self._tools = {t.name: t for t in (tools or DEFAULT_TOOLS)}

    def names(self) -> list[str]:
        return list(self._tools)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def specs(self) -> list[dict]:
        return [t.spec() for t in self._tools.values()]

    def call(self, name: str, args: dict, ctx: ToolContext) -> dict:
        tool = self._tools.get(name)
        if tool is None:
            raise ToolError(f"unknown tool '{name}'")
        try:
            parsed = tool.input_model.model_validate(args)
        except ValidationError as exc:
            raise ToolError(f"invalid arguments for {name}: {exc.errors()[0]['msg']}") from exc
        return tool.fn(ctx, parsed)


DEFAULT_TOOLS = [
    Tool(
        "lookup_payment",
        "Fetch a payment transaction and the payer's profile.",
        LookupPaymentIn,
        lookup_payment,
    ),
    Tool(
        "lookup_ticket",
        "Fetch a support ticket, including evidence flags.",
        LookupTicketIn,
        lookup_ticket,
    ),
    Tool(
        "search_comms",
        "Search customer emails/SMS/chat by transaction, contact or keywords.",
        SearchCommsIn,
        search_comms,
    ),
    Tool(
        "match_customer",
        "Match an identity (name/email/phone) to payment customers; "
        "returns confidence and whether the match is ambiguous.",
        MatchCustomerIn,
        match_customer,
    ),
    Tool(
        "compute_refund_eligibility",
        "Apply the (illustrative) refund policy to a transaction.",
        RefundEligibilityIn,
        compute_refund_eligibility,
    ),
    Tool(
        "recall_similar_cases",
        "Retrieve similar past cases and reviewer decisions from memory.",
        RecallSimilarIn,
        recall_similar_cases,
    ),
]
