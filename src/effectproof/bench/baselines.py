"""Baselines: a read-side guard and hand-written verifiers.

``ReadGuardBox`` checks what a write tool *returns*, before the agent sees it
(the SilentGuard / Outcome Monitors family). It withholds results that do not
say ``status: ok``, miss fields the output schema marks required, or echo a
different id than the one requested. It never reads the system back.

``handwritten(domain)`` returns the hand-written checks for each mock domain,
written in the same check language: the upper bound in the style of Verified
Tool Calls (arXiv 2608.02645).
"""

from __future__ import annotations

from typing import Any

from ..checks import Check
from ..contracts import ContractSet
from ..spec import ToolSpec


class ReadGuardBox:
    def __init__(self, inner: Any, specs: dict[str, ToolSpec]) -> None:
        self.inner = inner
        self.specs = specs
        self.withheld = 0

    def call(self, name: str, args: dict[str, Any]) -> Any:
        res = self.inner.call(name, args)
        spec = self.specs.get(name)
        if spec is None or spec.kind == "read":
            return res
        if judge_result(spec, args, res) is False:
            self.withheld += 1
            return {"error": "tool result failed validation; treat as not done", "retryable": True}
        return res


def judge_result(spec: ToolSpec, args: dict[str, Any], res: Any) -> bool | None:
    """True = looks confirmed, False = withhold, None = cannot tell (timeout)."""
    if isinstance(res, dict) and "error" in res:
        return None if res.get("ambiguous") else True
    if not isinstance(res, dict) or res.get("status") != "ok":
        return False
    for k in spec.returns.get("required", []):
        if res.get(k) in (None, ""):
            return False
    for k, v in res.items():
        if k in args and k.endswith("_id") and v != args[k]:
            return False
    return True


def _c(tool: str, kind: str, read: str, bind: list[tuple[str, str]], **kw: Any) -> Check:
    return Check(tool=tool, kind=kind, read_tool=read, bind=tuple(bind), origin="hand", **kw)


def handwritten(domain: str) -> ContractSet:
    C: dict[str, list[Check]] = {}
    if domain == "retail":
        o = [("order_id", "arg:order_id")]
        frame = lambda t: [  # noqa: E731
            _c(t, "others_unchanged", "list_orders", [], collection="orders", id_field="order_id",
               target="arg:order_id"),
            _c(t, "count_delta", "list_orders", [], collection="orders", source="const:0")]
        C["refund_order"] = [
            _c("refund_order", "exists", "get_order", o),
            _c("refund_order", "delta", "get_order", o, path="refunded_total", source="arg:amount"),
            _c("refund_order", "delta", "get_order", o, path="refunds.#len", source="const:1"),
            _c("refund_order", "equals", "get_order", o, path="refunds.-1.amount", source="arg:amount"),
            _c("refund_order", "equals", "get_order", o, path="refunds.-1.reason", source="arg:reason"),
            _c("refund_order", "unchanged", "get_order", o, path="total"),
            _c("refund_order", "unchanged", "get_order", o, path="shipping_address"),
            *frame("refund_order")]
        C["cancel_order"] = [
            _c("cancel_order", "equals", "get_order", o, path="status", source='const:"cancelled"'),
            _c("cancel_order", "equals", "get_order", o, path="cancel_reason", source="arg:reason"),
            _c("cancel_order", "unchanged", "get_order", o, path="refunded_total"),
            *frame("cancel_order")]
        C["update_shipping_address"] = [
            _c("update_shipping_address", "equals", "get_order", o, path=f"shipping_address.{f}", source=f"arg:{f}")
            for f in ("street", "city", "zip")] + [
            _c("update_shipping_address", "unchanged", "get_order", o, path="status"),
            *frame("update_shipping_address")]
        return ContractSet(C, {"send_customer_email"}, {"origin": "hand"})
    if domain == "helpdesk":
        t = [("ticket_id", "arg:ticket_id")]
        frame = lambda n: [_c(n, "others_unchanged", "list_tickets", [], collection="tickets",  # noqa: E731
                              id_field="ticket_id", target="arg:ticket_id")]
        r = [("ticket_id", "result:ticket_id")]
        cb = [("customer_id", "arg:customer_id")]
        C["create_ticket"] = [
            _c("create_ticket", "exists", "get_ticket", r),
            *[_c("create_ticket", "equals", "get_ticket", r, path=f, source=f"arg:{f}")
              for f in ("customer_id", "subject", "priority")],
            _c("create_ticket", "equals", "get_ticket", r, path="status", source='const:"open"'),
            _c("create_ticket", "count_delta", "list_tickets", cb, collection="tickets", source="const:1"),
            _c("create_ticket", "others_unchanged", "list_tickets", cb, collection="tickets", id_field="ticket_id")]
        C["update_ticket_status"] = [
            _c("update_ticket_status", "equals", "get_ticket", t, path="status", source="arg:status"),
            *frame("update_ticket_status")]
        C["assign_ticket"] = [
            _c("assign_ticket", "equals", "get_ticket", t, path="assignee", source="arg:assignee"),
            *frame("assign_ticket")]
        C["add_comment"] = [
            _c("add_comment", "delta", "get_ticket", t, path="comments.#len", source="const:1"),
            _c("add_comment", "equals", "get_ticket", t, path="comments.-1.body", source="arg:body"),
            *frame("add_comment")]
        C["close_ticket"] = [
            _c("close_ticket", "equals", "get_ticket", t, path="status", source='const:"closed"'),
            _c("close_ticket", "equals", "get_ticket", t, path="resolution", source="arg:resolution"),
            *frame("close_ticket")]
        return ContractSet(C, set(), {"origin": "hand"})
    if domain == "calendar":
        e = [("event_id", "arg:event_id")]
        r = [("event_id", "result:event_id")]
        frame = lambda n: [_c(n, "others_unchanged", "list_events", [], collection="events",  # noqa: E731
                              id_field="event_id", target="arg:event_id")]
        cb = [("calendar_id", "arg:calendar_id")]
        C["create_event"] = [
            _c("create_event", "exists", "get_event", r),
            *[_c("create_event", "equals", "get_event", r, path=f, source=f"arg:{f}")
              for f in ("calendar_id", "title", "start", "end")],
            _c("create_event", "count_delta", "list_events", cb, collection="events", source="const:1"),
            _c("create_event", "others_unchanged", "list_events", cb, collection="events", id_field="event_id")]
        C["reschedule_event"] = [
            _c("reschedule_event", "equals", "get_event", e, path="start", source="arg:start"),
            _c("reschedule_event", "equals", "get_event", e, path="end", source="arg:end"),
            _c("reschedule_event", "unchanged", "get_event", e, path="title"),
            *frame("reschedule_event")]
        C["delete_event"] = [
            _c("delete_event", "absent", "get_event", e),
            _c("delete_event", "count_delta", "list_events", [], collection="events", source="const:-1"),
            *frame("delete_event")]
        C["add_attendee"] = [
            _c("add_attendee", "delta", "get_event", e, path="attendees.#len", source="const:1"),
            _c("add_attendee", "equals", "get_event", e, path="attendees.-1", source="arg:email"),
            *frame("add_attendee")]
        return ContractSet(C, {"notify_attendees"}, {"origin": "hand"})
    raise KeyError(domain)


def handwritten_size(cs: ContractSet) -> int:
    return cs.size()
