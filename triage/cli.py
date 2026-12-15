"""Command-line interface.

python -m triage.cli demo                       # run every ILLUSTRATIVE case
python -m triage.cli run txn_2001 --ticket tkt_701
python -m triage.cli pending
python -m triage.cli show RUN_ID
python -m triage.cli approve RUN_ID --reviewer alice --note "return confirmed"
python -m triage.cli reject RUN_ID --reviewer alice --note "need receipt"
"""

from __future__ import annotations

import argparse
import json
import sys

from .models import CaseInput, RunState
from .orchestrator import InvalidTransition, RunNotFound
from .service import build_orchestrator

DEMO_CASES = [
    CaseInput(transaction_id="txn_2001", ticket_id="tkt_701"),
    CaseInput(transaction_id="txn_2002", ticket_id="tkt_702"),
    CaseInput(transaction_id="txn_2003", ticket_id="tkt_703"),
    CaseInput(transaction_id="txn_2005", ticket_id="tkt_704"),
    CaseInput(transaction_id="txn_2006", ticket_id="tkt_705"),
]


def _summary(run: RunState) -> str:
    p = run.proposal
    prop = f"{p.action} {p.amount_minor} (conf {p.confidence})" if p else "-"
    gate = f" needs approval: {', '.join(run.approval_reasons)}" if run.approval_reasons else ""
    return f"{run.id}  {run.input.transaction_id}  {run.status.value:<16} {prop}{gate}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="triage")
    ap.add_argument("--db", help="SQLite path (default: $TRIAGE_DB or ./triage.db)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("transaction_id")
    r.add_argument("--ticket")
    r.add_argument("--message")
    r.add_argument("--contact")
    sub.add_parser("demo")
    sub.add_parser("pending")
    s = sub.add_parser("show")
    s.add_argument("run_id")
    for name in ("approve", "reject"):
        d = sub.add_parser(name)
        d.add_argument("run_id")
        d.add_argument("--reviewer", required=True)
        d.add_argument("--note")
    args = ap.parse_args(argv)
    orch = build_orchestrator(args.db)

    try:
        if args.cmd == "run":
            run = orch.start(
                CaseInput(
                    transaction_id=args.transaction_id,
                    ticket_id=args.ticket,
                    customer_message=args.message,
                    customer_contact=args.contact,
                ),
                actor="cli",
            )
            print(_summary(run))
            if run.proposal:
                print("  rationale:", run.proposal.rationale)
        elif args.cmd == "demo":
            for case in DEMO_CASES:
                print(_summary(orch.start(case, actor="cli")))
        elif args.cmd == "pending":
            for run in orch.store.list_runs("pending_approval", limit=100):
                print(_summary(run))
        elif args.cmd == "show":
            run = orch.get(args.run_id)
            print(json.dumps(run.model_dump(mode="json"), indent=2))
            print(json.dumps(orch.store.get_audit(run.id), indent=2))
        else:
            fn = orch.approve if args.cmd == "approve" else orch.reject
            print(_summary(fn(args.run_id, args.reviewer, args.note)))
    except (InvalidTransition, RunNotFound) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
