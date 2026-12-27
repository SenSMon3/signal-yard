"""Inspect the retry in both trace formats, without shipping a user's text."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from signal_yard.cli import main
from signal_yard.drill import run
from signal_yard.tracing import Trace


class DrillTraceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "drill.trace"

    def export(self, flag, *args, code=0):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            actual = main(["drill", flag, str(self.path), "--json", *args])
        self.assertEqual(actual, code, err.getvalue())
        if code:
            self.assertFalse(out.getvalue())
            return err.getvalue()
        self.assertFalse(err.getvalue())
        return json.loads(out.getvalue())

    def test_every_call_is_a_child_of_a_decision_under_one_root(self):
        result = self.export("--trace-json", "--lang", "zh")
        raw = self.path.read_bytes()
        trace = json.loads(raw)
        self.assertEqual(trace["dropped"], 0)
        by_id = {span["id"]: span for span in trace["spans"]}
        roots = [span for span in by_id.values() if span["parent"] is None]
        self.assertEqual([r["name"] for r in roots], ["harness.drill"])
        self.assertEqual(roots[0]["fields"], {"calls": 2, "answers": 2, "retry_window_s": 12})
        self.assertNotIn(result["revision"].encode(), raw)
        self.assertNotIn(b"exports.py", raw)
        self.assertNotIn(b"127.0.0.1", raw)
        self.assertNotIn(b"link-expiry", raw)
        attempts = []
        for span in by_id.values():
            if span["parent"]:
                parent = by_id[span["parent"]]
                self.assertLessEqual(parent["start_ns"], span["start_ns"])
                self.assertGreaterEqual(parent["end_ns"], span["end_ns"])
                if span["name"] == "gateway.attempt":
                    self.assertEqual(parent["name"], "agent.decide")
                    attempts.append(span["fields"])
        self.assertEqual(attempts, [{"http_status": 429, "retry_after_s": 8}, {"http_status": 200}])
        self.assertEqual(result["calls"], [r["http_status"] for r in attempts])

    def test_refusal_expiry_and_cancellation_never_make_a_hidden_second_call(self):
        for settings in ({"event": "cancel"}, {"event": "late"}, {"status": 401}, {"budget": 8}):
            with self.subTest(settings=settings):
                trace = Trace()
                outcome = run(trace=trace, **settings)
                spans = trace.snapshot()["spans"]
                self.assertEqual(spans[0]["fields"]["answers"], len(outcome["answers"]))
                calls = [s for s in spans if s["name"] == "gateway.attempt"]
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0]["fields"]["http_status"], outcome["status"])
                if settings.get("status") == 401:
                    self.assertNotIn("retry_after_s", calls[0]["fields"])

    def test_existing_destination_rejected_before_the_drill(self):
        self.path.write_bytes(b"original")
        with patch("signal_yard.drill.run") as drive:
            for flag in ("--trace-json", "--otlp"):
                self.assertIn("new trace", self.export(flag, code=2))
            drive.assert_not_called()
        self.assertEqual(self.path.read_bytes(), b"original")

    def test_missing_optional_codec_creates_no_file(self):
        with patch.object(Trace, "otlp", side_effect=ImportError):
            self.assertIn("[trace]", self.export("--otlp", code=2))
        self.assertFalse(self.path.exists())

    def test_binary_round_trip(self):
        try:
            from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
                ExportTraceServiceRequest,
            )
        except ImportError:
            self.skipTest("OTLP codec is optional")
        result = self.export("--otlp", "--event", "repeat", "--status", "503", "--budget", "20")
        request = ExportTraceServiceRequest.FromString(self.path.read_bytes())
        spans = request.resource_spans[0].scope_spans[0].spans
        self.assertEqual({s.trace_id for s in spans}, {spans[0].trace_id})
        self.assertEqual([s.name for s in spans if not s.parent_span_id], ["harness.drill"])
        codes = [
            a.value.int_value
            for span in spans
            if span.name == "gateway.attempt"
            for a in span.attributes
            if a.key == "yard.http_status"
        ]
        self.assertEqual(result["calls"], [503, 503])
        self.assertEqual(codes, result["calls"])
