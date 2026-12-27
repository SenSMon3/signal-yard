"""Acceptance tests for the public, fixture-only return-label trace."""

import json

AGES = (12, 21)
CHANGES = ("before", "during", "never")
MODES = ("retry", "manual", "clean", "deny")
OLD = "fe0199c27a0c9b462194"
NEW = "02536cedbac733aa9b30"

# A separate oracle for the receiver, independent of the host that calls it.
_HISTORY = {
    "retry": ("done", 2, 1, "proposed approved claimed reclaimed completed"),
    "manual": ("done", 1, 1, "proposed approved claimed lease_lost reconciled"),
    "clean": ("done", 1, 1, "proposed approved claimed completed"),
    "deny": ("rejected", 0, 0, "proposed rejected"),
    "outside": ("outside", 0, 0, ""),
}


def matrix():
    for days in AGES:
        for change in CHANGES:
            allowed = days == 12 or change == "never"
            for mode in MODES if allowed else ("outside",):
                yield days, change, mode


def _same(value, expected) -> bool:
    # Python's normal object comparison treats True and 1 as equal.
    return json.dumps(value, sort_keys=True, allow_nan=False) == json.dumps(
        expected, sort_keys=True, allow_nan=False
    )


def check_route(route: dict) -> None:
    if not any(
        _same(
            route,
            {
                "submissions": 4,
                "jobs": 2,
                "provider_calls": 2,
                "batches": sizes,
                "decisions": [{"name": "eligibility", "age_days": n} for n in AGES],
            },
        )
        for sizes in ([2], [1, 1])
    ):
        raise ValueError("Unexpected decisions or queue counts")


def expected(days: int, change: str, mode: str) -> dict:
    status, requests, labels, events = _HISTORY[mode]
    window = 30 if change == "never" else 14
    return {
        "order": {12: "R-184", 21: "R-205"}[days],
        "days": days,
        "change": change,
        "mode": mode,
        "memory": "stale" if change == "before" else "current",
        "hits": int(change != "before"),
        "source": "unchanged" if change == "never" else "changed",
        "revision": OLD if window == 30 else NEW,
        "quote": f"Returns accepted within {window} days of delivery.",
        "window": window,
        "eligible": days <= window,
        "worker_print": "denied",
        "steps": ["eligibility"] + (["feedback", "eligibility"] if change == "during" else []),
        "receipt": {
            "status": status,
            "requests": requests,
            "labels": labels,
            "events": events.split(),
        },
    }


def span_layout(case: dict, wasm: bool):
    # Each pair is (span name, index of parent), in start order.
    calls = [("dispatch.run", -1), ("memory.recall", 0), ("worker.denied", 0), ("agent.claim", 0)]
    for step in range(1 + len(case["steps"])):
        i = len(calls)
        calls.extend([("agent.step", 0), ("agent.decide", i)])
        if wasm and step % 2 == 1:
            calls.append(("policy.wasm", i + 1))
        calls.append(("agent.commit", i))
    calls.append(("source.check", 0))
    calls.append(("memory.save", 0))
    if case["eligible"]:
        calls.append(("review.decide", 0))
        if case["mode"] != "deny":
            calls.extend([("receipt.send", 0), ("receipt.recover", 0)])
    return calls


def verify(report: dict) -> None:
    if (
        not isinstance(report, dict)
        or report.keys() != {"format", "model", "route", "cases", "wasm"}
        or report["format"] != "yard.dispatch/1"
        or report["model"] != "scripted"
        or type(report["cases"]) is not list
        or type(report["wasm"]) is not bool
    ):
        raise ValueError("Unknown dispatch recording")
    check_route(report["route"])
    for record, args in zip(report["cases"], matrix(), strict=True):
        if type(record) is not dict or type(record.get("spans")) is not list:
            raise ValueError("Missing trace")
        case = expected(*args)
        if not _same({k: v for k, v in record.items() if k != "spans"}, case):
            raise ValueError(f"Failed acceptance check for {args}")
        rows = record["spans"]
        previous = 0
        for row, shape in zip(rows, span_layout(case, report["wasm"]), strict=True):
            if type(row) is not list or len(row) != 4 or not _same(row[:2], list(shape)):
                raise ValueError("Unexpected span")
            _, parent, start, end = row
            if (
                type(start) is not int
                or type(end) is not int
                or not previous <= start <= end <= 2**53 - 1
            ):
                raise ValueError("Invalid timeline")
            if (parent == -1 and start != 0) or (parent >= 0 and end > rows[parent][3]):
                raise ValueError("Span outside its parent")
            previous = start
