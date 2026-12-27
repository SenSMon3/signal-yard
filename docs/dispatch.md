# Did the label print?

[Try the return desk](https://sensmon3.github.io/signal-yard/dispatch/?lang=en) · [简体中文](dispatch.zh-CN.md) · [Run data](dispatch/orders.json)

Order R-184 arrived 12 days ago. You approve a return label. The printer accepts the job and the reply disappears. Should you send the same request again?

It depends on what the printer remembers. In these runs a separate SQLite database stands in for the printer. Its request log and its labels are different tables.

| What the desk sees | What it does | Requests | Labels |
| --- | --- | ---: | ---: |
| [Lost reply, keyed printer](https://sensmon3.github.io/signal-yard/dispatch/?lang=en&printer=retry&step=lost) | Retry with the same ID | 2 | 1 |
| [Lost reply, no keys](https://sensmon3.github.io/signal-yard/dispatch/?lang=en&printer=manual&step=lost) | Look up the original label before recording a receipt | 1 | 1 |
| Reply arrived | Reuse the saved receipt | 1 | 1 |
| Reviewer declined | Stop before delivery | 0 | 0 |

The [receiver experiment](../lab/dispatch_receipt.py) drops the acknowledgement after the printer commits. It reopens both databases and advances the ledger clock by 101 ms on a 100 ms lease. The manual branch scripts a reviewer who finds exactly one label for that order. In real use the operator has to check the receiving system. An empty lookup is inconclusive.

## A change while the worker is reading

[Switch to R-205](https://sensmon3.github.io/signal-yard/dispatch/?age=21&policy=during&lang=en). It arrived 21 days ago. The handbook said 30 days at intake. Before the worker can publish its answer, line 3 changes to 14.

- A prior change invalidates the [stored note](memory.md) before retrieval. A change during the check makes the [harness](../signal_yard/runtime.py) discard its draft and request a fresh observation.
- The [read-only process](runner.md) can check the handbook. It cannot print. With `--wasm` an [import-free rule](wasm.md) checks the same two numbers before the answer enters the outbox. A disagreement records a failure and stops the order.
- [Source Window](https://github.com/SenSMon3/source-window) checks the old and current citations. The host passes only eligible orders to [Tool Receipts](https://github.com/SenSMon3/tool-receipts). Approval covers the order, delivery age and policy revision.

Each branch starts in a fresh temporary directory. Four eligible combinations of order and policy each get four delivery paths. Two more combinations are too late for a return. That's 18 runs in all. The example assumes a trusted, local handbook. It can't lock a remote policy service and a printer in a single transaction.

What if the buyer changes their mind? [The confirmation experiment](confirmation.md) uses a separate model response and a real inbox to test an old button, a cancellation and a duplicate click.

## Reproduce the recording

Run from this checkout with Python 3.11 or newer. The first command only checks the [saved data](dispatch/orders.json). It rejects swapped orders, missing cases, broken span trees and unexpected receipt histories.

```sh
python -m lab.dispatch
```

To run the workers, put [Source Window](https://github.com/SenSMon3/source-window) and [Tool Receipts](https://github.com/SenSMon3/tool-receipts) next to Signal Yard. Use a fresh virtual environment and SQLite with FTS5.

```sh
python -m pip install ".[wasm,trace]" ../source-window ../tool-receipts
python -m lab.dispatch --rebuild --wasm --otlp run.pb --write local.json
python -m lab.dispatch --check local.json
```

`--rebuild` reuses two recorded tool suggestions. For the complete run, also prepare the [queue, gateway and batcher](dispatch-infra.md). Check out the five trusted revisions in [CI](../.github/workflows/ci.yml) to match this recording.

```sh
python -m lab.dispatch --live .. --wasm --otlp full.pb --write live.json
```

The live run starts temporary services on loopback. Node executes code from the queue checkout. Only use a directory you trust. The provider returns scripted suggestions. Four submissions made two Redis jobs, two Model Ferry requests and one batch of two rows. A slower machine can split the batch. The same two suggestions feed all 18 branches.

## Read the trace

Expand **Inside the six projects** in the demo. For each order the recording stores `[name, parent index, start µs, end µs]`. Times are relative to that branch. They include local SQLite work and starting Python processes. Playback is slowed down. These numbers don't measure model speed or human response time.

The [tracer](../signal_yard/tracing.py) records a fixed set of names, counters and flags. It leaves out prompts, file contents and exception text. `--otlp` writes a binary [OTLP](https://opentelemetry.io/docs/specs/otlp/) request locally. It never sends it to a collector.

```python
from pathlib import Path
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

record = ExportTraceServiceRequest.FromString(Path("full.pb").read_bytes())
spans = record.resource_spans[0].scope_spans[0].spans
for span in spans:
    if span.name == "receipt.recover":
        print({a.key: a.value.int_value for a in span.attributes if a.value.HasField("int_value")})
```

To use the two read-only checks from an MCP client, see [the stdio example](mcp.md). Printing stays in the host application.

## Check the browser replay

The [browser tests](../tests/browser/dispatch.test.cjs) click through all 18 outcomes in each language. They compare the counters with the receipt data, switch languages with an old confirmation open, and reject a recording with a duplicate branch. The test serves files from this checkout in memory. It makes no requests to the public demo.

Use Node.js 24 and Chrome. Set `CHROME_PATH` if the browser is installed outside its usual location.

```sh
npm --prefix tests/browser ci --ignore-scripts
npm --prefix tests/browser test
```
