import json

import httpx
import pytest

from triage.llm import (
    AnthropicPlanner,
    GeminiPlanner,
    OpenAIPlanner,
    PlannerConfigError,
    make_planner,
)
from triage.models import CaseInput, PlannerView, Proposal, Status, ToolCall
from triage.orchestrator import Orchestrator
from triage.planner import RuleBasedPlanner, infer_reason
from triage.tools import ToolRegistry

VIEW = PlannerView(
    input=CaseInput(transaction_id="txn_2001", ticket_id="tkt_701"),
    observations={},
    steps=1,
    max_steps=10,
)
SPECS = ToolRegistry().specs()


@pytest.mark.parametrize(
    "text,code",
    [
        ("I was charged twice", "duplicate"),
        ("parcel never arrived", "not_received"),
        ("I returned it", "returned"),
        ("I don't recognise this", "unrecognised"),
        ("arrived damaged", "damaged"),
        ("hello", "other"),
    ],
)
def test_infer_reason(text, code):
    assert infer_reason(text) == code


def test_mock_planner_is_deterministic(orch):
    a = orch.start(CaseInput(transaction_id="txn_2001", ticket_id="tkt_701"))
    b = orch.start(CaseInput(transaction_id="txn_2001", ticket_id="tkt_701"))
    assert a.proposal == b.proposal
    assert a.proposal.action == "refund" and a.proposal.confidence == 0.95
    assert RuleBasedPlanner().next_step(VIEW, SPECS) == ToolCall(
        name="lookup_payment", args={"transaction_id": "txn_2001"}
    )


def test_mock_planner_flags_wrong_account(orch):
    # Daniel's ticket attached to Asha's transaction -> identity mismatch, no refund.
    run = orch.start(CaseInput(transaction_id="txn_2001", ticket_id="tkt_703"))
    assert run.proposal.action == "request_more_info"
    assert "wrong-transaction" in run.proposal.rationale


def test_make_planner_selection():
    assert make_planner(env={}).name == "mock"
    assert make_planner(env={"LLM_PROVIDER": "openai", "OPENAI_API_KEY": "k"}).name == "openai"
    with pytest.raises(PlannerConfigError, match="ANTHROPIC_API_KEY"):
        make_planner(env={"LLM_PROVIDER": "anthropic"})
    with pytest.raises(PlannerConfigError, match="unknown"):
        make_planner(env={"LLM_PROVIDER": "llama"})


def _capture(response_json):
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["headers"] = request.headers
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=response_json)

    return httpx.MockTransport(handler), seen


def test_anthropic_adapter_request_and_parse():
    transport, seen = _capture(
        {
            "content": [
                {"type": "text", "text": "Looking up the payment."},
                {
                    "type": "tool_use",
                    "id": "t1",
                    "name": "lookup_payment",
                    "input": {"transaction_id": "txn_2001"},
                },
            ]
        }
    )
    step = AnthropicPlanner("k", "claude-test", transport=transport).next_step(VIEW, SPECS)
    assert step == ToolCall(name="lookup_payment", args={"transaction_id": "txn_2001"})
    assert seen["headers"]["x-api-key"] == "k"
    names = [t["name"] for t in seen["body"]["tools"]]
    assert "propose_resolution" in names and seen["body"]["tool_choice"] == {"type": "any"}


def test_openai_adapter_parses_proposal():
    args = {"action": "refund", "amount_minor": 4999, "confidence": 0.9, "rationale": "r"}
    transport, seen = _capture(
        {
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                "type": "function",
                                "function": {
                                    "name": "propose_resolution",
                                    "arguments": json.dumps(args),
                                },
                            }
                        ]
                    }
                }
            ]
        }
    )
    step = OpenAIPlanner("k", "gpt-test", transport=transport).next_step(VIEW, SPECS)
    assert isinstance(step, Proposal) and step.amount_minor == 4999
    assert seen["headers"]["authorization"] == "Bearer k"
    assert seen["body"]["tool_choice"] == "required"


def test_gemini_adapter_parses_function_call():
    transport, seen = _capture(
        {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "functionCall": {
                                    "name": "lookup_ticket",
                                    "args": {"ticket_id": "tkt_701"},
                                }
                            }
                        ]
                    }
                }
            ]
        }
    )
    step = GeminiPlanner("k", "gemini-test", transport=transport).next_step(VIEW, SPECS)
    assert step == ToolCall(name="lookup_ticket", args={"ticket_id": "tkt_701"})
    assert seen["url"].endswith("/models/gemini-test:generateContent")
    assert seen["headers"]["x-goog-api-key"] == "k"


class ScriptedPlanner:
    """Simulates a misbehaving LLM planner."""

    name = "scripted"

    def __init__(self, steps):
        self.steps = list(steps)

    def next_step(self, view, tools):
        step = (
            self.steps.pop(0)
            if self.steps
            else ToolCall(name="lookup_payment", args={"transaction_id": "txn_2001"})
        )
        if isinstance(step, Exception):
            raise step
        return step


def test_unknown_tool_is_reported_not_executed(store):
    o = Orchestrator(
        store,
        ScriptedPlanner(
            [
                ToolCall(name="issue_refund", args={"amount_minor": 999999}),
                Proposal(action="escalate", confidence=0.9, rationale="done"),
            ]
        ),
    )
    run = o.start(CaseInput(transaction_id="txn_2001"))
    assert "unknown tool" in run.observations["issue_refund"]["error"]
    assert store.executions()[0]["action"] == "escalate"  # non-money, confident -> auto


def test_guardrail_blocks_excessive_refund(store):
    o = Orchestrator(
        store,
        ScriptedPlanner(
            [
                ToolCall(name="lookup_payment", args={"transaction_id": "txn_2001"}),
                Proposal(action="refund", amount_minor=999999, confidence=0.99, rationale="yolo"),
            ]
        ),
    )
    run = o.start(CaseInput(transaction_id="txn_2001"))
    assert run.proposal.action == "escalate" and "Guardrail" in run.proposal.rationale
    assert run.status == Status.PENDING_APPROVAL and store.executions() == []


def test_step_budget_and_planner_failure(store):
    looping = Orchestrator(store, ScriptedPlanner([]), max_steps=3)
    run = looping.start(CaseInput(transaction_id="txn_2001"))
    assert run.proposal.action == "escalate" and run.steps == 3
    assert run.status == Status.PENDING_APPROVAL  # confidence 0 -> gated
    broken = Orchestrator(store, ScriptedPlanner([RuntimeError("provider down")]))
    failed = broken.start(CaseInput(transaction_id="txn_2001"))
    assert failed.status == Status.FAILED and "provider down" in failed.error
