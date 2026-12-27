# Signal Yard

A Python agent harness that can put down a rate-limited request, answer the next one and resume the first after a restart. SQLite holds the conversation, tool results and outgoing replies.

[简体中文](README.zh-CN.md) · [Run the night shift](https://sensmon3.github.io/signal-yard/shift/?lang=en) · [Try the skill test](https://sensmon3.github.io/signal-yard/shift/?lang=en&view=skills) · [Return desk](https://sensmon3.github.io/signal-yard/dispatch/?lang=en)

[![Two requests share one worker. Watch the second finish while the first waits for a retry, then shorten the deadline.](docs/shift/night.gif)](https://sensmon3.github.io/signal-yard/shift/?lang=en)

## The gateway says to wait eight seconds

Run this from a checkout with Python 3.11 or later. It starts a scripted HTTP server on loopback, uses a temporary SQLite database and advances a test clock. The standard library is enough.

```sh
git clone https://github.com/SenSMon3/signal-yard.git
cd signal-yard
python -m signal_yard drill
```

| Time | A17 asks how long a share link will work | B04 asks how many times a webhook is sent |
| --- | --- | --- |
| 0 s | The gateway returns 429. Save the wake-up time and release the worker. | |
| 1 s | Waiting in SQLite. | The local search finds [three attempts](signal_yard/fixture/webhooks.py#L3). |
| 8 s | Another worker gets a 200. The [file expires first](signal_yard/fixture/exports.py#L5-L10), in six hours. | Already answered. |

Now give A17 [exactly eight seconds](https://sensmon3.github.io/signal-yard/shift/?lang=en&budget=8). The worker knows at the first 429 that it would be too late to retry.

```sh
python -m signal_yard drill --budget 8
python -m signal_yard drill --event cancel
python -m signal_yard drill --trace-json shift.json
```

The [20 replays](docs/gateway.md) also cover a late takeover, two 503s and a 401. For an actual process exit, run `python -m lab.contenders`. In the [recorded run](docs/contenders.md), one of twelve buyers cancelled and one worker died after a checkpoint. The other eleven buyers each got one local reply.

## Which skill would you trust?

> My password expires on Friday. Where do I change it?

Neither bundled skill can help. Qwen2.5 0.5B picked `link-expiry`. When I reversed both the list and the allowed values in the schema, it picked `retry-budget`.

[Inspect all 72 picks](https://sensmon3.github.io/signal-yard/shift/?lang=en&view=skills&sample=enPwd). On [24 English and Chinese prompts](docs/skill-eval.md), names alone scored 12/24. Descriptions brought that to 14/24. Reversing the order brought it down to 8/24. This is one small local model on a fixed set of questions.

```sh
python -m signal_yard skills
python -m signal_yard skills link-expiry
python -m lab.skill_eval
```

The [selector](docs/skills.md) suggests a name and revision. You decide whether to pass them to a worker. The host keeps the tool list and checks the evidence. With retries enabled or a skill attached, a worker using a different model, endpoint or skill revision can't take over that turn.

## What happens when the user changes their mind?

- [“I meant the share link.”](https://sensmon3.github.io/signal-yard/?lang=en&run=redirect&step=15) The first search can finish. Only the new answer reaches the outbox.
- [“Did it print?”](https://sensmon3.github.io/signal-yard/dispatch/?lang=en&step=lost) The printer took the job, then went quiet. Compare a printer that remembers request IDs with one that forgets them. [Six projects, one return](docs/dispatch.md).
- [“Where did 24 hours come from?”](docs/walkthrough.md) Ask about a checkout, import a thread or plug in a Chat Completions endpoint. A matching quote proves what the file says. The model can still draw the wrong conclusion.

## Use it in a project

```sh
python -m pip install .
signal-yard ask --root signal_yard/fixture "How many attempts do webhooks get?"
```

The core has no runtime dependencies. With uv, use `uv pip install --link-mode copy .` because the file reader rejects hard links. For binary traces install `python -m pip install ".[trace]"` and run `signal-yard drill --otlp shift.pb`.

| If you're working on… | Start here |
| --- | --- |
| A worker that can restart | [Retry rules](docs/defer.md) · [Memory](docs/memory.md) · [Tool processes](docs/runner.md) |
| Other clients and services | [MCP over stdio](docs/mcp.md) · [Redis and model routing](docs/dispatch-infra.md) · [Wasmtime](docs/wasm.md) |
| Operations and tests | [Deployment limits](OPERATIONS.md) · [Reproduce a race](CONTRIBUTING.md) · [Test a confirmation](docs/confirmation.md) |

The split between routing and execution came from [DeepSeek's Superagent prototype](https://github.com/deepseek-ai/dsh-superagent-prototype/blob/main/docs/003-execution.md). Signal Yard runs independently.

[PolyForm Noncommercial 1.0.0](LICENSE.md) · [Notices](NOTICE)
