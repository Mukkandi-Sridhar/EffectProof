from effectproof.bench.agents import EAGER
from effectproof.bench.domains import DOMAINS
from effectproof.bench.run import prepare
from effectproof.spec import load_specs
from effectproof.synth.heuristic import collection_path, draft_checks, name_sim


def texts(checks):
    return {c.describe() for c in checks}


def test_name_sim():
    assert name_sim("new_status", "status")
    assert name_sim("assignee_id", "assignee")
    assert name_sim("address", "shipping_address")
    assert name_sim("refund", "refunds")
    assert not name_sim("amount", "total")


def test_collection_detection():
    assert collection_path({"type": "array", "items": {"type": "object"}})[0] == ""
    assert collection_path({"type": "object", "properties": {
        "tickets": {"type": "array", "items": {"type": "object"}}, "next_cursor": {"type": "string"}}})[0] == "tickets"
    # a record with one list of sub-objects is NOT a collection
    assert collection_path({"type": "object", "properties": {
        "ticket_id": {"type": "string"}, "comments": {"type": "array", "items": {"type": "object"}}}}) is None


def test_drafts_for_retail():
    d = draft_checks(load_specs(DOMAINS["retail"](0).specs()))
    assert "send_customer_email" not in d  # unverifiable
    strong = texts(d["refund_order"].strong)
    weak = texts(d["refund_order"].weak)
    assert "Δ get_order(order_id=arg:order_id).refunds.#len == const:1" in strong
    assert "Δ get_order(order_id=arg:order_id).refunded_total == arg:amount" in weak
    assert "get_order(order_id=arg:order_id).status in ['cancelled']" in texts(d["cancel_order"].strong)


def test_drafts_for_delete_and_create():
    d = draft_checks(load_specs(DOMAINS["calendar"](0).specs()))
    assert "get_event(event_id=arg:event_id) is gone" in texts(d["delete_event"].strong)
    assert "Δ len(list_events()) == const:-1" in texts(d["delete_event"].strong)
    created = texts(d["create_event"].strong)
    assert "get_event(event_id=result:event_id) exists" in created
    assert "Δ len(list_events(calendar_id=arg:calendar_id)) == const:1" in created


def test_mining_keeps_right_checks_and_drops_wrong_ones():
    p = prepare("retail", seed=0, mining_episodes=30, min_support=3, policy=EAGER)
    kept = texts(p.mined.for_tool("refund_order"))
    assert "Δ get_order(order_id=arg:order_id).refunded_total == arg:amount" in kept
    assert "get_order(order_id=arg:order_id).refunded_total unchanged" not in kept  # wrong strong draft
    assert "get_order(order_id=arg:order_id).status in ['refunded']" not in kept   # only true on full refunds
    assert "get_order(order_id=arg:order_id).refunded_total == arg:amount" not in kept  # coincidence, pruned
    rep = p.mining_report.totals()
    assert rep["kept"] > 0 and rep["violated"] > 0
