# What happens during the eight-second wait?

[简体中文](gateway.zh-CN.md) · [Replay the queue](https://sensmon3.github.io/signal-yard/shift/?lang=en) · [Worker internals](defer.md)

Run these from the repository root with Python 3.11+. The [drill](../signal_yard/drill.py)
uses a temporary SQLite database and a real loopback HTTP server. The replies
are scripted. A virtual clock skips the wait. No key or model is needed.

```sh
python -m signal_yard drill --budget 12 --after 8
python -m signal_yard drill --budget 8 --json
python -m signal_yard drill --event cancel --json
python -m signal_yard drill --event late --json
python -m signal_yard drill --status 503 --event repeat --budget 20 --json
python -m signal_yard drill --status 401 --json
```

The first run gets a **429** on ticket A17. The worker records when to try
again and releases its slot. At one second B04 has an answer. At eight seconds
a new worker claims A17 and gets a **200**. The file expires first, so the
share link has six hours left.

| Change | HTTP calls for A17 | What stops the retry |
| --- | --- | --- |
| Eight-second budget | 429 | The next attempt would start exactly at the deadline. |
| Cancel while queued | 429 | Cancellation clears the wake-up. |
| Replacement arrives late | 429 | The deadline has passed by the next claim. |
| Repeated 503, 20-second budget | 503, 503 | The drill allows one retry. |
| 401 with a wait hint | 401 | Authentication failed. Check the credentials. |

## Inspect one retry

```sh
python -m signal_yard drill --trace-json shift.json
python -m pip install ".[trace]"
python -m signal_yard drill --otlp shift.pb
```

Pick a fresh file for each run. The first command needs only Python. The last
writes an OTLP `ExportTraceServiceRequest` without contacting a collector.
Under `harness.drill`, look for two `gateway.attempt` spans nested under
`agent.decide`. The first records HTTP 429 and an eight-second wait hint.
The other records HTTP 200. With `--event cancel` there is only one attempt.

A span measures elapsed machine time. The eight-second wait belongs to the
test clock in the event log. Trace fields hold counters and flags. Use
`--json` separately if you also need the answer and supporting code.
The [round-trip test](../tests/test_drill_trace.py) decodes the binary trace.

## Connect a worker

Retries are off by default. Enable them only for requests that are safe to repeat.
A timeout cannot tell you if a card was charged or a label printed.

Run `python -m signal_yard skills link-expiry` to review the instructions.
In Bash set `REV` to the reviewed `revision`, `DB` to a new private SQLite path,
`MODEL` to your model and `URL` to its full endpoint, including
`/v1/chat/completions`. Use trusted HTTPS or loopback HTTP. The model receives
the selected skill body, dialogue and tool observations.

```sh
python -m signal_yard --db "$DB" open link-a "The file has 6 hours left. How long will its share link work?"
python -m signal_yard --db "$DB" work --root signal_yard/fixture --jobs 1 \
  --endpoint "$URL" --model "$MODEL" --skill link-expiry --skill-revision "$REV" \
  --retry-window 30 --max-retries 1 --ttl 15 --timeout 3 --response-budget 6
python -m signal_yard --db "$DB" show link-a
```

If `work` reports `deferred`, look for `retry.retry_at` in `show`. Rerun only
`work` when due or add `--watch` to keep polling. A replacement gets a new
lease token. The [skill](skills.md) guides the model. A [selector suggestion](skill-eval.md)
never turns on retries.

## Three clocks

- `--retry-window 30` allows 30 seconds from first claim through publication.
  Only with this flag can you set `--max-retries` (default 2, here 1). Both
  limits survive restarts.
- `--timeout 3` limits each socket operation. `--response-budget 6` limits the
  whole exchange after connecting, excluding DNS and connection setup.
  A response that arrives after the revision deadline won't be used.
- `--ttl 15` gives a worker 15 seconds between lease renewals, capped by the
  revision deadline. Both transport limits must be below the TTL.

Only a 429 or 503 with **one** valid `Retry-After` header can schedule a retry.
The [parser](../signal_yard/backpressure.py) accepts 1–10 ASCII digits in seconds
or an HTTP date in GMT. It rounds up to whole seconds and waits at least one.
Duplicate headers, hints in the body and timeouts cannot schedule a retry.

## Restart with the same settings

When a [ChatPolicy](../signal_yard/model.py) uses a skill or opts into retries,
SQLite pins its `binding_id` to the revision. A different endpoint, model, retry
switch, skill name or revision blocks takeover before a second request.
The binding records whether a key is configured and excludes its value.
The workspace path is checked separately.

Use one trusted host and the same `--root` for workers sharing an inbox.
Keep tenants in separate databases. For a real process handoff, see
[three workers and an interrupted reply](contenders.md).
