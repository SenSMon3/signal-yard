# Signal Yard

Signal Yard is a Python runtime for agents that need to finish a job after a restart. It saves each step in SQLite. The included workers answer questions about local files and review return requests for [Triage Desk](https://github.com/SenSMon3/triage-desk).

[简体中文](README.zh-CN.md) · [Examples](docs/walkthrough.md) · [Retry demo](https://sensmon3.github.io/signal-yard/shift/?lang=en) · [Store returns](https://sensmon3.github.io/triage-desk/returns/?lang=en&view=shop)

## Quickstart

Requires Python 3.11 or later. The default worker uses local text search. You don’t need an API key.

```sh
git clone https://github.com/SenSMon3/signal-yard.git
cd signal-yard
python -m pip install .

signal-yard open issue-42 "Where is MAX_FILE_BYTES defined?"
signal-yard work --root signal_yard
signal-yard outbox --thread issue-42
```

The outbox entry includes a citation to [the matching line](signal_yard/workspace.py#L19).

```json
{"path": "workspace.py", "line": 19, "quote": "MAX_FILE_BYTES = 128 * 1024"}
```

## Running a worker

Use `signal-yard work --root ./src --watch` to process new questions as they arrive. By default, the CLI stores the queue and replies in `.yard/inbox.sqlite`.

If you update a question with `signal-yard reply` while a worker is processing it, the worker discards the old answer. Replies stay in the local outbox.

To use a model, pass `--endpoint` and `--model` to `work`. The endpoint must support the Chat Completions API. See [model configuration](docs/walkthrough.md#let-a-model-choose-tools) and [retry settings](docs/defer.md).

## Reviewing a return

A customer files on day 14. The worker picks up the request the next morning. Triage Desk saved the age of the order when the customer applied, so the worker still checks it against day 14.

Now change the note to “Tracking says delivered but it's not here.” The order is still within the return window. The worker asks staff to check the delivery scan before sending a return label. A cancellation discards a late review.

The [Vendure recording](https://sensmon3.github.io/demos/?lang=en&film=shop) follows a different order through inspection and a refund timeout. Triage Desk checks the original payment. The review worker never gets a store login.

[Run both services](https://github.com/SenSMon3/triage-desk#run-your-own-desk) · [Configure a separate worker](docs/aftercare.md)

## Reference

[Tool execution](docs/runner.md) · [MCP](docs/mcp.md) · [Deployment](OPERATIONS.md) · [Contributing](CONTRIBUTING.md)

Based in part on the [Superagent execution model](https://github.com/deepseek-ai/dsh-superagent-prototype/blob/main/docs/003-execution.md).

## License

[PolyForm Noncommercial 1.0.0](LICENSE.md) · [Notices](NOTICE)
