"""ILLUSTRATIVE dataset for the dispute-triage agent.

Every person, transaction, ticket and message here is fictional and exists only to exercise
the workflow (e.g. one person with two payment accounts sharing a phone number).
Dates are anchored to AS_OF so results are deterministic regardless of today's date.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

AS_OF = date(2026, 12, 1)

CUSTOMERS = {
    "cus_101": {
        "id": "cus_101",
        "name": "Asha Rao",
        "email": "asha.rao@example.com",
        "phone": "+1 415 555 0101",
    },
    "cus_102": {
        "id": "cus_102",
        "name": "Asha R. Rao",
        "email": "a.rao@example.net",
        "phone": "(415) 555-0101",
    },
    "cus_103": {
        "id": "cus_103",
        "name": "Daniel Kim",
        "email": "dkim@example.org",
        "phone": "+1 212 555 0199",
    },
    "cus_104": {
        "id": "cus_104",
        "name": "Maria Garcia",
        "email": "maria.garcia@example.com",
        "phone": "+44 20 7946 0958",
    },
}

PAYMENTS = {
    "txn_2001": {
        "id": "txn_2001",
        "customer_id": "cus_101",
        "amount_minor": 4999,
        "currency": "USD",
        "merchant": "Acme Outdoor",
        "created_at": "2026-11-10T10:00:00",
        "refunded_minor": 0,
    },
    "txn_2002": {
        "id": "txn_2002",
        "customer_id": "cus_103",
        "amount_minor": 89900,
        "currency": "USD",
        "merchant": "Northwind Electronics",
        "created_at": "2026-11-03T15:30:00",
        "refunded_minor": 0,
    },
    "txn_2003": {
        "id": "txn_2003",
        "customer_id": "cus_103",
        "amount_minor": 2599,
        "currency": "USD",
        "merchant": "Fabrikam Streaming",
        "created_at": "2026-11-20T08:00:00",
        "refunded_minor": 0,
    },
    "txn_2004": {
        "id": "txn_2004",
        "customer_id": "cus_103",
        "amount_minor": 2599,
        "currency": "USD",
        "merchant": "Fabrikam Streaming",
        "created_at": "2026-11-20T08:01:00",
        "refunded_minor": 0,
    },
    "txn_2005": {
        "id": "txn_2005",
        "customer_id": "cus_102",
        "amount_minor": 15000,
        "currency": "USD",
        "merchant": "Acme Outdoor",
        "created_at": "2026-11-15T19:45:00",
        "refunded_minor": 0,
    },
    "txn_2006": {
        "id": "txn_2006",
        "customer_id": "cus_104",
        "amount_minor": 3500,
        "currency": "GBP",
        "merchant": "Contoso Books",
        "created_at": "2026-03-02T11:10:00",
        "refunded_minor": 0,
    },
    "txn_2007": {
        "id": "txn_2007",
        "customer_id": "cus_101",
        "amount_minor": 2000,
        "currency": "USD",
        "merchant": "Acme Outdoor",
        "created_at": "2026-11-25T09:00:00",
        "refunded_minor": 2000,
    },
}

TICKETS = {
    "tkt_701": {
        "id": "tkt_701",
        "transaction_id": "txn_2001",
        "requester_name": "Asha Rao",
        "requester_email": "Asha.Rao@Example.com",
        "requester_phone": None,
        "subject": "Returned item, no refund yet",
        "body": "I returned the jacket on Nov 14; tracking RT-00123 shows it delivered.",
        "evidence": {"return_received": True},
    },
    "tkt_702": {
        "id": "tkt_702",
        "transaction_id": "txn_2002",
        "requester_name": "Daniel Kim",
        "requester_email": "dkim@example.org",
        "requester_phone": None,
        "subject": "Laptop never arrived",
        "body": "My laptop order was not received.",
        "evidence": {"carrier_delivery_confirmed": True, "signed_by": "D. KIM"},
    },
    "tkt_703": {
        "id": "tkt_703",
        "transaction_id": "txn_2003",
        "requester_name": "Dan Kim",
        "requester_email": "dkim@example.org",
        "requester_phone": None,
        "subject": "Charged twice",
        "body": "Two identical Fabrikam charges.",
        "evidence": {},
    },
    "tkt_704": {
        "id": "tkt_704",
        "transaction_id": "txn_2005",
        "requester_name": "Asha Rao",
        "requester_email": None,
        "requester_phone": "415.555.0101",
        "subject": "I don't recognise this charge",
        "body": "Who is Acme Outdoor?",
        "evidence": {},
    },
    "tkt_705": {
        "id": "tkt_705",
        "transaction_id": "txn_2006",
        "requester_name": "Maria Garcia",
        "requester_email": "maria.garcia@example.com",
        "requester_phone": None,
        "subject": "Book arrived damaged",
        "body": "The cover was torn.",
        "evidence": {},
    },
}

COMMS = [
    {
        "id": "msg_801",
        "channel": "email",
        "contact": "asha.rao+returns@example.com",
        "transaction_ref": "txn_2001",
        "text": "Return shipped, tracking RT-00123.",
    },
    {
        "id": "msg_802",
        "channel": "sms",
        "contact": "+14155550101",
        "transaction_ref": None,
        "text": "Who charged me 150 dollars??",
    },
    {
        "id": "msg_803",
        "channel": "chat",
        "contact": "dkim@example.org",
        "transaction_ref": "txn_2003",
        "text": "Two identical Fabrikam charges a minute apart.",
    },
    {
        "id": "msg_804",
        "channel": "email",
        "contact": "dkim@example.org",
        "transaction_ref": "txn_2002",
        "text": "Laptop never arrived.",
    },
]

# ILLUSTRATIVE prior decisions used to seed persistent memory on first start.
SEED_PAST_CASES = [
    {
        "reason_code": "returned",
        "merchant": "Acme Outdoor",
        "amount_minor": 6500,
        "action": "refund",
        "outcome": "executed",
        "reviewer": "seed",
        "note": "Warehouse confirmed the return.",
        "summary": "Returned jacket, refund issued",
    },
    {
        "reason_code": "not_received",
        "merchant": "Northwind Electronics",
        "amount_minor": 120000,
        "action": "refund",
        "outcome": "rejected",
        "reviewer": "seed",
        "note": "Carrier confirmed signed delivery.",
        "summary": "Laptop 'not received' but signed for",
    },
    {
        "reason_code": "duplicate",
        "merchant": "Fabrikam Streaming",
        "amount_minor": 2599,
        "action": "refund",
        "outcome": "executed",
        "reviewer": "seed",
        "note": "Duplicate subscription charge.",
        "summary": "Duplicate subscription charge",
    },
]


@dataclass
class Dataset:
    customers: dict = field(default_factory=lambda: CUSTOMERS)
    payments: dict = field(default_factory=lambda: PAYMENTS)
    tickets: dict = field(default_factory=lambda: TICKETS)
    comms: list = field(default_factory=lambda: COMMS)
