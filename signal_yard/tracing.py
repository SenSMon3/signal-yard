"""Opt-in, bounded spans. No prompts, file contents, exception text or network exporter."""

import time
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from secrets import token_hex
from threading import Lock

# This closed vocabulary is deliberate. Never use model input as a span name.
_NAMES = frozenset(
    {
        "harness.drill",
        "gateway.attempt",
        "dispatch.experiment",
        "dispatch.run",
        "agent.claim",
        "agent.step",
        "agent.decide",
        "agent.commit",
        "memory.recall",
        "memory.save",
        "source.check",
        "worker.denied",
        "review.decide",
        "receipt.send",
        "receipt.recover",
        "inference.route",
        "policy.wasm",
    }
)
_FIELDS = frozenset(
    {
        "http_status",
        "retry_after_s",
        "retry_window_s",
        "answers",
        "age_days",
        "window_days",
        "eligible",
        "accepted",
        "stale",
        "hits",
        "jobs",
        "requests",
        "labels",
        "calls",
        "retry",
        "denied",
        "attempt",
        "steps",
        "reused",
        "rev",
        "approved",
        "checkpoint",
        "done",
        "batch_size",
        "deferred",
        "expired",
        "changed",
        "manual",
        "failed",
        "waiting",
    }
)


class Trace:
    """Use one instance per run. A context-local stack keeps concurrent spans separate."""

    def __init__(self, *, capacity: int = 512):
        if type(capacity) is not int or not 1 <= capacity <= 8192:
            raise ValueError("capacity must be between 1 and 8192")
        self._capacity = capacity
        self._rows = []
        self._dropped = 0
        self._lock = Lock()
        self._current = ContextVar("yard_span", default=None)
        self._id = token_hex(16)
        self._epoch = time.time_ns()
        self._start = time.perf_counter_ns()

    @contextmanager
    def span(self, name: str, **numbers):
        """Fields may be updated in the with-block. Only bounded counters and flags survive."""
        if type(name) is not str or name not in _NAMES:
            raise ValueError("Unknown span name")
        with self._lock:
            if len(self._rows) >= self._capacity:
                self._dropped += 1
                row = None
            else:
                row = {
                    "name": name,
                    "id": token_hex(8),
                    "parent": self._current.get(),
                    "start_ns": time.perf_counter_ns() - self._start,
                }
                self._rows.append(row)
        if row is None:
            yield numbers
            return
        reset = self._current.set(row["id"])
        ok = False
        try:
            yield numbers
            ok = True
        finally:
            end = time.perf_counter_ns() - self._start
            self._current.reset(reset)
            fields = {
                k: v
                for k, v in numbers.items()
                if type(k) is str and k in _FIELDS and type(v) in (bool, int) and 0 <= v < 2**63
            }
            with self._lock:
                row.update(end_ns=end, fields=fields, ok=ok)

    def checkpoint(self) -> int:
        """Mark the next span for a sequential trace slice."""
        with self._lock:
            return len(self._rows)

    def snapshot(self, *, since: int = 0) -> dict:
        with self._lock:
            if type(since) is not int or not 0 <= since <= len(self._rows):
                raise ValueError("Invalid trace offset")
            rows = self._rows[since:]
            if any("end_ns" not in r for r in rows):
                raise RuntimeError("Wait for open spans to finish")
            return {
                "id": self._id,
                "epoch_ns": self._epoch,
                "spans": deepcopy(rows),
                "dropped": self._dropped,
            }

    def otlp(self) -> bytes:
        """Serialize a binary OTLP ExportTraceServiceRequest without contacting a collector."""
        from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
            ExportTraceServiceRequest,
        )
        from opentelemetry.proto.trace.v1.trace_pb2 import Span, Status

        trace = self.snapshot()
        request = ExportTraceServiceRequest()
        resource = request.resource_spans.add()
        resource.resource.attributes.add(key="service.name").value.string_value = "signal-yard"
        resource.resource.attributes.add(key="yard.dropped").value.int_value = trace["dropped"]
        group = resource.scope_spans.add()
        group.scope.name = "signal_yard"
        for row in trace["spans"]:
            event = group.spans.add(
                trace_id=bytes.fromhex(trace["id"]),
                span_id=bytes.fromhex(row["id"]),
                parent_span_id=bytes.fromhex(row["parent"] or ""),
                name=row["name"],
                kind=Span.SPAN_KIND_INTERNAL,
                start_time_unix_nano=trace["epoch_ns"] + row["start_ns"],
                end_time_unix_nano=trace["epoch_ns"] + row["end_ns"],
            )
            event.status.code = Status.STATUS_CODE_OK if row["ok"] else Status.STATUS_CODE_ERROR
            for key, value in row["fields"].items():
                field = event.attributes.add(key="yard." + key).value
                if type(value) is bool:
                    field.bool_value = value
                else:
                    field.int_value = value
        return request.SerializeToString()
