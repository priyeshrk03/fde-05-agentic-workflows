"""LLM planner adapters (Anthropic Claude, Google Gemini, OpenAI) using raw HTTPS tool calling.

Each step sends the case + evidence gathered so far and the tool schemas, and forces the
model to answer with exactly one tool call: either a read-only evidence tool or
`propose_resolution`. The model can never execute actions; the orchestrator's approval gate
and guardrails still apply. These adapters are unit-tested against canned responses only.
"""

from __future__ import annotations

import json
import os

import httpx

from .models import PlannerStep, PlannerView, Proposal, ToolCall
from .planner import Planner, PlannerError, RuleBasedPlanner
from .tools import clean_schema

SYSTEM_PROMPT = (
    "You triage merchant payment disputes. Gather evidence with the read-only tools "
    "(payment, ticket, comms, customer match, refund eligibility, similar past cases), "
    "then call propose_resolution exactly once. Never propose a refund larger than the "
    "refundable amount. If customer identity is ambiguous or does not match the payer, "
    "propose request_more_info. A human reviewer approves anything that moves money. "
    "Call exactly one tool per turn."
)

PROPOSE_TOOL = {
    "name": "propose_resolution",
    "description": "Finish evidence gathering and propose a resolution for human/policy review.",
    "parameters": clean_schema(Proposal.model_json_schema()),
}
PROPOSE_TOOL["parameters"]["properties"].pop("kind", None)
PROPOSE_TOOL["parameters"]["required"] = ["action", "confidence", "rationale"]


def _user_message(view: PlannerView) -> str:
    return json.dumps(
        {
            "case": view.input.model_dump(),
            "observations": view.observations,
            "steps_used": view.steps,
            "max_steps": view.max_steps,
        },
        default=str,
    )


def _to_step(name: str, args: dict) -> PlannerStep:
    if name == "propose_resolution":
        try:
            return Proposal.model_validate(args)
        except Exception as exc:  # noqa: BLE001
            raise PlannerError(f"invalid proposal from model: {exc}") from exc
    return ToolCall(name=name, args=args or {})


class _HTTPPlanner:
    name = "base"

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout_s: float = 60.0,
    ):
        self.api_key = api_key
        self.model = model
        self._client = httpx.Client(transport=transport, timeout=timeout_s)

    def _all_tools(self, tools: list[dict]) -> list[dict]:
        return [*tools, PROPOSE_TOOL]

    def request(self, view: PlannerView, tools: list[dict]) -> tuple[str, dict, dict]:
        raise NotImplementedError

    def parse(self, data: dict) -> PlannerStep:
        raise NotImplementedError

    def next_step(self, view: PlannerView, tools: list[dict]) -> PlannerStep:
        url, headers, body = self.request(view, tools)
        try:
            resp = self._client.post(url, headers=headers, json=body)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise PlannerError(f"{self.name} request failed: {exc}") from exc
        return self.parse(resp.json())


class AnthropicPlanner(_HTTPPlanner):
    name = "anthropic"

    def request(self, view, tools):
        body = {
            "model": self.model,
            "max_tokens": 1024,
            "system": SYSTEM_PROMPT,
            "tools": [
                {
                    "name": t["name"],
                    "description": t["description"],
                    "input_schema": t["parameters"],
                }
                for t in self._all_tools(tools)
            ],
            "tool_choice": {"type": "any"},
            "messages": [{"role": "user", "content": _user_message(view)}],
        }
        headers = {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"}
        return "https://api.anthropic.com/v1/messages", headers, body

    def parse(self, data):
        for block in data.get("content", []):
            if block.get("type") == "tool_use":
                return _to_step(block["name"], block.get("input") or {})
        raise PlannerError("anthropic response contained no tool_use block")


class OpenAIPlanner(_HTTPPlanner):
    name = "openai"

    def request(self, view, tools):
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": _user_message(view)},
            ],
            "tools": [{"type": "function", "function": t} for t in self._all_tools(tools)],
            "tool_choice": "required",
        }
        headers = {"Authorization": f"Bearer {self.api_key}"}
        return "https://api.openai.com/v1/chat/completions", headers, body

    def parse(self, data):
        try:
            call = data["choices"][0]["message"]["tool_calls"][0]["function"]
            return _to_step(call["name"], json.loads(call.get("arguments") or "{}"))
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
            raise PlannerError("openai response contained no usable tool call") from exc


class GeminiPlanner(_HTTPPlanner):
    name = "gemini"

    def request(self, view, tools):
        body = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": _user_message(view)}]}],
            "tools": [{"functionDeclarations": self._all_tools(tools)}],
            "toolConfig": {"functionCallingConfig": {"mode": "ANY"}},
        }
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        )
        return url, {"x-goog-api-key": self.api_key}, body

    def parse(self, data):
        for cand in data.get("candidates", []):
            for part in cand.get("content", {}).get("parts", []):
                if "functionCall" in part:
                    fc = part["functionCall"]
                    return _to_step(fc["name"], fc.get("args") or {})
        raise PlannerError("gemini response contained no functionCall")


PROVIDERS = {
    "anthropic": (AnthropicPlanner, "ANTHROPIC_API_KEY", "ANTHROPIC_MODEL", "claude-sonnet-4-5"),
    "gemini": (GeminiPlanner, "GEMINI_API_KEY", "GEMINI_MODEL", "gemini-2.5-flash"),
    "openai": (OpenAIPlanner, "OPENAI_API_KEY", "OPENAI_MODEL", "gpt-4.1-mini"),
}


class PlannerConfigError(ValueError):
    pass


def make_planner(
    provider: str | None = None,
    *,
    env: dict | None = None,
    transport: httpx.BaseTransport | None = None,
) -> Planner:
    """Build the planner selected by LLM_PROVIDER (default: deterministic mock)."""
    env = os.environ if env is None else env
    provider = (provider or env.get("LLM_PROVIDER") or "mock").strip().lower()
    if provider == "mock":
        return RuleBasedPlanner()
    if provider not in PROVIDERS:
        raise PlannerConfigError(
            f"unknown LLM_PROVIDER '{provider}' (choose mock, {', '.join(PROVIDERS)})"
        )
    cls, key_var, model_var, default_model = PROVIDERS[provider]
    key = env.get(key_var)
    if not key:
        raise PlannerConfigError(
            f"LLM_PROVIDER={provider} requires {key_var}; "
            "unset LLM_PROVIDER to use the mock planner"
        )
    return cls(key, env.get(model_var) or default_model, transport=transport)
