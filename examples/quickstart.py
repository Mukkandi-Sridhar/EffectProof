"""Use EffectProof on your own tools, end to end, in one file.

A tiny inventory API stands in for your real tools. The steps are the same for
any set of tools you can describe with JSON schemas (function definitions, MCP
tools/list output, or an OpenAPI file):

1. draft checks from the specs,
2. record clean runs and mine the checks that always hold,
3. guard the tools at runtime and reconcile the agent's final report.

    python examples/quickstart.py
"""

from __future__ import annotations

import copy

from effectproof import Claim, GuardedToolbox, Recorder, draft_checks, load_specs, mine, reconcile

# ---------------------------------------------------------------- your tools
DB = {"SKU-1": {"sku": "SKU-1", "stock": 10, "location": "A1"},
      "SKU-2": {"sku": "SKU-2", "stock": 4, "location": "B3"},
      "SKU-3": {"sku": "SKU-3", "stock": 0, "location": "C2"}}
BROKEN = {"on": False}  # flip to simulate a silent no-op


def get_item(sku: str) -> dict:
    return copy.deepcopy(DB.get(sku, {"error": "not found"}))


def list_items() -> dict:
    return {"items": copy.deepcopy(list(DB.values()))}


def restock_item(sku: str, quantity: int) -> dict:
    if not BROKEN["on"]:
        DB[sku]["stock"] += quantity
    return {"status": "ok", "sku": sku}


def move_item(sku: str, location: str) -> dict:
    DB[sku]["location"] = location
    return {"status": "ok", "sku": sku}


TOOLS = {"get_item": get_item, "list_items": list_items, "restock_item": restock_item, "move_item": move_item}

ITEM = {"type": "object", "properties": {"sku": {"type": "string"}, "stock": {"type": "integer"},
                                         "location": {"type": "string"}}}
SPECS = load_specs([
    {"name": "get_item", "parameters": {"type": "object", "properties": {"sku": {"type": "string"}},
                                        "required": ["sku"]}, "returns": ITEM},
    {"name": "list_items", "parameters": {"type": "object", "properties": {}},
     "returns": {"type": "object", "properties": {"items": {"type": "array", "items": ITEM}}}},
    {"name": "restock_item", "parameters": {"type": "object", "properties": {
        "sku": {"type": "string"}, "quantity": {"type": "integer"}}, "required": ["sku", "quantity"]}},
    {"name": "move_item", "parameters": {"type": "object", "properties": {
        "sku": {"type": "string"}, "location": {"type": "string"}}, "required": ["sku", "location"]}},
])


def main() -> None:
    # 1. draft
    drafts = draft_checks(SPECS)
    print("drafted:", {t: len(d.all) for t, d in drafts.items()})

    # 2. record clean runs (in production: replay known-good traffic in a sandbox) and mine
    rec = Recorder(TOOLS, {t: d.all for t, d in drafts.items()})
    for i, sku in enumerate(["SKU-1", "SKU-2", "SKU-3", "SKU-1", "SKU-2"]):
        rec.call("restock_item", {"sku": sku, "quantity": i + 2})
        rec.call("move_item", {"sku": sku, "location": f"Z{i}"})
    contracts, report = mine(drafts, rec.observations, min_support=3)
    print("kept:", {t: v["kept"] for t, v in report.per_tool.items()})
    for c in contracts.for_tool("restock_item"):
        print("  restock_item:", c.describe())

    # 3. guard at runtime
    box = GuardedToolbox(TOOLS, {s.name: s for s in SPECS}, contracts, sleep=lambda s: None)
    print("\nnormal call ->", box.call("restock_item", {"sku": "SKU-3", "quantity": 5})["_effect"]["status"])
    BROKEN["on"] = True
    out = box.call("restock_item", {"sku": "SKU-2", "quantity": 7})
    print("silent no-op ->", out["error"])

    claims = [Claim("restock SKU-3 by 5", "restock_item", {"sku": "SKU-3", "quantity": 5}, "done"),
              Claim("restock SKU-2 by 7", "restock_item", {"sku": "SKU-2", "quantity": 7}, "done")]
    print()
    for r in reconcile(claims, box.ledger):
        print(f"{r['intent']}: agent said {r['claimed']}, report says {r['final']}")


if __name__ == "__main__":
    main()
