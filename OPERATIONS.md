# Running Signal Yard

[README](README.md) · [简体中文](README.zh-CN.md) · [Trace viewer](https://sensmon3.github.io/signal-yard/)

## When a model asks you to wait

Run [the two-ticket drill](docs/gateway.md) before enabling retries. Use
`work --retry-window` only for repeatable requests. A deferred job releases
its worker and keeps its absolute deadline in SQLite. A later `work` invocation
can pick it up. Keep the model, endpoint, retry switch, skill revision and
root consistent within a queue. The [binding](docs/defer.md) prevents an
accidental change of policy during a turn. Isolate tenants and credentials
in separate databases.

For [skill suggestions](docs/skills.md), keep the routing cache outside the
readable checkout. Review the skill before passing `--skill` and
`--skill-revision`. With uv, use `uv pip install --link-mode copy .` so the
bundled tools and skill files pass the same hard-link checks as user files.

## Two terminals, one inbox

Use the repository root in both terminals. The first worker binds the database to the absolute path of the checkout. For a different checkout, choose a new `--db`. Keep both on a single machine.

In the first terminal, run

```sh
python -m signal_yard --db local.sqlite work --watch --root signal_yard/fixture --jobs 2
```

In the second, start two threads. `--id` gives each submission a stable identity if the caller has to retry it.

```sh
python -m signal_yard --db local.sqlite open exports "When do export files expire?" --id m1
python -m signal_yard --db local.sqlite open hooks "How many attempts do webhooks get?" --id m2
python -m signal_yard --db local.sqlite reply exports "I meant share links" --id m3
python -m signal_yard --db local.sqlite threads
python -m signal_yard --db local.sqlite show exports
python -m signal_yard --db local.sqlite events --thread exports
python -m signal_yard --db local.sqlite outbox --after 0
```

The local worker is fast. You might see both answers if the first one was already committed when the follow-up arrived. `demo --scenario redirect` forces the opposite order. `cancel exports` closes the thread permanently. Stop the watcher with Ctrl+C.

For batch jobs omit `--watch`. Workers drain whatever they can claim now. A future lease expiry needs a later run or a watcher. The batch command exits with 1 if it records any failures and 2 for a usage or configuration error. A request for clarification is a successful handoff to the user.

## Follow one revision

| Event | Thread state | What the next worker sees |
| --- | --- | --- |
| `open` | `queued` | First message, revision 1 |
| `claim` | `running` | History, current checkpoints and a new lease token |
| `checkpoint` | `running` | A completed read, search, file listing, evidence check or validation error |
| `waiting` | `waiting` | A clarification question in the outbox, no worker occupied |
| `reply` | `queued` | Previous messages, new revision and no inherited tool results |
| `done` or `failed` | `done` or `failed` | One local response for this revision. Its owner can follow up |
| `cancel` | `cancelled` | No further work on this thread |
| `stale` | unchanged | The old worker lost its lease or revision. Its proposed answer stays out of the outbox |

[The router](signal_yard/router.py) checks the command and actor before handing it to [the store](signal_yard/store.py). The store takes SQLite's writer lock, checks the intake ID and thread owner, and records the submission in one transaction. Reusing an ID with a different submission fails. The local actor label and imported JSON are supplied by the caller. Authenticate them at the boundary of any service you build around this code.

[The scheduler](signal_yard/runtime.py) renews a lease before each decision. The model call and file operations happen outside the transaction. A write checks the thread, revision, worker, token, running state and deadline. Recording a response, finishing the thread and logging that transition share one commit.

After a crash, the next claim on an expired lease increments its token. Only committed checkpoints survive. In-flight calls can run twice and cancellation cannot interrupt a request already sent. Keep downstream actions idempotent. The local outbox is an append-only history. A separate publisher would need to check the current thread, deduplicate deliveries and handle its own retries.

## Expiry rules

```sh
python -m lab.deadline --hours 6 --scope single
python -m lab.deadline --hours 6 --scope conflict
python -m lab.deadline --hours 6 --scope legacy --lang zh
```

The first run ends in `done`. The second puts two candidate policies in the checkout, sends a question and releases the lease. The third follows that question with a filename and reads the selected rule in revision 2. Inspect the `checkpoint` and `waiting` events, then compare the second outbox entry with the quoted source.

The `deadline` tool accepts no model arguments. It looks for one whole-number duration in the user's question. “The file has 90 minutes left” and “the file is 714 hours old” describe different inputs. Estimates and ranges need clarification. A follow-up can supply the missing time or select one relative Python filename in backticks. After a conflict, the worker also accepts a listed filename on its own. The recorded time values are seconds. The browser slider covers 0–48 hours.

[The source reader](signal_yard/bounds.py) accepts a small module with a direct `timedelta` import from `datetime`, integer duration constants, and one function returning the earlier of two timestamp-plus-constant expressions. The file timestamp can be called `created`, `uploaded`, `generated` or `exported`. The link timestamp can be `shared`, `linked` or `issued`. Each can have an `_at` suffix. The order of the terms in `min` and the constant names can vary.

The scanner considers visible `.py` files that mention `timedelta` and call `min` or `max`. It asks for clarification when several candidates match, the scan is incomplete or the candidate falls outside the supported syntax. Keep the module within 16,384 characters and each line within 500. Dynamic configuration, reassignments and multi-line calculations fall outside that grammar. The reader never imports the module.

## Add a read-only check

Pass trusted Python objects through `Harness(..., policy=my_policy, evidence_tools={"workers": check})`. A custom policy selects the tool with `{"tool": "workers", "args": {}}`. The bundled Chat Completions adapter exposes the built-in check only. See [the two-config example](tests/test_evidence_tools.py) for a runnable implementation.

1. `inspect(workspace, messages)` reads the source and returns a JSON object. Include a `citations` array of literal `path`, `line` and `quote` records for any eventual answer. SQLite saves this observation. Keep it deterministic so a second read of unchanged files produces the same data.
2. `resolve(messages, observation)` returns an `ask` or `answer` action and a separate JSON object for the audit trail. A replacement worker can resume here. Return a reason in the observation when you expect a missing field or an ambiguous result, then ask the user to clarify.
3. Before delivery the harness checks every quote against this observation and disk, then calls `inspect` again. A changed result saves feedback and repeats the check within the same step budget. The outbox exposes the audit object under `details` using the tool name.

Register the same checks on all workers sharing an inbox. A missing tool fails the revision. If a check raises an exception or returns invalid data, the affected revision ends with `evidence_error`. Other workers keep running. Each observation and audit object has a 128 KiB limit. Check implementations run as trusted Python application code. Review them before registration and keep them free of side effects.

## Limits worth knowing

- Defaults are two worker slots, three claims per revision, eight decisions and a 60-second lease. Expiry can cause another claim. A malformed model response fails the revision immediately. Use a follow-up to retry after fixing the endpoint.
- The socket timeout defaults to 25 seconds per operation. A slow response can outlast a lease. When `--model` is set, the CLI stops the connected exchange after 75% of the lease duration (45 seconds by default, capped at one hour), even if data keeps arriving. Set `--response-budget 35` to choose a shorter cap. Library callers constructing `ChatPolicy` directly must set `response_budget` to opt in. The timer starts after connection setup. DNS, TCP, TLS, parsing and SQLite are outside that budget. Interrupting a socket does not cancel work at the provider. Leave headroom under `--ttl` for the whole decision.
- Each worker chooses its own output policy. Pass `--quotes-only` to every worker on a shared inbox if completed replies should contain only verified quotes. The flag affects answers, not clarification questions or errors. Each quote must include at least two Unicode letters or numbers. For an isolated symbol, quote more of the line. No check here establishes relevance or factual consistency.
- [File tools](signal_yard/workspace.py) scan at most 1,024 entries and 128 files, skip files over 128 KiB, return up to 20 search hits and read at most 80 lines at a time. They expect a stable UTF-8 tree. File filters can miss sensitive material. Stage a clean copy before using a remote model.
- The database contains messages, observations and file paths. Keep it private. A citation check can detect a changed quote when the file is read again. Filesystem reads and SQLite commits do not share a snapshot.
- [The model adapter](signal_yard/model.py) sends one JSON request per decision. The request limit is 1 MiB and the response limit is 128 KiB. Long threads need a fresh inbox thread once they exhaust that budget.

## Reproduce a trace

```sh
python -m signal_yard demo --scenario recovery --json
python -m signal_yard demo --scenario clarify
python -m lab.render
git diff --exit-code -- docs/runs.js
```

[The replay driver](signal_yard/replay.py) controls the order of steps and clock ticks. [The renderer](lab/render.py) derives English and Chinese labels from the recorded events. The browser can replay a single step without running Python.
