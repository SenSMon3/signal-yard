# Two return requests, four submissions

[简体中文](dispatch-infra.zh-CN.md) · [Run the experiment](../lab/dispatch_infra.py)

One customer got their parcel 12 days ago. The other got theirs 21 days ago.
Each asks for a return label twice. The second request for each order should
pick up the same job, even before a worker starts.

The [queue](https://github.com/SenSMon3/redis-inference-queue) accepts four
HTTP requests and puts two jobs on Redis Streams. Its TypeScript worker calls
[Model Ferry](https://github.com/SenSMon3/model-ferry) twice. Both calls reach
a local HTTP endpoint where [Batch Lane](https://github.com/SenSMon3/batch-lane)
can process the two rows together.

The provider recognizes just these two prompts. It suggests the
`eligibility` tool and the age of the order. The tool checks the return window
later. This command stops at the suggestion, before any label is printed.

## Run locally

Put those three trusted checkouts next to Signal Yard. In a fresh Python
3.11+ environment, run these commands from Signal Yard. Use Node.js 24 and
put Redis 7+ (`redis-server`) on PATH. On Windows, you can run the whole
experiment inside a Linux environment such as WSL.

```sh
python -m pip install ../model-ferry ../batch-lane
npm --prefix ../redis-inference-queue ci
python -m lab.dispatch_infra ..
```

The runner starts a password-protected Redis instance in a temporary directory
with persistence off. It uses loopback ports and stops its children on exit.
It takes no API key and ignores any existing `REDIS_URL`.

```json
{
  "submissions": 4,
  "jobs": 2,
  "provider_calls": 2,
  "batches": [2],
  "decisions": [
    {"name": "eligibility", "age_days": 12},
    {"name": "eligibility", "age_days": 21}
  ]
}
```

## Read the result

`[2]` means both requests fit in one batch. If the second arrives more than
a second after the first, the scheduler can return `[1, 1]`. The runner records
the split it observed. Neither result measures model throughput.

The check compares the job IDs, each job's event history, the gateway's
admission count and the batcher's completed rows. If the two ages come back
swapped, the run fails before a tool gets either suggestion. The
[offline tests](../tests/test_dispatch_infra.py) also cover extra arguments,
unexpected retries and jobs left pending.
