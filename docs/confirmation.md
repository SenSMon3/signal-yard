# A button for one question

[Try the three choices](https://sensmon3.github.io/signal-yard/dispatch/?lang=en&trial=open) · [简体中文](confirmation.zh-CN.md) · [Run the code](../lab/confirmation.py) · [Tests](../tests/test_confirmation.py)

> Can I return it? It arrived 9 days ago. Actually, I'll keep it.

The number was right. In [a local run](intent-eval.md) Qwen picked `eligibility(9)`, and the order record agreed. The customer had already said no.

In this example the harness asks the buyer before it looks up the return terms. The operator who approves a shipping label later has a different job. Clicking here gives the worker no way to print.

## Replay the mistake

Run `python -m lab.confirmation` from the repository root with Python 3.11 or later. It reads the saved model response, starts a new SQLite inbox for each choice and compares the result with [the browser recording](dispatch/confirmation.json).

| Buyer action | Result | Saved checks | Final replies |
| --- | --- | ---: | ---: |
| Keep the order | Cancel the thread | 0 | 0 |
| Send the same confirmation twice | Return the first receipt for the duplicate | 1 | 1 |
| Reply first, then use the old button | Reject the old click and wait for a fresh decision | 0 | 0 |

A saved check is one checkpoint. For a successful answer the worker reads the terms twice, once to decide and once to verify the quote before delivery.

## Wire up the button

Configure the worker with a subject that identifies the exact operation. This example serves one order per inbox. The host supplies both the order age and the wording of the question.

```python
from signal_yard.returns import CheckPolicy, ReturnCheck
from signal_yard.router import Router
from signal_yard.runner import Runner
from signal_yard.runtime import Confirmation, Harness
from signal_yard.store import Store

store = Store("buyer.sqlite")
router = Router(store)
router.submit("open", "R-009", "Can I return this?", actor="kim", event_id="message-1")
worker = Harness(
    store, "examples",
    policy=CheckPolicy(9, {"name": "eligibility", "age_days": 9}),
    evidence_tools={"eligibility": ReturnCheck(9, Runner(allowed={"eligibility"}))},
    confirmations={"eligibility": Confirmation("R-009/day9", "Check order R-009?")},
)
assert worker.drain(jobs=1)[0].state == "waiting"
card = store.outbox()[-1]
print(card["text"])
```

Show a button only for a waiting entry with `details.confirmation`. After the owner presses it, the trusted handler passes the **displayed** revision to the router. Looking up the latest revision here could confirm a newer question.

```python
router.confirm(card["thread"], card["rev"], actor="kim", event_id="click-1")
print(worker.drain(jobs=1)[0].state)
print(store.outbox()[-1]["text"])
```

Use a fresh directory or database name for a new run. The example supplies a fixed actor. A real host has to authenticate the buyer, bind the button to that session and give each click a stable delivery ID. Neither chat text nor GitHub issue comments can call `confirm`.

## What survives a restart

- [The store](../signal_yard/store.py) checks the owner, pending question and revision in the same write transaction that queues the confirmed turn. A second request with the same event ID and payload gets the original receipt. A different event ID for that expired question is rejected.
- Every worker using this database must agree on which tools require confirmation. The first binding records that set, even if empty. Use a separate inbox when changing the set. Stop older worker versions before enabling it.
- [The worker](../signal_yard/runtime.py) compares the tool, subject and exact question again after a restart. A new message or a different order needs a new decision. A cancellation detected before a protected read skips the read. A read already in progress can finish, but its answer cannot enter the outbox after cancellation.

This is an opt-in guard for registered evidence tools. It does not authorize payments, remote writes or printing. The [six-project label replay](dispatch.md) starts with two orders that already request a label and uses scripted model output. The model mistake above is a separate run.
