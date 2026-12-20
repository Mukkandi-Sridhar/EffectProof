"""Retail orders: refunds, cancellations, address changes (tau2-bench retail style)."""

from __future__ import annotations

import random
from typing import Any

from .base import NS, OK, Domain, Intent, N, Rejected, S, Task, err, fn, obj

CITIES = ["Hyderabad", "Pune", "Chennai", "Bengaluru", "Nandyal", "Kochi", "Indore"]
STREETS = ["MG Road", "Park Street", "Lake View", "Temple Road", "Station Road", "Hill Colony"]
ITEMS = ["kettle", "headphones", "backpack", "lamp", "desk mat", "mixer", "shoes", "watch"]
REASONS = ["damaged", "late delivery", "wrong size", "changed mind", "missing part"]

ORDER = obj({
    "order_id": S, "customer_id": S,
    "status": {"type": "string", "enum": ["pending", "shipped", "delivered", "cancelled", "refunded"]},
    "total": N, "refunded_total": N,
    "refunds": {"type": "array", "items": obj({"refund_id": S, "amount": N, "reason": S})},
    "cancel_reason": NS,
    "shipping_address": obj({"street": S, "city": S, "zip": S}),
    "items": {"type": "array", "items": S},
})


class Retail(Domain):
    name = "retail"

    def initial_db(self, rng: random.Random) -> dict[str, Any]:
        orders = {}
        for i in range(24):
            oid = f"O{1001 + i}"
            status = rng.choice(["pending", "pending", "shipped", "delivered", "delivered", "delivered"])
            total = round(rng.uniform(20, 400), 2)
            orders[oid] = {
                "order_id": oid, "customer_id": f"C{1 + i % 8}", "status": status,
                "total": total, "refunded_total": 0.0, "refunds": [], "cancel_reason": None,
                "shipping_address": {"street": rng.choice(STREETS), "city": rng.choice(CITIES),
                                     "zip": str(rng.randint(500001, 599999))},
                "items": rng.sample(ITEMS, rng.randint(1, 3)),
            }
            if status == "delivered" and rng.random() < 0.35:  # some orders already have a refund
                amt = round(rng.uniform(5, total / 3), 2)
                orders[oid]["refunds"].append({"refund_id": f"R0{i:03d}", "amount": amt,
                                               "reason": rng.choice(REASONS)})
                orders[oid]["refunded_total"] = amt
        return {"orders": orders}

    # --------------------------------------------------------------- reads
    def reads(self):
        return {"get_order": self._get_order, "list_orders": self._list_orders}

    def _get_order(self, db, a):
        o = db["orders"].get(a.get("order_id"))
        return o if o else err("order not found")

    def _list_orders(self, db, a):
        cid = a.get("customer_id")
        return {"orders": [o for o in db["orders"].values() if cid is None or o["customer_id"] == cid]}

    # -------------------------------------------------------------- writes
    def writes(self):
        return {"refund_order": self._refund, "cancel_order": self._cancel,
                "update_shipping_address": self._address, "send_customer_email": self._email}

    def _order(self, db, oid):
        if oid not in db["orders"]:
            raise Rejected("order not found")
        return db["orders"][oid]

    def _other(self, db, oid, pred):
        cands = [o for k, o in sorted(db["orders"].items()) if k != oid and pred(o)]
        return cands[0] if cands else None

    def _refund(self, db, a, mode, rng):
        o = self._order(db, a["order_id"])
        amt = float(a["amount"])
        if o["status"] != "delivered":
            raise Rejected(f"order is {o['status']}; only delivered orders can be refunded")
        if amt <= 0 or amt > round(o["total"] - o["refunded_total"], 2) + 1e-9:
            raise Rejected("refund exceeds the refundable amount")
        rid = self.new_id("R")
        if mode == "wrong_target":
            other = self._other(db, o["order_id"], lambda x: x["status"] == "delivered"
                                and x["total"] - x["refunded_total"] >= amt)
            if other is not None:
                o = other
            else:
                amt = round(amt / 2, 2)
        o["refunds"].append({"refund_id": rid, "amount": amt, "reason": a["reason"]})
        if mode != "partial":
            o["refunded_total"] = round(o["refunded_total"] + amt, 2)
            if abs(o["refunded_total"] - o["total"]) < 1e-9:
                o["status"] = "refunded"
        return {"status": "ok", "refund_id": rid, "order_id": a["order_id"]}

    def _cancel(self, db, a, mode, rng):
        o = self._order(db, a["order_id"])
        if o["status"] != "pending":
            raise Rejected(f"order is {o['status']}; only pending orders can be cancelled")
        if mode == "wrong_target":
            o = self._other(db, o["order_id"], lambda x: x["status"] == "pending") or o
        o["cancel_reason"] = a["reason"]
        if mode != "partial":
            o["status"] = "cancelled"
        return {"status": "ok", "order_id": a["order_id"]}

    def _address(self, db, a, mode, rng):
        o = self._order(db, a["order_id"])
        if o["status"] != "pending":
            raise Rejected("address can only be changed before shipping")
        if mode == "wrong_target":
            o = self._other(db, o["order_id"], lambda x: x["status"] == "pending") or o
        addr = o["shipping_address"]
        addr["street"] = a["street"]
        if mode != "partial":
            addr["city"] = a["city"]
            addr["zip"] = a["zip"]
        return {"status": "ok", "order_id": a["order_id"]}

    def _email(self, db, a, mode, rng):
        return {"status": "ok", "message_id": self.new_id("M")}

    # --------------------------------------------------------------- specs
    def specs(self):
        return [
            fn("get_order", "Look up one order.", {"order_id": S}, ["order_id"], ORDER),
            fn("list_orders", "List orders, optionally for one customer.", {"customer_id": S}, [],
               obj({"orders": {"type": "array", "items": ORDER}})),
            fn("refund_order", "Refund part or all of a delivered order.",
               {"order_id": S, "amount": N, "reason": S}, ["order_id", "amount", "reason"],
               obj({"status": S, "refund_id": S, "order_id": S}, ["status", "refund_id"])),
            fn("cancel_order", "Cancel a pending order.", {"order_id": S, "reason": S},
               ["order_id", "reason"], obj({"status": S, "order_id": S}, ["status", "order_id"])),
            fn("update_shipping_address", "Change the shipping address of a pending order.",
               {"order_id": S, "street": S, "city": S, "zip": S}, ["order_id", "street", "city", "zip"],
               obj({"status": S, "order_id": S}, ["status", "order_id"])),
            fn("send_customer_email", "Email a customer.", {"customer_id": S, "subject": S, "body": S},
               ["customer_id", "subject", "body"], OK),
        ]

    # --------------------------------------------------------------- tasks
    def make_task(self, rng: random.Random, task_id: str) -> Task:
        db = self.db["orders"]
        used: set[str] = set()
        intents: list[Intent] = []
        for _ in range(rng.randint(1, 3)):
            kind = rng.choice(["refund", "refund", "cancel", "address", "email"])
            if kind == "refund":
                cands = [o for o in db.values() if o["status"] == "delivered" and o["order_id"] not in used]
                if not cands:
                    continue
                o = rng.choice(cands)
                left = round(o["total"] - o["refunded_total"], 2)
                r = rng.random()
                amt = left if r < 0.25 else (round(left + 10, 2) if r < 0.33 else round(rng.uniform(5, left), 2))
                intents.append(Intent("refund_order", {"order_id": o["order_id"], "amount": amt,
                                                       "reason": rng.choice(REASONS)},
                                      f"refund {amt} on {o['order_id']}"))
            elif kind == "cancel":
                pool = [o for o in db.values() if o["order_id"] not in used
                        and (o["status"] == "pending" or rng.random() < 0.1)]
                if not pool:
                    continue
                o = rng.choice(pool)
                intents.append(Intent("cancel_order", {"order_id": o["order_id"], "reason": rng.choice(REASONS)},
                                      f"cancel {o['order_id']}"))
            elif kind == "address":
                cands = [o for o in db.values() if o["status"] == "pending" and o["order_id"] not in used]
                if not cands:
                    continue
                o = rng.choice(cands)
                intents.append(Intent("update_shipping_address",
                                      {"order_id": o["order_id"], "street": f"{rng.randint(1, 99)} {rng.choice(STREETS)}",
                                       "city": rng.choice(CITIES), "zip": str(rng.randint(500001, 599999))},
                                      f"change address on {o['order_id']}"))
            else:
                c = f"C{rng.randint(1, 8)}"
                intents.append(Intent("send_customer_email", {"customer_id": c, "subject": "Update on your order",
                                                              "body": "Your request has been processed."},
                                      f"email {c}"))
                continue
            used.add(intents[-1].args["order_id"])
        if not intents:
            return self.make_task(rng, task_id)
        pre = [("get_order", {"order_id": i.args["order_id"]}) for i in intents if "order_id" in i.args]
        return Task(task_id, self.name, intents, pre)

    def normalize(self, db):
        out = {}
        for oid, o in sorted(db["orders"].items()):
            o = dict(o)
            o["refunds"] = sorted((r["amount"], r["reason"]) for r in o["refunds"])
            out[oid] = o
        return out
