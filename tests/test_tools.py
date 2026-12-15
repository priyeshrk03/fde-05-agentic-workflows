import pytest

from triage.tools import ToolError, ToolRegistry

REG = ToolRegistry()


def call(ctx, tool, **args):
    return REG.call(tool, args, ctx)


def test_lookup_payment_and_ticket(ctx):
    p = call(ctx, "lookup_payment", transaction_id="txn_2001")
    assert p["amount_minor"] == 4999 and p["customer"]["id"] == "cus_101"
    assert call(ctx, "lookup_ticket", ticket_id="tkt_702")["evidence"]["carrier_delivery_confirmed"]
    with pytest.raises(ToolError, match="not found"):
        call(ctx, "lookup_payment", transaction_id="txn_0000")


def test_search_comms_normalises_contacts(ctx):
    # ticket email "Asha.Rao@Example.com" should find the "+returns" sub-addressed email
    res = call(ctx, "search_comms", contact="Asha.Rao@Example.com")
    assert [m["id"] for m in res["messages"]] == ["msg_801"]
    res = call(ctx, "search_comms", contact="(415) 555-0101")
    assert [m["id"] for m in res["messages"]] == ["msg_802"]
    assert call(ctx, "search_comms", query="identical")["count"] == 1


def test_match_customer_confident_and_ambiguous(ctx):
    sure = call(ctx, "match_customer", name="Dan Kim", email="dkim@example.org")
    assert sure["best_customer_id"] == "cus_103" and not sure["ambiguous"]
    amb = call(ctx, "match_customer", name="Asha Rao", phone="415.555.0101")
    assert amb["ambiguous"] and amb["best_customer_id"] is None
    assert {c["customer_id"] for c in amb["candidates"][:2]} == {"cus_101", "cus_102"}


@pytest.mark.parametrize(
    "txn,reason,evidence,eligible,decisive",
    [
        ("txn_2003", "duplicate", {}, True, True),
        ("txn_2001", "duplicate", {}, False, False),
        ("txn_2002", "not_received", {"carrier_delivery_confirmed": True}, False, True),
        ("txn_2002", "not_received", {}, True, False),
        ("txn_2001", "returned", {"return_received": True}, True, True),
        ("txn_2001", "returned", {}, False, False),
        ("txn_2006", "damaged", {}, False, True),  # outside window
        ("txn_2007", "returned", {"return_received": True}, False, True),  # already refunded
        ("txn_2005", "unrecognised", {}, False, False),
    ],
)
def test_refund_eligibility_rules(ctx, txn, reason, evidence, eligible, decisive):
    res = call(
        ctx, "compute_refund_eligibility", transaction_id=txn, reason_code=reason, evidence=evidence
    )
    assert (res["eligible"], res["decisive"]) == (eligible, decisive)
    assert (res["refundable_minor"] > 0) == eligible


def test_argument_validation_and_unknown_tool(ctx):
    with pytest.raises(ToolError, match="invalid arguments"):
        call(ctx, "compute_refund_eligibility", transaction_id="txn_2001", reason_code="vibes")
    with pytest.raises(ToolError, match="invalid arguments"):
        call(ctx, "search_comms")
    with pytest.raises(ToolError, match="unknown tool"):
        call(ctx, "issue_refund", transaction_id="txn_2001")


def test_tool_specs_are_json_schema_without_refs():
    specs = {s["name"]: s for s in REG.specs()}
    assert set(specs) == {
        "lookup_payment",
        "lookup_ticket",
        "search_comms",
        "match_customer",
        "compute_refund_eligibility",
        "recall_similar_cases",
    }
    assert "issue_refund" not in specs  # money movement is never a planner tool
    for s in specs.values():
        assert s["parameters"]["type"] == "object"
        assert "$ref" not in str(s) and "$defs" not in str(s)
