# Can this parcel still go back?

[简体中文](runner.zh-CN.md) · [Return policy](../examples/returns.md) · [Tests](../tests/test_runner.py)

A buyer calls on day 14. The desk checks the signed-off return policy. Printing a label needs a separate decision.

```python
from signal_yard.runner import Runner, RunnerError
from signal_yard.workspace import Workspace

desk = Runner(allowed={"lookup", "eligibility"}, timeout=3)
policy = {"returns.md": Workspace("examples").document("returns.md")}
decision = desk.run("eligibility", {"age_days": 14}, documents=policy)
print(decision["eligible"], decision["citations"][0]["line"])  # True 3
try:
    desk.run("print", {}, documents={})
except RunnerError as exc:
    print(exc.code)  # denied
```

Run from the repository root with Python 3.11+. The host picks the document and gets the delivery age from the order. The model can request an operation. It has no say in which files to read or which capabilities to grant.

## Two read-only operations

- `lookup` takes a single-line `query` of up to 200 characters. It searches for literal text, ignoring case. Results follow filename and line order. Set `limit` to 1–10, default 5. A further match sets `truncated` to true.
- `eligibility` takes an integer `age_days` from 0 to 100,000. A dedicated policy file must contain one line in the exact form `Returns accepted within 14 days of delivery.` The number can be 1–9999. Blank lines and the heading `# Returns` are optional. A second sentence, even an identical rule, stops the check. The final day counts.

Both return `citations` with the document name, one-based line number and exact quote. Recheck the source if it can change between the read and the decision. Give the worker a complete, reviewed policy. A search excerpt could omit an exception.

## What crosses the process boundary

`snapshot(documents)` checks names and text, copies the dictionary and normalizes line endings before the first request. It measures the JSON after escaping and reserves room for a full query. `Runner.run` repeats the check and bounds the final message. The names are relative labels for supplied text. The worker never opens those paths. A caller that supplies raw text must remove any secrets before calling.

| Per call | Bound |
| --- | --- |
| Markdown and text files | 16, with a combined 128 KiB of UTF-8 text |
| Lines | 4,096 across the snapshot, including trailing blanks, up to 500 characters each |
| JSON over pipes | 256 KiB in, 32 KiB out |
| Timeout | 3 seconds by default, positive and at most 60 seconds |

An unlisted operation fails before a child starts. For an allowed call the host starts a fresh Python interpreter with `-I -S -B`. The environment is empty except for `SystemRoot` on Windows. The timeout covers the pipes and child lifetime. OS process creation and cleanup may take longer. The host kills and waits for a stuck worker. Linux also caps the child's virtual address space at 192 MiB, subject to any lower existing limit.

The child runs the [bundled code](../signal_yard/_worker.py) with the account's OS permissions. Only those two trusted operations belong here. Keep third-party Python out of this worker. For a merchant's arithmetic rule, see the [optional WebAssembly check](wasm.md).

A valid late return has `eligible=False`. A failure raises `RunnerError`. Use `exc.code` for logs. `missing_rule` and `ambiguous_rule` need policy review. `denied`, `invalid` and `limit` concern the request. `timeout` or `worker` means there is no usable decision.
