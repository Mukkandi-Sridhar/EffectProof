from effectproof.checks import Check, get_path, read_key, resolve

ORDER = [("order_id", "arg:order_id")]


def ctx(before, after, args=None, result=None):
    args = args or {"order_id": "O1", "amount": 5.0}
    k = read_key("get_order", {"order_id": "O1"})
    return args, result or {"status": "ok"}, {k: before}, {k: after}


def test_get_path_and_resolve():
    obj = {"a": {"b": [1, {"c": 3}]}, "l": [1, 2, 3]}
    assert get_path(obj, "a.b.-1.c") == (True, 3)
    assert get_path(obj, "l.#len") == (True, 3)
    assert get_path(obj, "a.x") == (False, None)
    assert get_path(obj, "l.9") == (False, None)
    assert resolve("arg:x", {"x": 1}, None) == (True, 1)
    assert resolve("neg:arg:x", {"x": 2}, None) == (True, -2.0)
    assert resolve("result:id", {}, {"id": "T1"}) == (True, "T1")
    assert resolve('const:"closed"', {}, None) == (True, "closed")
    assert resolve("arg:missing", {}, None)[0] is False


def test_delta_equals_unchanged():
    before = {"refunded_total": 10.0, "total": 50.0, "refunds": [1]}
    after = {"refunded_total": 15.0, "total": 50.0, "refunds": [1, 2]}
    a = ctx(before, after)
    assert Check("refund", "delta", "get_order", ORDER, path="refunded_total", source="arg:amount").evaluate(*a)
    assert Check("refund", "delta", "get_order", ORDER, path="refunds.#len", source="const:1").evaluate(*a)
    assert Check("refund", "unchanged", "get_order", ORDER, path="total").evaluate(*a)
    assert not Check("refund", "unchanged", "get_order", ORDER, path="refunded_total").evaluate(*a)
    assert not Check("refund", "equals", "get_order", ORDER, path="total", source="arg:amount").evaluate(*a)


def test_exists_absent_and_unknown():
    a = ctx({"x": 1}, {"error": "not found"})
    assert Check("delete", "absent", "get_order", ORDER).evaluate(*a) is True
    assert Check("delete", "exists", "get_order", ORDER).evaluate(*a) is False
    # result-bound read with no id in the result -> cannot evaluate
    c = Check("create", "exists", "get_ticket", (("ticket_id", "result:ticket_id"),))
    assert c.evaluate({}, {"status": "accepted"}, {}, {}) is None


def test_collection_checks():
    bind = ()
    k = read_key("list", {})
    before = {"items": [{"id": 1, "v": "a"}, {"id": 2, "v": "b"}]}
    after_ok = {"items": [{"id": 1, "v": "a"}, {"id": 2, "v": "B"}]}
    after_bad = {"items": [{"id": 1, "v": "Z"}, {"id": 2, "v": "B"}]}
    others = Check("upd", "others_unchanged", "list", bind, collection="items", id_field="id", target="arg:id")
    assert others.evaluate({"id": 2}, {}, {k: before}, {k: after_ok}) is True
    assert others.evaluate({"id": 2}, {}, {k: before}, {k: after_bad}) is False
    count = Check("create", "count_delta", "list", bind, collection="items", source="const:1")
    after_new = {"items": before["items"] + [{"id": 3, "v": "c"}]}
    assert count.evaluate({}, {}, {k: before}, {k: after_new}) is True
    assert count.evaluate({}, {}, {k: before}, {k: before}) is False
    new = Check("create", "new_record_equals", "list", bind, collection="items", id_field="id",
                path="v", source="arg:v")
    assert new.evaluate({"v": "c"}, {}, {k: before}, {k: after_new}) is True
    assert new.evaluate({"v": "q"}, {}, {k: before}, {k: after_new}) is False


def test_roundtrip_and_ids_stable():
    c = Check("t", "in_set", "get_order", ORDER, path="status", values=("cancelled",))
    d = c.to_dict()
    assert Check.from_dict(d) == c
    assert Check.from_dict(d).id == c.id
    assert "status" in d["text"]
