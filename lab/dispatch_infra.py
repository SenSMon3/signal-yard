"""Trace two return checks through Redis Streams, Model Ferry and Batch Lane."""

import argparse
import asyncio
import json
import re
from contextlib import AsyncExitStack
from pathlib import Path

from .dispatch_local_infra import checkout, job_api, serve

_AGES = (12, 21)
_PROMPTS = {age: f"Can I get a return label? My parcel arrived {age} days ago." for age in _AGES}
_TAG = "dispatch-fixture"


def _decision(days):
    return {"name": "eligibility", "age_days": days}


def _provider(batcher):
    from fastapi import FastAPI, HTTPException

    app = FastAPI()
    app.state.calls = 0

    @app.post("/v1/chat/completions")
    async def complete(body: dict):
        app.state.calls += 1
        if body.get("model") == _TAG and body.get("stream") is False:
            for age, text in _PROMPTS.items():
                if body.get("messages") == [{"role": "user", "content": text}]:
                    content = await batcher.submit(age, shape=_TAG, tokens=len(text.split()))
                    message = {"role": "assistant", "content": content}
                    return {
                        "id": f"chatcmpl-dispatch-{age}",
                        "object": "chat.completion",
                        "model": _TAG,
                        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                    }
        raise HTTPException(422, "Unexpected dispatch request")

    return app


def _receipts(orders):
    ids = {}
    for age, responses in orders.items():
        for duplicate, response in zip((False, True), responses, strict=True):
            item = response.raise_for_status().json()
            job = item["id"]
            if (
                response.status_code != (200 if duplicate else 202)
                or item["deduplicated"] is not duplicate
                or not re.fullmatch(r"[a-f0-9-]{36}", job)
                or response.headers["location"] != "/jobs/" + job
                or ids.setdefault(age, job) != job
            ):
                raise RuntimeError("Queue did not reuse the first job ID")
    if tuple(ids) != _AGES or len(set(ids.values())) != len(ids):
        raise RuntimeError("Separate orders shared a job ID")
    return ids


async def _enqueue(client):
    orders = {}
    for age, text in _PROMPTS.items():
        orders[age] = [
            await client.post(
                "/jobs",
                headers={"Idempotency-Key": f"return-{age}"},
                json={"prompt": text},
            )
            for _ in range(2)
        ]
    return _receipts(orders)


def _result(age, job, history, record):
    # Accept only the exact tool request produced by the script, including the age
    # of this order. Do not pass through provider-supplied keys or additional text.
    if (
        [e["type"] for e in history] != ["submitted", "started", "succeeded"]
        or record["id"] != job
        or record["status"] != "succeeded"
        or record["attempts"] != 1
        or record["output"] != json.dumps(_decision(age))
    ):
        raise RuntimeError("Unexpected job history or provider output")
    return json.loads(record["output"])


async def _results(client, worker, ids):
    async with asyncio.timeout(20):
        while True:
            if worker.poll() is not None:
                raise RuntimeError("Queue worker exited before completing both orders")
            health = (await client.get("/health")).raise_for_status().json()
            if health["totals"]["dead"]:
                raise RuntimeError("A dispatch job failed")
            if health["totals"]["succeeded"] >= len(ids):
                break
            await asyncio.sleep(0.05)
    decisions = []
    for age, job in ids.items():
        path = "/jobs/" + job
        history = (await client.get(path + "/events")).raise_for_status().json()["events"]
        record = (await client.get(path)).raise_for_status().json()
        decisions.append(_result(age, job, history, record))
    return health, decisions


def _report(health, decisions, admitted, calls, batches, stats):
    totals = health["totals"]
    if (
        not (totals["duplicates"] == totals["submitted"] == totals["succeeded"] == 2)
        or any(health["queue"][k] for k in ("pending", "ready", "dead", "delayed"))
        or admitted != 2
        or not (calls == stats.accepted == stats.succeeded == sum(batches) == 2)
        or stats.batches != len(batches)
    ):
        raise RuntimeError("Queue, gateway and batch counts disagree")
    return {
        "submissions": totals["submitted"] + totals["duplicates"],
        "jobs": totals["submitted"],
        "provider_calls": calls,
        "batches": batches,
        "decisions": decisions,
    }


async def _run(queue):
    from batch_lane import Batcher, Limits
    from model_ferry.app import create_app
    from model_ferry.config import Route, Settings

    batches = []

    async def classify(batch):
        batches.append(len(batch.rows))
        return [json.dumps(_decision(age)) for age in batch.values]

    async with AsyncExitStack() as stack:
        enter = stack.enter_async_context
        limits = Limits(max_batch_size=2, max_wait_s=1.0, max_pending=2)
        batcher = await enter(Batcher(classify, limits))
        provider = _provider(batcher)
        backend = await enter(serve(provider))
        route = Route(name="local", alias="return-agent", model=_TAG, base_url=backend + "/v1")
        ferry = await enter(serve(create_app(Settings(routes=(route,)))))
        client, start_worker = await enter(job_api(queue, ferry))
        # Queue both orders before the worker claims up to two jobs in one read.
        ids = await _enqueue(client)
        health, decisions = await _results(client, start_worker(), ids)
        status = (await client.get(ferry + "/status")).raise_for_status().json()["routes"][0]
        if status["failures"]:
            raise RuntimeError("Gateway reported a failed request")
        return _report(
            health, decisions, status["admitted"], provider.state.calls, batches, batcher.snapshot()
        )


def run_infra(root: Path) -> dict:
    """Run only against a trusted checkout prepared as described in docs/dispatch-infra.md."""
    queue = checkout(root)
    import httpx

    try:
        return asyncio.run(_run(queue))
    except httpx.HTTPError:
        raise RuntimeError("A local dispatch service failed its HTTP request") from None
    except TimeoutError:
        raise RuntimeError("A local dispatch service timed out") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Trusted parent of redis-inference-queue")
    args = parser.parse_args()
    try:
        report = run_infra(args.root)
    except (OSError, ImportError, RuntimeError, ValueError) as exc:
        parser.error(str(exc) or "Dispatch timed out")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
