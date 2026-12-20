"""Team calendar: create, reschedule, delete events, add attendees, notify."""

from __future__ import annotations

import random

from .base import OK, Domain, Intent, Rejected, S, Task, err, fn, obj

TITLES = ["Sprint review", "Client sync", "1:1", "Design crit", "Incident retro", "Hiring loop"]
PEOPLE = ["asha@corp.example", "vikram@corp.example", "meera@corp.example", "arjun@corp.example",
          "divya@corp.example", "ravi@corp.example"]

EVENT = obj({"event_id": S, "calendar_id": S, "title": S, "start": S, "end": S,
             "attendees": {"type": "array", "items": S}})


def _slot(rng: random.Random) -> tuple[str, str]:
    day = rng.randint(1, 28)
    h = rng.randint(9, 17)
    return f"2027-01-{day:02d}T{h:02d}:00", f"2027-01-{day:02d}T{h:02d}:45"


class Calendar(Domain):
    name = "calendar"

    def initial_db(self, rng):
        ev = {}
        for i in range(18):
            eid = f"E{i + 1}"
            s, e = _slot(rng)
            ev[eid] = {"event_id": eid, "calendar_id": f"cal{1 + i % 3}", "title": rng.choice(TITLES),
                       "start": s, "end": e, "attendees": rng.sample(PEOPLE, rng.randint(1, 3))}
        return {"events": ev}

    def reads(self):
        return {"get_event": self._get, "list_events": self._list}

    def _get(self, db, a):
        e = db["events"].get(a.get("event_id"))
        return e if e else err("event not found")

    def _list(self, db, a):
        cid = a.get("calendar_id")
        return {"events": [e for e in db["events"].values() if cid is None or e["calendar_id"] == cid]}

    def writes(self):
        return {"create_event": self._create, "reschedule_event": self._reschedule,
                "delete_event": self._delete, "add_attendee": self._attendee,
                "notify_attendees": self._notify}

    def _e(self, db, eid):
        if eid not in db["events"]:
            raise Rejected("event not found")
        return db["events"][eid]

    def _other(self, db, eid):
        c = [e for k, e in sorted(db["events"].items()) if k != eid]
        return c[0] if c else None

    def _create(self, db, a, mode, rng):
        if a["start"] >= a["end"]:
            raise Rejected("start must be before end")
        eid = self.new_id("E")
        cal, end = a["calendar_id"], a["end"]
        if mode == "partial":
            end = a["start"]
        if mode == "wrong_target":
            cal = f"cal{int(cal[3:]) % 3 + 1}"
        db["events"][eid] = {"event_id": eid, "calendar_id": cal, "title": a["title"],
                             "start": a["start"], "end": end, "attendees": []}
        return {"status": "ok", "event_id": eid}

    def _reschedule(self, db, a, mode, rng):
        e = self._e(db, a["event_id"])
        if a["start"] >= a["end"]:
            raise Rejected("start must be before end")
        if mode == "wrong_target":
            e = self._other(db, e["event_id"]) or e
        e["start"] = a["start"]
        if mode != "partial":
            e["end"] = a["end"]
        return {"status": "ok", "event_id": a["event_id"]}

    def _delete(self, db, a, mode, rng):
        e = self._e(db, a["event_id"])
        if mode == "partial":
            e["title"] = "[cancelled] " + e["title"]
            return {"status": "ok", "event_id": a["event_id"]}
        if mode == "wrong_target":
            e = self._other(db, e["event_id"]) or e
        del db["events"][e["event_id"]]
        return {"status": "ok", "event_id": a["event_id"]}

    def _attendee(self, db, a, mode, rng):
        e = self._e(db, a["event_id"])
        if a["email"] in e["attendees"]:
            raise Rejected("already invited")
        email = a["email"]
        if mode == "partial":
            email = email.split("@")[0]
        if mode == "wrong_target":
            e = self._other(db, e["event_id"]) or e
        e["attendees"].append(email)
        return {"status": "ok", "event_id": a["event_id"]}

    def _notify(self, db, a, mode, rng):
        return {"status": "ok"}

    def specs(self):
        eid_ok = obj({"status": S, "event_id": S}, ["status", "event_id"])
        return [
            fn("get_event", "Look up one event.", {"event_id": S}, ["event_id"], EVENT),
            fn("list_events", "List events, optionally on one calendar.", {"calendar_id": S}, [],
               obj({"events": {"type": "array", "items": EVENT}})),
            fn("create_event", "Create an event.", {"calendar_id": S, "title": S, "start": S, "end": S},
               ["calendar_id", "title", "start", "end"], eid_ok),
            fn("reschedule_event", "Move an event.", {"event_id": S, "start": S, "end": S},
               ["event_id", "start", "end"], eid_ok),
            fn("delete_event", "Delete an event.", {"event_id": S}, ["event_id"], eid_ok),
            fn("add_attendee", "Invite someone to an event.", {"event_id": S, "email": S},
               ["event_id", "email"], eid_ok),
            fn("notify_attendees", "Send a message to everyone invited.", {"event_id": S, "message": S},
               ["event_id", "message"], OK),
        ]

    def make_task(self, rng, task_id):
        db = self.db["events"]
        intents: list[Intent] = []
        used: set[str] = set()
        for _ in range(rng.randint(1, 3)):
            kind = rng.choice(["create", "reschedule", "delete", "attendee", "notify"])
            e = rng.choice([x for x in db.values() if x["event_id"] not in used])
            eid = e["event_id"]
            if kind == "create":
                s, en = _slot(rng)
                if rng.random() < 0.07:
                    s, en = en, s  # invalid on purpose
                intents.append(Intent("create_event", {"calendar_id": f"cal{rng.randint(1, 3)}",
                                                       "title": rng.choice(TITLES), "start": s, "end": en},
                                      "create an event"))
                continue
            if kind == "reschedule":
                s, en = _slot(rng)
                intents.append(Intent("reschedule_event", {"event_id": eid, "start": s, "end": en},
                                      f"move {eid}"))
            elif kind == "delete":
                intents.append(Intent("delete_event", {"event_id": eid}, f"delete {eid}"))
            elif kind == "attendee":
                who = rng.choice([p for p in PEOPLE if p not in e["attendees"]] or PEOPLE)
                intents.append(Intent("add_attendee", {"event_id": eid, "email": who}, f"invite to {eid}"))
            else:
                intents.append(Intent("notify_attendees", {"event_id": eid, "message": "Agenda updated."},
                                      f"notify {eid}"))
            used.add(eid)
        pre = [("get_event", {"event_id": i.args["event_id"]}) for i in intents if "event_id" in i.args]
        return Task(task_id, self.name, intents, pre)

    def normalize(self, db):
        rows = []
        for e in db["events"].values():
            e = dict(e)
            if len(e["event_id"]) > 4:
                e["event_id"] = "new"
            rows.append(e)
        return sorted(rows, key=lambda r: (r["event_id"], r["calendar_id"], r["title"], r["start"], r["end"]))
