# A gateway asks for eight seconds

[简体中文](defer.zh-CN.md) · [Worker](../signal_yard/runtime.py) · [Tests](../tests/test_defer.py) · [Process race](contenders.md)

The gateway replies with `429 Retry-After: 8`. Another customer is waiting. The worker saves the wake-up time in SQLite, releases its lease and takes the next request. No thread has to sleep for those eight seconds.

## Run one turn

Run this from the repository root with Python 3.11+. The first policy stands in for the 429. The second uses a saved tool suggestion and checks [the return policy](../examples/returns.md) on disk. Only the clock and model replies are scripted.

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from signal_yard.returns import CheckPolicy, ReturnCheck
from signal_yard.runner import Runner
from signal_yard.runtime import Harness, RetryLater
from signal_yard.store import Store


class Busy:
    def decide(self, messages, steps):
        raise RetryLater(8)


with TemporaryDirectory() as tmp:
    db = Path(tmp) / "inbox.sqlite"
    store = Store(db)
    store.submit("q1", "order-9", "kim", "Can I return it?", kind="open", now=100)
    first = Harness(store, "examples", clock=lambda: 100, policy=Busy(),
                    retry_window=30, max_retries=1, max_attempts=1)
    assert first.claim("one").run().state == "deferred"
    pending = store.retry_status("order-9")
    assert (pending["retry_at"], pending["deadline"]) == (108, 130)
    assert store.outbox() == []

    now = 107
    second = Harness(
        Store(db), "examples", clock=lambda: now, max_attempts=1,
        policy=CheckPolicy(9, {"name": "eligibility", "age_days": 9}),
        evidence_tools={"eligibility": ReturnCheck(9, Runner(allowed={"eligibility"}))},
    )
    assert second.claim("two") is None
    now = 108
    result = second.claim("two").run()
    assert (result.state, result.rev, result.token) == ("done", 1, 2)
    print(store.outbox()[0]["text"])
```

The result is `Day 9 is within the 14-day return window.` Change the first worker's window to five seconds and it will fail immediately with `reason="deadline"` instead of scheduling the read.

## Using an HTTP gateway

For a replay-safe endpoint, pass `honor_retry_after=True` to [ChatPolicy](../signal_yard/model.py) and set `retry_window` on the harness. The CLI enables both with `--retry-window 30 --max-retries 1`. Only a 429 or 503 with one [valid Retry-After header](../signal_yard/backpressure.py) triggers this path. An ambiguous header or a delay mentioned in the response body cannot schedule work.

## Who can take over

With retry headers enabled or a skill active, ChatPolicy supplies a `binding_id`. The first claim stores that fingerprint for the current revision. A worker with a different endpoint, model, retry setting or skill revision gets `InputRejected` before it receives the conversation. A plain `Store.claim()` also fails. Even an expired task needs the matching worker to record its failure. The original deadline and retry allowance remain in force.

Restart with the same route, skill and authentication mode. The fingerprint includes whether a bearer key was supplied, so you can rotate the key. It contains no key material. Your host still supplies the client, credentials and tools. A custom policy can expose a stable lowercase SHA-256 digest as a `binding_id` attribute or property.

The binding belongs to one revision. While its wake-up is in the future, a local worker can process another order. Once a bound revision reaches the front of the ready queue, an incompatible worker stops there. A new question can select a different policy and carries the earlier conversation, so route the whole thread within the same trust boundary. This check prevents accidental handoffs among cooperating workers. It does not authenticate processes with direct access to the database.

## What gets retried

Only trusted host code can raise `RetryLater(delay)`. Pass a positive, finite number of seconds. The harness never interprets customer text or model output as a scheduling instruction.

| Event phase | Next worker |
| --- | --- |
| `decide` | Calls the policy again with the same dialogue and saved steps. The audit name is `model`. |
| `inspect` | Calls the selected evidence tool directly. Existing [confirmation rules](confirmation.md) still apply. |
| `verify` | Keeps the original observation. It resolves the saved facts and checks them again before publishing an answer. Changed evidence requires a fresh observation. |

A successful evidence check normally reads twice, once to observe and once to verify. Count gateway calls inside the adapter. Neither the number of reads nor the number of lease tokens is an HTTP request count. Keep `resolve` free of I/O. Use a separate idempotency mechanism for writes.

## Time and recovery

- `retry_window` defaults to `None` (disabled). When set, it bounds the **whole revision** from first claim to publication, including any successful call. Its absolute deadline and `max_retries` (default 2) survive a restart. Use the same clock across processes. A request already in flight may finish late, so also set transport timeouts.
- A successful deferral returns `deferred` to that worker. The inbox shows `queued` until another worker takes the revision. `drain()` exits when no work is ready. Run it again later or use `watch()`. The next claim gets a higher token. An intentional release refunds that lease's attempt without erasing earlier crashes.
- `store.retry_status(thread, rev=None)` reads the current or specified budget without waking a worker. Before first claim it returns `None`. Check `retry_at` for a pending wake-up and `retries` for accepted delays. Each `deferred` event keeps the phase, tool and times in `details`. Replies and cancellations retire pending wake-ups.
- A wake-up must fall strictly before the deadline. A late worker records a failure when it checks the lease or next polls the queue. There is no background expiry timer. Other failure codes include `retry_limit`, `retry_disabled` and `attempts_exhausted`. Failure entries in the local outbox carry a reason, never a proposed successful answer.
- Stop older workers before upgrading. Opening the database adds tables without replacing receipts, messages or checkpoints. Old turns have no recorded route. Use the intended worker for the first takeover. Its binding is saved when present. A stored time budget survives the upgrade.
