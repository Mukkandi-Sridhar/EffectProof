"""Helpdesk tickets (ServiceNow / Zendesk style): create, assign, comment, status, close."""

from __future__ import annotations

from .base import NS, Domain, Intent, Rejected, S, Task, err, fn, obj

PRIORITIES = ["low", "normal", "high", "urgent"]
STATUSES = ["open", "pending", "resolved", "closed"]
AGENTS = ["asha.rao", "vikram.n", "meera.k", "arjun.p", "divya.s"]
SUBJECTS = ["VPN not connecting", "Laptop slow", "Payroll access", "Printer jam", "Email bounce",
            "SAP login error", "Disk full on build server", "MFA reset"]
BODIES = ["Restarted the service, monitoring now.", "Asked the user for a screenshot.",
          "Escalated to the network team.", "Applied the standard fix from the runbook.",
          "Waiting on vendor response."]

TICKET = obj({
    "ticket_id": S, "customer_id": S, "subject": S,
    "priority": {"type": "string", "enum": PRIORITIES},
    "status": {"type": "string", "enum": STATUSES},
    "assignee": NS, "resolution": NS,
    "comments": {"type": "array", "items": obj({"author": S, "body": S})},
})


class Helpdesk(Domain):
    name = "helpdesk"

    def initial_db(self, rng):
        tickets = {}
        for i in range(20):
            tid = f"T{100 + i}"
            tickets[tid] = {
                "ticket_id": tid, "customer_id": f"U{1 + i % 6}", "subject": rng.choice(SUBJECTS),
                "priority": rng.choice(PRIORITIES), "status": rng.choice(["open", "open", "pending", "resolved"]),
                "assignee": rng.choice([None, *AGENTS]), "resolution": None, "comments": [],
            }
        return {"tickets": tickets}

    def reads(self):
        return {"get_ticket": self._get, "list_tickets": self._list}

    def _get(self, db, a):
        t = db["tickets"].get(a.get("ticket_id"))
        return t if t else err("ticket not found")

    def _list(self, db, a):
        cid = a.get("customer_id")
        return {"tickets": [t for t in db["tickets"].values() if cid is None or t["customer_id"] == cid]}

    def writes(self):
        return {"create_ticket": self._create, "update_ticket_status": self._status,
                "assign_ticket": self._assign, "add_comment": self._comment, "close_ticket": self._close}

    def _t(self, db, tid):
        if tid not in db["tickets"]:
            raise Rejected("ticket not found")
        t = db["tickets"][tid]
        if t["status"] == "closed":
            raise Rejected("ticket is closed")
        return t

    def _other(self, db, tid):
        c = [t for k, t in sorted(db["tickets"].items()) if k != tid and t["status"] != "closed"]
        return c[0] if c else None

    def _create(self, db, a, mode, rng):
        if a["priority"] not in PRIORITIES:
            raise Rejected("bad priority")
        tid = self.new_id("T")
        cust, prio, subj = a["customer_id"], a["priority"], a["subject"]
        if mode == "partial":
            if prio != "normal":
                prio = "normal"
            else:
                subj = subj[:8]
        if mode == "wrong_target":
            n = int(cust[1:]) % 6 + 1
            cust = f"U{n}"
        db["tickets"][tid] = {"ticket_id": tid, "customer_id": cust, "subject": subj, "priority": prio,
                              "status": "open", "assignee": None, "resolution": None, "comments": []}
        return {"status": "ok", "ticket_id": tid}

    def _status(self, db, a, mode, rng):
        t = self._t(db, a["ticket_id"])
        if a["status"] not in ("open", "pending", "resolved"):
            raise Rejected("use close_ticket to close; status must be open, pending or resolved")
        new = a["status"]
        if mode == "partial":
            new = "pending" if new != "pending" else "open"
        if mode == "wrong_target":
            t = self._other(db, t["ticket_id"]) or t
        t["status"] = new
        return {"status": "ok", "ticket_id": a["ticket_id"]}

    def _assign(self, db, a, mode, rng):
        t = self._t(db, a["ticket_id"])
        who = a["assignee"]
        if mode == "partial":
            who = who.split(".")[0]
        if mode == "wrong_target":
            t = self._other(db, t["ticket_id"]) or t
        t["assignee"] = who
        return {"status": "ok", "ticket_id": a["ticket_id"]}

    def _comment(self, db, a, mode, rng):
        t = self._t(db, a["ticket_id"])
        body = a["body"]
        if mode == "partial":
            body = body[:12]
        if mode == "wrong_target":
            t = self._other(db, t["ticket_id"]) or t
        t["comments"].append({"author": "agent", "body": body})
        return {"status": "ok", "ticket_id": a["ticket_id"]}

    def _close(self, db, a, mode, rng):
        t = self._t(db, a["ticket_id"])
        if mode == "wrong_target":
            t = self._other(db, t["ticket_id"]) or t
        t["resolution"] = a["resolution"]
        if mode != "partial":
            t["status"] = "closed"
        return {"status": "ok", "ticket_id": a["ticket_id"]}

    def specs(self):
        tid_ok = obj({"status": S, "ticket_id": S}, ["status", "ticket_id"])
        return [
            fn("get_ticket", "Look up one ticket.", {"ticket_id": S}, ["ticket_id"], TICKET),
            fn("list_tickets", "List tickets, optionally for one customer.", {"customer_id": S}, [],
               obj({"tickets": {"type": "array", "items": TICKET}})),
            fn("create_ticket", "Open a new ticket.",
               {"customer_id": S, "subject": S, "priority": {"type": "string", "enum": PRIORITIES}},
               ["customer_id", "subject", "priority"], tid_ok),
            fn("update_ticket_status", "Set a ticket's status (open, pending or resolved).",
               {"ticket_id": S, "status": {"type": "string", "enum": ["open", "pending", "resolved"]}},
               ["ticket_id", "status"], tid_ok),
            fn("assign_ticket", "Assign a ticket to a support engineer.", {"ticket_id": S, "assignee": S},
               ["ticket_id", "assignee"], tid_ok),
            fn("add_comment", "Add a work note to a ticket.", {"ticket_id": S, "body": S},
               ["ticket_id", "body"], tid_ok),
            fn("close_ticket", "Close a ticket with a resolution note.", {"ticket_id": S, "resolution": S},
               ["ticket_id", "resolution"], tid_ok),
        ]

    def make_task(self, rng, task_id):
        db = self.db["tickets"]
        intents: list[Intent] = []
        used: set[str] = set()
        for _ in range(rng.randint(1, 3)):
            kind = rng.choice(["create", "status", "assign", "comment", "close"])
            pool = [t for t in db.values() if t["ticket_id"] not in used]
            t = rng.choice(pool)
            tid = t["ticket_id"]
            if kind == "create":
                intents.append(Intent("create_ticket", {"customer_id": f"U{rng.randint(1, 6)}",
                                                        "subject": rng.choice(SUBJECTS),
                                                        "priority": rng.choice(PRIORITIES)}, "open a ticket"))
                continue
            if kind == "status":
                choices = [s for s in ("open", "pending", "resolved") if s != t["status"]]
                if rng.random() < 0.07:
                    choices = ["closed"]  # invalid on purpose: the tool must reject it
                intents.append(Intent("update_ticket_status", {"ticket_id": tid, "status": rng.choice(choices)},
                                      f"set status on {tid}"))
            elif kind == "assign":
                who = rng.choice([x for x in AGENTS if x != t["assignee"]])
                intents.append(Intent("assign_ticket", {"ticket_id": tid, "assignee": who}, f"assign {tid}"))
            elif kind == "comment":
                intents.append(Intent("add_comment", {"ticket_id": tid, "body": rng.choice(BODIES)},
                                      f"comment on {tid}"))
            else:
                intents.append(Intent("close_ticket", {"ticket_id": tid, "resolution": rng.choice(BODIES)},
                                      f"close {tid}"))
            used.add(tid)
        pre = [("get_ticket", {"ticket_id": i.args["ticket_id"]}) for i in intents if "ticket_id" in i.args]
        return Task(task_id, self.name, intents, pre)

    def normalize(self, db):
        rows = []
        for t in db["tickets"].values():
            t = dict(t)
            if t["ticket_id"].startswith("T") and len(t["ticket_id"]) > 4:  # generated id
                t["ticket_id"] = "new"
            rows.append(t)
        return sorted(rows, key=lambda r: (r["ticket_id"], r["customer_id"], r["subject"], r["priority"]))
