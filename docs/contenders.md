# Three workers, one interrupted reply

[简体中文](contenders.zh-CN.md) · [Experiment](../lab/contenders.py) · [Recorded run](../examples/contenders.json) · [Retry rules](defer.md)

Twelve orders were queued. One buyer withdrew. A worker stopped just after recording the return terms. **The eleven remaining buyers each got one local reply.** The replacement used the interrupted worker's observation and checked the terms again before delivery.

Run `python -m lab.contenders` from the repository root with Python 3.11+. It creates a temporary SQLite file and prints JSON. Add `--record` to replace the checked-in example. No credentials or network access are needed.

## Where the 24 claims came from

| Clock | Claims | What happened |
| --- | ---: | --- |
| 100 | 12 | One process gets a scripted eight-second delay on every order, releases each lease and exits. |
| 101 | 0 | The buyer of order 00 cancels. A probe at 107.999 finds no work. |
| 108 | 11 | Three fresh processes race for the same queue. The one holding order 01 calls `os._exit(73)` after its checkpoint commits. The others deliver ten replies. |
| 110 | 1 | A probe at 109.999 could not reclaim the lease. At 110 a fresh process takes order 01 with token 3 and publishes the eleventh reply. |

The contenders wait together at the start and again after each takes its first lease. This guarantees three participants even on a slow machine. The interrupted order's model call would raise an error on recovery, so reusing the checkpoint matters.

The [test](../tests/test_contenders.py) reruns the experiment and compares counts. It also injects duplicate records into the counter to make sure a repeated answer would be detected. The recorded run had zero double claims at 108, zero duplicate deliveries and zero replies to the cancelled buyer. Reclaiming order 01 at 110 is intentional.

## Reading the timings

The eight-second delay and two-second lease use a virtual clock. SQLite writes, process starts and the abrupt exit are real. The saved Windows run used Python 3.11.17 with `spawn`. It took 1,529.961 ms from starting the first process through the replacement's exit. The median successful claim and delivery took 61.858 ms.

Each sample starts just before claiming and ends after the local reply commits. It includes lock contention and any wait at the second barrier. The recovered reply's sample starts at the replacement's claim. The failed attempt and simulated wait are excluded. All eleven samples are in the JSON. They vary with the host. These results cover this local outbox and workload only. An external mailer or payment API would need its own delivery guarantees.
