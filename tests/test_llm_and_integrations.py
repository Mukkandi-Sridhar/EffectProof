import asyncio
import json

import pytest

from effectproof.bench.domains import DOMAINS
from effectproof.spec import load_specs
from effectproof.synth.llm import build_prompt, draft_checks_llm, parse_checks


def test_llm_parse_validates_against_specs():
    specs = {s.name: s for s in load_specs(DOMAINS["retail"](0).specs())}
    reads = {n: s for n, s in specs.items() if s.kind == "read"}
    answer = json.dumps([
        {"kind": "delta", "read_tool": "get_order", "bind": [["order_id", "arg:order_id"]],
         "path": "refunded_total", "source": "arg:amount"},
        {"kind": "equals", "read_tool": "get_customer", "bind": [["id", "arg:x"]]},   # unknown tool
        {"kind": "teleport", "read_tool": "get_order", "bind": []},                  # unknown kind
        {"kind": "exists", "read_tool": "get_order", "bind": [["order_id", "arg:nope"]]},  # unknown arg
    ])
    checks = parse_checks("Here you go:\n" + answer, specs["refund_order"], reads)
    assert len(checks) == 1 and checks[0].origin == "llm"
    assert "refunded_total" in build_prompt(specs["refund_order"], reads.values())


def test_llm_drafter_with_fake_backend():
    specs = load_specs(DOMAINS["calendar"](0).specs())
    fake = lambda prompt: '[{"kind": "absent", "read_tool": "get_event", "bind": [["event_id", "arg:event_id"]]}]'
    drafts = draft_checks_llm(specs, complete=fake)
    assert drafts["delete_event"].strong[0].kind == "absent"
    assert "notify_attendees" not in drafts


def test_langchain_adapter():
    lc = pytest.importorskip("langchain_core.tools")
    from effectproof.checks import Check
    from effectproof.contracts import ContractSet
    from effectproof.integrations.langchain import guard_tools, specs_from_tools
    from effectproof.middleware import Claim, reconcile

    db = {"T1": {"ticket_id": "T1", "status": "open"}}
    silent = {"on": False}

    @lc.tool
    def get_ticket(ticket_id: str) -> str:
        """Look up a ticket."""
        return json.dumps(db.get(ticket_id) or {"error": "not found"})

    @lc.tool
    def update_ticket_status(ticket_id: str, status: str) -> str:
        """Set a ticket's status."""
        if not silent["on"]:
            db[ticket_id]["status"] = status
        return json.dumps({"status": "ok", "ticket_id": ticket_id})

    tools = [get_ticket, update_ticket_status]
    specs = specs_from_tools(tools)
    assert {s.name: s.kind for s in specs} == {"get_ticket": "read", "update_ticket_status": "write"}
    contracts = ContractSet({"update_ticket_status": [Check(
        "update_ticket_status", "equals", "get_ticket", (("ticket_id", "arg:ticket_id"),),
        path="status", source="arg:status")]})
    guarded, box = guard_tools(tools, contracts)
    out = json.loads(guarded[1].invoke({"ticket_id": "T1", "status": "resolved"}))
    assert out["_effect"]["status"] == "verified"
    silent["on"] = True
    box.verifier.sleep = lambda s: None
    out = json.loads(guarded[1].invoke({"ticket_id": "T1", "status": "pending"}))
    assert out["_effect"]["status"] == "failed"
    rep = reconcile([Claim("set pending", "update_ticket_status", {"ticket_id": "T1", "status": "pending"}, "done")],
                    box.ledger)
    assert rep[0]["final"] == "failed"


def test_mcp_guard_with_fake_session():
    from effectproof.checks import Check
    from effectproof.contracts import ContractSet
    from effectproof.integrations.mcp import MCPGuard

    class FakeSession:
        def __init__(self):
            self.db = {"E1": {"event_id": "E1", "title": "Sync"}}

        async def list_tools(self):
            return {"tools": [
                {"name": "get_event", "inputSchema": {"type": "object", "properties": {"event_id": {"type": "string"}}},
                 "annotations": {"readOnlyHint": True}},
                {"name": "rename_event", "inputSchema": {"type": "object", "properties": {
                    "event_id": {"type": "string"}, "title": {"type": "string"}}}},
            ]}

        async def call_tool(self, name, arguments):
            if name == "get_event":
                return {"structuredContent": self.db.get(arguments["event_id"], {"error": "nf"})}
            return {"content": [{"type": "text", "text": json.dumps({"status": "ok"})}]}  # silent no-op

    contracts = ContractSet({"rename_event": [Check("rename_event", "equals", "get_event",
                                                    (("event_id", "arg:event_id"),), path="title",
                                                    source="arg:title")]})

    async def go():
        g = MCPGuard(FakeSession(), contracts)
        specs = await g.load_specs()
        assert [s.kind for s in specs] == ["read", "write"]
        await g.call_tool("get_event", {"event_id": "E1"})
        g.box.verifier.sleep = lambda s: None
        return await g.call_tool("rename_event", {"event_id": "E1", "title": "Retro"})

    out = asyncio.run(go())
    assert out["_effect"]["status"] == "failed"
