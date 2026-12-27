import importlib.util
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from signal_yard.router import Router
from signal_yard.runtime import Harness
from signal_yard.store import Store
from signal_yard.tracing import Trace


def has_proto():
    try:
        return importlib.util.find_spec("opentelemetry.proto") is not None
    except (ImportError, ModuleNotFoundError):
        return False


class TracingTests(unittest.TestCase):
    def test_private_text_and_failures(self):
        trace = Trace()
        with (
            self.assertRaisesRegex(RuntimeError, "PRIVATE"),
            trace.span("agent.step", rev=9, text="PRIVATE") as info,
        ):
            info.update(calls=2, jobs=-1, ok=77, requests=2**63, steps="PRIVATE")
            raise RuntimeError("PRIVATE")
        data = trace.snapshot()
        self.assertNotIn("PRIVATE", json.dumps(data))
        self.assertEqual(data["spans"][0]["fields"], {"rev": 9, "calls": 2})
        self.assertFalse(data["spans"][0]["ok"])
        data["spans"][0]["fields"]["calls"] = 999
        self.assertEqual(trace.snapshot()["spans"][0]["fields"]["calls"], 2)
        with self.assertRaises(ValueError), trace.span("PRIVATE"):
            self.fail()

    def test_overflow_never_interrupts_work_or_hides_exceptions(self):
        trace = Trace(capacity=1)
        with trace.span("dispatch.run"):
            with self.assertRaises(RuntimeError):
                trace.snapshot()
            with self.assertRaisesRegex(ValueError, "rejected"), trace.span("agent.step"):
                raise ValueError("rejected")
        self.assertEqual(trace.snapshot()["dropped"], 1)
        with self.assertRaises(ValueError):
            trace.snapshot(since=-1)
        with self.assertRaises(ValueError):
            Trace(capacity=True)

    def test_two_lanes_keep_their_own_parents(self):
        trace = Trace()
        sync = Barrier(2, timeout=5)

        def work(i):
            with trace.span("agent.step", rev=i):
                sync.wait()
                with trace.span("agent.commit", rev=i):
                    sync.wait()

        with ThreadPoolExecutor(2) as pool:
            list(pool.map(work, [1, 2]))
        rows = trace.snapshot()["spans"]
        self.assertEqual(len(rows), 4)
        for row in rows[2:]:
            parent = next(r for r in rows if r["id"] == row["parent"])
            self.assertEqual(row["fields"], parent["fields"])
            self.assertLessEqual(parent["start_ns"], row["start_ns"])
            self.assertLessEqual(row["end_ns"], parent["end_ns"])

    def test_trace_is_optional_even_with_concurrent_workers(self):
        with TemporaryDirectory() as work:
            d = Path(work)
            root = d / "src"
            root.mkdir()
            (root / "config.py").write_text("ATTEMPTS = 3  # Webhooks get three attempts.")
            store = Store(d / "state.sqlite")
            trace = Trace()
            for i in range(4):
                Router(store).submit(
                    "open",
                    f"private-{i}",
                    "How many attempts do webhooks get?",
                    actor="user",
                    event_id=str(i),
                )
            results = Harness(store, root, trace=trace).drain(jobs=2)
            self.assertEqual(len(results), 4)
            spans = trace.snapshot()["spans"]
            self.assertGreaterEqual(len(spans), 12)
            self.assertNotIn("private-", json.dumps(spans))
            self.assertNotIn("Webhooks", json.dumps(spans))

    @unittest.skipUnless(has_proto(), "install .[trace] for the binary round trip")
    def test_binary_round_trip(self):
        from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
            ExportTraceServiceRequest,
        )

        trace = Trace()
        with (
            trace.span("dispatch.run", calls=2),
            self.assertRaises(ValueError),
            trace.span("agent.step", stale=True),
        ):
            raise ValueError("PRIVATE")
        payload = trace.otlp()
        self.assertNotIn(b"PRIVATE", payload)
        record = ExportTraceServiceRequest.FromString(payload)
        parent, child = record.resource_spans[0].scope_spans[0].spans
        self.assertEqual((len(parent.trace_id), len(parent.span_id)), (16, 8))
        self.assertEqual(parent.trace_id, child.trace_id)
        self.assertEqual(parent.span_id, child.parent_span_id)
        self.assertEqual(child.attributes[0].value.bool_value, True)
        self.assertEqual((parent.status.code, child.status.code), (1, 2))
        self.assertLessEqual(child.end_time_unix_nano, parent.end_time_unix_nano)
