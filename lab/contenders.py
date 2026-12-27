"""Race spawned workers for the same due revisions. No broker or network is involved."""

import argparse
import json
import multiprocessing
import os
import sys
import time
from collections import Counter
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from signal_yard.runtime import Harness, RetryLater
from signal_yard.store import Store

ORDERS = tuple(f"order-{n:02d}" for n in range(12))
CANCELLED, INTERRUPTED = ORDERS[:2]
WORKERS = ("red", "blue", "green")
START, DUE, TTL = 100, 108, 2
CRASH = 73
QUOTE = "Returns accepted within 14 days of delivery."
RECORD = Path(__file__).resolve().parents[1] / "examples" / "contenders.json"


def _check(condition, message):
    if not condition:
        raise RuntimeError(message)


class _Policy:
    def __init__(self, now):
        self.now = now

    def decide(self, messages, steps):
        if self.now == START:
            raise RetryLater(DUE - START)
        _check(self.now == DUE, "Recovery called the model instead of using the checkpoint")
        return {"tool": "terms", "args": {}}


class _Terms:
    def inspect(self, workspace, messages):
        quote = workspace.document("returns.md").splitlines()[0]
        return {"citations": [{"path": "returns.md", "line": 1, "quote": quote}]}

    def resolve(self, messages, observation):
        args = {"text": observation["citations"][0]["quote"], **observation}
        return {"tool": "answer", "args": args}, {}


def _harness(root, now):
    return Harness(
        Store(root / "inbox.sqlite"),
        root / "policy",
        policy=_Policy(now),
        evidence_tools={"terms": _Terms()},
        clock=lambda: now,
        ttl=TTL,
        max_attempts=2,
        retry_window=30 if now == START else None,
        max_retries=1,
    )


def _load(root):
    worker = _harness(root, START)
    for order in ORDERS:
        worker.store.submit(order, order, "buyer", "Return window?", kind="open", now=START)
    results = worker.drain(jobs=1)
    _check(
        len(results) == len(ORDERS) and all(r.state == "deferred" for r in results),
        "Initial batch did not defer in full",
    )


def _consume(root, name, now, gate):
    worker = _harness(root, now)
    samples = []
    if gate is not None:
        gate.wait()
    while True:
        started = time.perf_counter_ns()
        session = worker.claim(name)
        if gate is not None:
            # Each contender owns a distinct first lease before any can drain the queue.
            gate.wait()
            gate = None
        if session is None:
            break
        if now == DUE and session.lease.thread == INTERRUPTED:
            _check(session.step() == "checkpoint", "No durable observation before crash")
            os._exit(CRASH)
        _check(session.run().state == "done", "Worker failed to deliver")
        samples.append(time.perf_counter_ns() - started)
    (root / f"{name}.json").write_text(json.dumps(samples), encoding="utf8")


def _spawn(ctx, target, jobs, expected):
    children = []
    try:
        for args in jobs:
            process = ctx.Process(target=target, args=args)
            process.start()
            children.append(process)
        until = time.monotonic() + 60
        for process in children:
            process.join(timeout=max(0, until - time.monotonic()))
        codes = Counter(child.exitcode for child in children)
        _check(codes == Counter(expected), f"Unexpected child exit codes: {dict(codes)}")
    finally:
        for child in children:
            if child.is_alive():
                child.terminate()
                child.join()
            child.close()


def _counts(events, outbox):
    claims = [e for e in events if e["kind"] == "claim"]
    due = [e for e in claims if e["at"] == DUE]
    deliveries = [(row["thread"], row["rev"]) for row in outbox]
    return {
        "deferred": sum(e["kind"] == "deferred" for e in events),
        "cancelled": sum(e["kind"] == "cancel" for e in events),
        "claims_total": len(claims),
        "claims_at_wake": len(due),
        "workers_with_a_claim": len({e["details"]["worker"] for e in due}),
        "duplicate_claims_at_wake": len(due) - len({(e["thread"], e["rev"]) for e in due}),
        "recovered_claims": sum(e["details"]["recovered"] for e in claims),
        "checkpoints": sum(e["kind"] == "checkpoint" for e in events),
        "answers": sum(row["state"] == "done" for row in outbox),
        "duplicate_deliveries": len(deliveries) - len(set(deliveries)),
        "deliveries_after_cancel": sum(thread == CANCELLED for thread, _ in deliveries),
    }


def _verify(store):
    events, outbox = store.events(), store.outbox()
    counts = _counts(events, outbox)
    expected = {
        (order, 1, 3 if order == INTERRUPTED else 2, "done", QUOTE)
        for order in ORDERS
        if order != CANCELLED
    }
    actual = {(m["thread"], m["rev"], m["token"], m["state"], m["text"]) for m in outbox}
    _check(actual == expected and len(outbox) == len(expected), "Missing, stale or duplicate reply")
    _check(counts["deferred"] == len(ORDERS), "Missing deferral event")
    _check(counts["cancelled"] == 1, "Expected one cancellation")
    _check(counts["workers_with_a_claim"] == len(WORKERS), "A contender missed the race")
    _check(counts["checkpoints"] == len(expected), "Expected one observation per answer")
    _check(counts["claims_total"] == 2 * len(ORDERS), "Unexpected number of claims")
    _check(
        counts["claims_at_wake"] == len(expected) and not counts["duplicate_claims_at_wake"],
        "A due revision was missed or claimed twice",
    )
    _check(counts["recovered_claims"] == 1, "Recovery was not unique")
    recovery = next(e for e in events if e["kind"] == "claim" and e["details"]["recovered"])
    _check(
        (recovery["thread"], recovery["at"], recovery["token"]) == (INTERRUPTED, DUE + TTL, 3),
        "Wrong lease recovered",
    )
    return counts


def run():
    ctx = multiprocessing.get_context("spawn")
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "policy").mkdir()
        (root / "policy" / "returns.md").write_text(QUOTE, encoding="utf8")
        start = time.perf_counter_ns()
        _spawn(ctx, _load, [(root,)], [0])
        store = Store(root / "inbox.sqlite")
        _check(not store.outbox(), "Delivery during initial delay")
        store.submit("withdraw", CANCELLED, "buyer", "", kind="cancel", now=START + 1)
        _check(store.claim("early", now=DUE - 0.001, ttl=TTL) is None, "Claim before wake-up")

        gate = ctx.Barrier(len(WORKERS), timeout=30)
        jobs = [(root, name, DUE, gate) for name in WORKERS]
        _spawn(ctx, _consume, jobs, [0, 0, CRASH])
        current = store.snapshot(INTERRUPTED)
        _check(
            current["state"] == "running" and len(current["steps"]) == 1,
            "The interrupted worker did not leave its observation",
        )
        _check(
            store.claim("early", now=DUE + TTL - 0.001, ttl=TTL) is None, "Lease reclaimed early"
        )
        _spawn(ctx, _consume, [(root, "replacement", DUE + TTL, None)], [0])
        elapsed = time.perf_counter_ns() - start
        counts = _verify(store)
        samples = sorted(
            n for path in root.glob("*.json") for n in json.loads(path.read_text("utf8"))
        )
        _check(len(samples) == counts["answers"], "Incomplete timings")
        return {
            "environment": {
                "python": ".".join(map(str, sys.version_info[:3])),
                "platform": sys.platform,
                "process_start": ctx.get_start_method(),
            },
            "scenario": {
                "orders": len(ORDERS),
                "contenders": len(WORKERS),
                "virtual_delay_seconds": DUE - START,
                "virtual_lease_seconds": TTL,
                "crash_after_checkpoint_exit": CRASH,
            },
            "counts": counts,
            "wall_ms": {
                "whole_run": round(elapsed / 1e6, 3),
                "successful_claim_to_delivery": [round(n / 1e6, 3) for n in samples],
                "median": round(median(samples) / 1e6, 3),
            },
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", action="store_true", help="Replace examples/contenders.json")
    args = parser.parse_args()
    report = json.dumps(run(), indent=2)
    if args.record:
        RECORD.write_text(report + "\n", encoding="utf8")
    print(report)
