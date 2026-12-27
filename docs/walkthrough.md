# From a changed question to a missing receipt

[Signal Yard](../README.md) · [简体中文](walkthrough.zh-CN.md) · [Retry a failed model call](gateway.md)

## Did the label print?

The printer took the job. Its reply never arrived. [Try the same ID again](https://sensmon3.github.io/signal-yard/dispatch/?lang=en&step=lost&printer=retry), then [switch to a printer that forgets IDs](https://sensmon3.github.io/signal-yard/dispatch/?lang=en&step=lost&printer=manual).

[![A return on day 12. One print request, no receipt yet.](dispatch/desk.png)](https://sensmon3.github.io/signal-yard/dispatch/?lang=en&step=lost)

[Order R-205](https://sensmon3.github.io/signal-yard/dispatch/?lang=en&age=21&policy=during&step=check) gets stuck earlier. The handbook changed from 30 days to 14 while the agent was reading it. The package arrived 21 days ago.

The [18 recorded paths](dispatch.md) use six local projects, scripted model replies and a SQLite stand-in for the printer. [Follow two jobs through Redis and the gateway](dispatch-infra.md), or inspect the [memory lookup](memory.md), [tool process](runner.md) and [Wasmtime policy](wasm.md). There’s also a [stdio MCP server](mcp.md) if you want to call the read-only tools from another client.

### What the model missed

“Actually, I’ll keep it.” Qwen2.5 0.5B still proposed checking the return. It picked the right intent on [8 of 16 messages](intent-eval.md) in a separate local run. [Try the buyer’s side](https://sensmon3.github.io/signal-yard/dispatch/?lang=en&trial=open) to see what happens when an old confirmation arrives after a new message.

From a checkout with Python 3.11 or later, these commands check the label recording, score the saved model replies and [run the confirmation test](confirmation.md). No API key needed.

```sh
python -m lab.dispatch
python -m lab.intent_eval
python -m lab.confirmation
```

## A 24-hour link to a file that disappears in six hours

The original search quoted `LINK_TTL` and missed the earlier deadline. [Try the slider](https://sensmon3.github.io/signal-yard/?run=deadline&hours=6) or ask the same question locally with Python 3.11+.

```sh
python -m signal_yard ask --root signal_yard/fixture "When does a link expire if the file has only 6 hours left?"
```

> The link works for 6 hours. The file expires first.

The worker reads [both constants and the call to `min`](../signal_yard/fixture/exports.py#L5-L10). The reply includes all three lines and the arithmetic in `details.deadline`. The worker repeats the lookup before saving its answer. A second file can change the result even if none of the quotes changed.

[Add a second rule](https://sensmon3.github.io/signal-yard/?run=deadline&hours=6&policy=conflict). The worker asks which file to use. Pick `legacy.py` and the same link lasts four hours. The [local experiment](../lab/deadline.py) creates that second file in a temporary directory.

```sh
python -m lab.deadline --hours 6 --scope legacy
```

This check reads a [small subset of Python](../OPERATIONS.md#expiry-rules) without importing the files. For a different kind of check, register a [read-only tool](../OPERATIONS.md#add-a-read-only-check) in your own worker.

## Ask about a file

Run these from the repository root. The offline worker uses the standard library. You don't need a model or an API key.

```sh
python -m signal_yard demo --scenario redirect
python -m signal_yard ask --root signal_yard/fixture "How many attempts do webhooks get?"
```

The first command plays through a correction in thread #42. The last event is `stale`. The second command searches the example files and quotes [webhooks.py, line 3](../signal_yard/fixture/webhooks.py#L3). Webhooks get three attempts, including the first delivery.

## Follow-ups and worker restarts

[![A follow-up changes the active question while the first worker is still searching.](yard.svg)](https://sensmon3.github.io/signal-yard/?run=redirect&step=15)

In [this run](https://sensmon3.github.io/signal-yard/?run=redirect&step=15), worker A finds the 30-day expiry for exported files. The user has already clarified that they meant share links. Worker B finds the 24-hour limit and finishes first.

```sh
python -m lab.crossing follow-up
```

```text
follow-up  A=stale   B=done  outbox=1  Share links expire after 24 hours.
```

Both workers finished, but only B's answer is in the outbox. Add `--json` to see both proposals. [The lab](../lab/crossing.py) runs a scripted model over local HTTP. Run `python -m lab.crossing` to include a worker crash and a response that outlives its lease.

| Event | Worker behavior |
| --- | --- |
| A follow-up arrives | Start a new revision. An unfinished search on the old revision can log `stale` but can't add a reply. |
| [A worker exits](https://sensmon3.github.io/signal-yard/?run=recovery&step=10) | Once the lease expires, the next worker can reuse completed tool calls from that revision. |
| A lease expires while waiting for SQLite | Check the lease again after acquiring the write lock and discard the expired reply. |

[Waiting for clarification](https://sensmon3.github.io/signal-yard/?run=clarify&step=3) leaves the thread open. If a reply was already in the outbox when the follow-up arrived, it stays there.

## Import a thread

Start with a fresh database. Import the two [sample comments](../examples/), run two workers and read the local outbox.

```sh
python -m signal_yard --db demo.sqlite ingest examples/comment.json --repo paperkite/app --allow ada
python -m signal_yard --db demo.sqlite ingest examples/follow-up.json --repo paperkite/app --allow ada
python -m signal_yard --db demo.sqlite work --root signal_yard/fixture --jobs 2
python -m signal_yard --db demo.sqlite outbox
```

`ingest` reads trusted GitHub `issue_comment` files and understands `/yard ask`, `/yard reply` and `/yard cancel`. Reimporting the same ID and contents is safe. There's no webhook listener and nothing posts to GitHub.

For a live session, leave `work --watch` running and use `open`, `reply` or `cancel` in another terminal with the same database. See [the two-terminal example](../OPERATIONS.md).

## Let a model choose tools

The model can search, read files or choose the same `deadline` check. The two-limit check runs only when the model selects that tool. A plain search may still return just the 24-hour quote. Use a Chat Completions endpoint with JSON object support and replace `local-model` with its model ID.

```sh
python -m signal_yard ask --root signal_yard/fixture --model local-model --endpoint http://127.0.0.1:8000/v1/chat/completions "When do share links expire?"
```

If the endpoint requires a key, set `YARD_API_KEY` and pass `--api-key-env YARD_API_KEY`. The server receives messages and tool results, including code. Use a small checkout without secrets, keep the database outside it and use HTTPS for remote endpoints.

The socket timeout defaults to 25 seconds. The HTTP exchange gets 45 seconds once connected. DNS, connection setup and TLS take extra time. Use `--response-budget 35 --ttl 60` to leave room for setup and database writes. [Timeout details](../OPERATIONS.md#limits-worth-knowing)

### Citation checks

Signal Yard verifies that the worker saw each quote and that the cited text is still at the same location on disk. It rejects a single letter or punctuation mark. In [one test](../tests/test_evidence.py), the model quotes “24 hours” correctly and answers “999 hours.” The quote passes.

Add `--quotes-only` to `ask` or every `work` process to return just the verified excerpts. The model still chooses which passages to quote.
