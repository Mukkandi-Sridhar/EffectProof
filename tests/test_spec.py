from pathlib import Path

from effectproof.spec import fill_returns, from_function_def, infer_schema, load_specs, split_name

EX = Path(__file__).resolve().parents[1] / "examples" / "openapi_tickets.json"


def test_function_def_and_kinds():
    s = from_function_def({"type": "function", "function": {
        "name": "getOrder", "parameters": {"type": "object", "properties": {"order_id": {"type": "string"}},
                                           "required": ["order_id"]}}})
    assert s.kind == "read" and s.params["order_id"].required
    w = from_function_def({"name": "refund_order", "parameters": {}})
    assert w.kind == "write" and w.verifiable
    assert not from_function_def({"name": "send_email", "parameters": {}}).verifiable
    mcp = from_function_def({"name": "lookup", "inputSchema": {}, "annotations": {"readOnlyHint": False}})
    assert mcp.kind == "write"
    assert split_name("refundOrder") == ["refund", "order"]


def test_openapi_loader():
    specs = {s.name: s for s in load_specs(EX)}
    assert specs["get_ticket"].kind == "read"
    assert specs["get_ticket"].returns["properties"]["status"]["enum"][-1] == "closed"
    upd = specs["update_ticket_status"]
    assert upd.kind == "write" and set(upd.params) == {"ticket_id", "status"}
    assert not specs["send_notification"].verifiable


def test_infer_and_fill_returns():
    sch = infer_schema({"id": "x", "n": 2, "tags": ["a"], "sub": {"k": None}})
    assert sch["properties"]["n"]["type"] == "number"
    assert sch["properties"]["tags"]["items"]["type"] == "string"
    s = from_function_def({"name": "get_thing", "parameters": {}})
    (filled,) = fill_returns([s], {"get_thing": {"id": "1"}})
    assert filled.returns["properties"]["id"]["type"] == "string"
