# FDE-05 · Agentic Workflows: Dispute-Triage Agent with Human Approvals

> Part of **Priyesh Singh's Forward Deployed Engineer (FDE) learning portfolio**: project **5 of 7**.
> Portfolio index: https://github.com/priyeshrk03/fde-portfolio
>
> Scoped from the course: Agentic AI – Complete Course for Beginners, freeCodeCamp (https://www.youtube.com/watch?v=Zy7EXDONlTY).
> I used the course only to decide scope. None of its code is copied here; the orchestration is written from scratch.

This project is an AI workflow that triages **merchant payment disputes**. A planner gathers evidence by calling typed tools. It draws on **short-term run state** and **persistent memory** of past reviewer decisions, then proposes a resolution. Anything that moves money, is high-value or is low-confidence **stops at a human approval gate**, and nothing executes until a reviewer approves it. It runs fully offline with a deterministic mock planner. Claude, Gemini and OpenAI adapters are included and can be enabled with an env var.

## The problem

Dispute agents copy data by hand between the payment processor, the ticketing tool and email/SMS. The same customer appears with different emails or phone formats, and sometimes with **two accounts**. That is how refunds get pinned to the wrong transaction. An agent can do the evidence gathering. What has to stay with a human is the decision to move money. This project shows that split: automate the investigation, gate the action.

## Architecture

```mermaid
flowchart TB
    subgraph Entry
        CLI[CLI<br/>python -m triage.cli]
        API[FastAPI<br/>/runs /approve /reject]
    end
    subgraph Orchestrator["Orchestrator: explicit state machine"]
        SM[[intake → gathering → proposed → pending_approval → approved → executed]]
        GUARD[Guardrails<br/>refund ≤ refundable, payment verified]
        POLICY[Approval policy<br/>moves_money · high_value · low_confidence]
        EXEC[Executor<br/>runs ONLY after approval / safe auto-path]
    end
    subgraph Planner["Planner interface (LLM_PROVIDER)"]
        MOCK[RuleBasedPlanner<br/>default, deterministic]
        CL[Claude adapter]
        GE[Gemini adapter]
        OA[OpenAI adapter]
    end
    subgraph Tools["Typed read-only tools (Pydantic → JSON Schema)"]
        T1[lookup_payment]
        T2[lookup_ticket]
        T3[search_comms]
        T4[match_customer]
        T5[compute_refund_eligibility]
        T6[recall_similar_cases]
    end
    DB[(SQLite<br/>runs state · audit · past_cases memory · executed_actions ledger)]
    DATA[(ILLUSTRATIVE payments,<br/>tickets, comms)]

    CLI & API --> SM
    SM <--> Planner
    SM --> Tools --> DATA
    T6 --> DB
    SM --> GUARD --> POLICY
    POLICY -- needs approval --> DB
    API -- reviewer approves --> EXEC
    POLICY -- safe auto-path --> EXEC
    EXEC --> DB
```

```mermaid
stateDiagram-v2
    [*] --> intake
    intake --> gathering
    gathering --> gathering: planner calls a tool
    gathering --> proposed: propose_resolution
    gathering --> failed: planner error
    proposed --> pending_approval: moves money / high value / low confidence
    proposed --> executed: non-money, confident, low value
    pending_approval --> approved: reviewer approves
    pending_approval --> rejected: reviewer rejects
    approved --> executed
    executed --> [*]
    rejected --> [*]
    failed --> [*]
```

## Components

| Concern | Where | Notes |
|---|---|---|
| **Orchestration** | `triage/orchestrator.py` | An explicit `ALLOWED` transition table. Every transition is a compare-and-swap on the run's status in SQLite and is written to the audit log. The planner⇄tool loop has a step budget, after which the run escalates to a human. |
| **Tools** | `triage/tools.py` | Pydantic-typed inputs, exported as JSON Schema for LLM tool calling. All tools are **read-only**. Money movement is not a tool, so the planner cannot call it. Bad arguments or unknown tools come back to the planner as error observations. |
| **Memory** | `triage/store.py` | *Short-term*: the run's observations and transcript, persisted with the run so a paused case survives a restart. *Long-term*: `past_cases` holds every executed or rejected case with the reviewer and note. The `recall_similar_cases` tool and `GET /memory/similar` retrieve them by reason code, ranked by merchant match and amount closeness. Three seed cases are marked `illustrative_seed`. |
| **Human approval** | `triage/policy.py`, API, CLI | A run pauses in `pending_approval` with explicit reasons. `POST /runs/{id}/approve` or `/reject` needs `X-Reviewer-Token`. `_execute` refuses any run that hasn't cleared the gate, and the ledger has `UNIQUE(run_id)`, so a double approval can't refund twice. |
| **Guardrails** | `Orchestrator._guard` | Apply to every planner, LLM or mock. A refund needs a verified payment and an amount in `(0, refundable]`. Anything else becomes an `escalate` with confidence 0, which is always gated. |
| **LLM layer** | `triage/planner.py`, `triage/llm.py` | A `Planner` protocol with `next_step(view, tools) -> ToolCall | Proposal`. `RuleBasedPlanner` is the default. The adapters call the Anthropic Messages, Gemini `generateContent` and OpenAI Chat Completions APIs over raw HTTPS with forced tool choice. Pick one with `LLM_PROVIDER`. |
| **Audit trail** | `audit` table, `GET /runs/{id}/audit` | Records run creation, every tool call (with args), every state transition, approval requests (with reasons and proposal) and reviewer decisions. |

### What the illustrative cases do (mock planner)

These are the actual outputs of `python -m triage.cli demo` on the bundled ILLUSTRATIVE data. They are not measurements on real disputes.

| Case | Evidence found | Proposal | Gate |
|---|---|---|---|
| `txn_2001` + `tkt_701` | Return confirmed; email matches across systems | refund 49.99 | pending: `moves_money` |
| `txn_2002` + `tkt_702` | Carrier confirmed signed delivery; a similar past refund was rejected | decline | pending: `high_value` |
| `txn_2003` + `tkt_703` | Duplicate of `txn_2004` one minute apart | refund 25.99 | pending: `moves_money` |
| `txn_2005` + `tkt_704` | Phone shared by two accounts → **ambiguous identity** | request_more_info | pending: `low_confidence` |
| `txn_2006` + `tkt_705` | Outside the 120-day window | decline | **auto-executed** (non-money, confident, low value) |

Confidence values from the mock planner are routing heuristics. They are **not calibrated probabilities**.

## How to run

Requires Python 3.11+. No API keys needed.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt

# CLI
python -m triage.cli demo                 # run all illustrative cases
python -m triage.cli pending              # list runs waiting for a reviewer
python -m triage.cli show <run_id>        # state, transcript, audit trail
python -m triage.cli approve <run_id> --reviewer alice --note "return confirmed"
python -m triage.cli reject  <run_id> --reviewer alice --note "need receipt"

# API (OpenAPI docs at http://127.0.0.1:8000/docs)
export REVIEWER_TOKEN=change-me
uvicorn triage.api:create_app --factory --reload
curl -s -X POST localhost:8000/runs -H 'Content-Type: application/json' \
  -d '{"transaction_id":"txn_2001","ticket_id":"tkt_701"}'
curl -s -X POST localhost:8000/runs/<run_id>/approve -H "X-Reviewer-Token: $REVIEWER_TOKEN" \
  -H 'Content-Type: application/json' -d '{"reviewer":"alice","note":"ok"}'
```

### Using a real LLM (optional)

```bash
export LLM_PROVIDER=anthropic   ANTHROPIC_API_KEY=...   # optional ANTHROPIC_MODEL
export LLM_PROVIDER=gemini      GEMINI_API_KEY=...      # optional GEMINI_MODEL
export LLM_PROVIDER=openai      OPENAI_API_KEY=...      # optional OPENAI_MODEL
```

If a provider is selected but its key is missing, the app stops with a clear error instead of silently switching to the mock planner. Keys are read from the environment only. Never commit them.

### Tests and lint

```bash
ruff check . && ruff format --check .
pytest -q
```

The tests cover tool behaviour (lookups, contact normalisation, ambiguous matching, every eligibility rule, argument validation), state transitions (gated and auto paths, invalid transitions, transcript and audit), the approval gate (nothing executes before approval, exactly-once execution, the rejection path, high-value and low-confidence gating, reviewer-token checks), memory (restart survival, remembered reviewer decisions, memory changing later proposals, ranking), the mock planner (determinism, wrong-account detection), LLM adapters against canned responses, misbehaving planners (unknown tool, oversized refund, step budget, provider failure), and the CLI. CI runs lint and tests on every push.

## Design decisions

- **The state machine lives in code, not in the LLM.** The model chooses which evidence to gather and what to propose. Transitions, gating and execution are deterministic Python, so a hallucinated tool call can't move money.
- **Read-only tools, a separate executor.** Side effects are reachable only through `_execute`, which checks approval state. The ledger's unique constraint is a second line of defence.
- **Stateless planner turns.** Each step sends the case and all observations so far, rather than provider-specific chat history. That keeps the adapters small and interchangeable and makes runs resumable from the database. The cost is a longer prompt on every step.
- **Memory is a tool.** Past reviewer decisions are retrieved through `recall_similar_cases`, the same way as any other evidence, so their influence on a proposal shows up in the transcript.
- **Fail closed.** Planner errors end in `failed` with no action taken. Step-budget exhaustion and guardrail hits become confidence-0 escalations, which always need a human.
- **No SDK dependencies for LLMs.** The adapters use `httpx` and the providers' documented REST shapes, which keeps installs light and lets the adapters be tested offline.

## Limitations (honest)

- **All data is ILLUSTRATIVE**: seven fictional transactions, five tickets, four messages and three seeded memory entries. The refund policy (120-day window, 500.00 high-value threshold, 0.75 auto-confidence) is made up for the demo.
- **The LLM adapters have not been run against live APIs in this repo.** They are tested only against canned responses in the documented formats. Default model names may need updating, and provider schema quirks (especially Gemini's subset of JSON Schema) may need adjustment. No quality or accuracy numbers are claimed for any planner.
- Similar-case retrieval is keyword/rule-based (reason code, merchant, amount), not semantic embeddings.
- Reviewer authentication is a single shared token. A real deployment needs per-user identity (see project 3 for JWT/RBAC), separation of duties, and approval expiry.
- Executed actions are **simulated** (ledger rows). Nothing calls a real payment processor.
- SQLite with a process-wide lock suits a single instance. Use Postgres and a job queue for concurrency.

## License

MIT. See [LICENSE](LICENSE).
