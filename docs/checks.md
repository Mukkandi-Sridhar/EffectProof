# The check language

A check is a small post-condition on one write tool. It is plain data, so it can be drafted by a heuristic or an LLM, mined against clean runs, saved as JSON, reviewed and diffed.

```json
{
  "tool": "refund_order",
  "kind": "delta",
  "read_tool": "get_order",
  "bind": [["order_id", "arg:order_id"]],
  "path": "refunded_total",
  "source": "arg:amount",
  "category": "target",
  "origin": "heuristic",
  "text": "Δ get_order(order_id=arg:order_id).refunded_total == arg:amount"
}
```

## Fields

| Field | Meaning |
|---|---|
| `tool` | the write tool the check belongs to |
| `kind` | one of the kinds below |
| `read_tool` | the read tool used to look at the system |
| `bind` | how to call the read tool: `[read_param, source]` pairs |
| `path` | dotted path into the read result; `x.#len` is a list length, `x.-1` the last element |
| `source` | the expected value (see Sources) |
| `values` | allowed values, for `in_set` |
| `collection` | where the records sit in a collection read (`""` = the result itself is a list) |
| `id_field` | the record id field inside a collection |
| `target` | source of the id of the record the write is about (for `others_unchanged`) |
| `category` | `target`, `frame` or `count` (derived from `kind`) |
| `origin` | `heuristic`, `llm` or `hand` |

## Sources

- `arg:<name>`: an argument of the write call
- `neg:arg:<name>`: minus a numeric argument (for decrements)
- `result:<path>`: a field of the write's result (for example a new id)
- `const:<json>`: a constant, such as `const:1` or `const:"closed"`

## Kinds

| Kind | Category | Holds when |
|---|---|---|
| `exists` | target | the read succeeds after the write |
| `absent` | target | the read reports not found after the write |
| `equals` | target | `read.path == source` after the write |
| `in_set` | target | `read.path` is one of `values` |
| `delta` | target | `read.path` after minus before equals `source` |
| `new_record_equals` | target | a record that is new in the collection has `path == source` |
| `unchanged` | frame | `read.path` is the same before and after |
| `others_unchanged` | frame | every record in the collection except the target is identical before and after |
| `count_delta` | count | the number of records in the collection changed by `source` |

Every check evaluates to `true`, `false`, or `null` (cannot be evaluated, for example because the write's result has no id to read back). A tool's verdict is `verified` when all evaluable checks hold, `failed` when any fails after polling, and `unknown` when none can be evaluated or the tool has no checks.

A failed verdict also says whether anything changed: `none` (every read we can compare looks exactly as before, so a retry is safe after a timeout) or `wrong` (something changed, but not as asked; do not retry).
