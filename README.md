# Signal Yard

[简体中文](README.zh-CN.md) · [Try the replay](https://sensmon3.github.io/signal-yard/) · [All demos](https://sensmon3.github.io/demos/)

A Python agent harness for answering questions about a codebase. Several workers can read the same checkout while each conversation keeps its own history in SQLite.

A worker finds the 30-day expiry for export files. Halfway through, the user says “I meant the share link.” It expires in 24 hours. What happens if the first worker finishes last?

[![Two workers follow separate tracks. A follow-up diverts the old answer before it reaches the inbox.](docs/yard.svg)](https://sensmon3.github.io/signal-yard/?run=redirect&step=15)

[See the late answer rejected](https://sensmon3.github.io/signal-yard/?run=redirect&step=15) · [Resume after a crash](https://sensmon3.github.io/signal-yard/?run=recovery&step=10) · [Wait for clarification](https://sensmon3.github.io/signal-yard/?run=clarify&step=3)

## Run it

Python 3.11 or newer. The local lookup uses the standard library and needs no key. From the repository root, run

```sh
python -m signal_yard demo --scenario redirect
python -m signal_yard ask --root signal_yard/fixture "How many attempts do webhooks get?"
```

Look for `stale` at the end of the first trace. Only the 24-hour answer makes it into thread #42's outbox. The second command finds three attempts in [webhooks.py](signal_yard/fixture/webhooks.py#L3) and returns the matching line.

## Bring your own thread

Run these commands with a fresh database. They import two [sample comments](examples/), then let two workers drain the queue.

```sh
python -m signal_yard --db demo.sqlite ingest examples/comment.json --repo paperkite/app --allow ada
python -m signal_yard --db demo.sqlite ingest examples/follow-up.json --repo paperkite/app --allow ada
python -m signal_yard --db demo.sqlite work --root signal_yard/fixture --jobs 2
python -m signal_yard --db demo.sqlite outbox
```

Reimporting a comment with the same ID and contents is safe. `ingest` assumes a trusted GitHub `issue_comment` file. It accepts `/yard ask`, `/yard reply` and `/yard cancel`. Nothing listens for webhooks or posts to GitHub.

For interactive use, leave `work --watch` running. In another terminal, use `open`, `reply` and `cancel` with the same database. [The operator notes](OPERATIONS.md) include a two-terminal example and the state transitions.

## Use a model

The default policy searches for literal text and quotes a line. To let a model choose tools, point it at a Chat Completions endpoint that supports JSON object responses. Replace `local-model` with the model your server exposes.

```sh
python -m signal_yard ask --root signal_yard/fixture --model local-model --endpoint http://127.0.0.1:8000/v1/chat/completions "When do share links expire?"
```

For an authenticated endpoint add `--api-key-env YARD_API_KEY` and set that variable yourself. The endpoint receives messages and tool observations, which can include source code. Use a small, trusted checkout without secrets. Keep the database outside it and use HTTPS for remote endpoints.

## What survives an interruption?

- A follow-up advances the thread revision. A late worker can leave a `stale` event but cannot deliver an answer for that revision.
- A crashed worker leaves its completed tool calls in SQLite. After the lease expires, another worker can pick up the same revision with a new token.
- An answer has to cite text the worker actually saw in this revision. The harness reads the line again before accepting it. This catches invented quotes, though a model can still misinterpret a real one.

The split between routing and workers takes inspiration from [DeepSeek's public Superagent prototype](https://github.com/deepseek-ai/dsh-superagent-prototype/blob/main/docs/003-execution.md). Signal Yard implements its own scheduler and read-only tools. It runs independently of DSH.

## Tests and replay data

```sh
python -m unittest discover -s tests
python -m lab.render
```

The tests use temporary files and a loopback model stub. The browser replays [recorded runs](docs/runs.js) from the same Python harness with a controlled clock. It never asks for credentials. The recovery scene drops a worker between steps. A [separate test](tests/test_store_crash.py) exits a child process mid-transaction.
