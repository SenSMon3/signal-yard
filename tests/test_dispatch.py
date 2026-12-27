"""Test the recording without services; optionally rebuild against the sibling libraries."""

import copy
import importlib.util
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from lab.dispatch import RECORD, encode, main, read
from lab.dispatch_check import check_route, verify
from lab.dispatch_flow import run_case
from signal_yard.model import ModelError
from signal_yard.returns import CheckPolicy, ReturnCheck
from signal_yard.router import Router
from signal_yard.runner import Runner
from signal_yard.runtime import Harness
from signal_yard.store import Store
from signal_yard.tracing import Trace

LIBRARIES = all(importlib.util.find_spec(name) for name in ("source_window", "tool_receipts"))
WASM = importlib.util.find_spec("wasmtime")


def intent(age):
    return {"name": "eligibility", "age_days": age}


class RecordingTests(unittest.TestCase):
    def test_record_and_cli(self):
        report = read(RECORD)
        self.assertEqual(len(report["cases"]), 18)
        self.assertEqual(json.loads(encode(report)), report)
        with redirect_stdout(io.StringIO()) as text:
            main([])
        self.assertIn("18 cases", text.getvalue())
        self.assertEqual(sum(c["receipt"]["labels"] for c in report["cases"]), 12)

    def test_refuse_edited_receipts_decisions_and_missing_steps(self):
        report = read(RECORD)
        for mutate in (
            lambda r: r["cases"][0]["receipt"].update(labels=2),
            lambda r: r["cases"][0].update(window=30),
            lambda r: r["cases"][0].update(extra="private"),
            lambda r: r["cases"][0]["spans"][0].__setitem__(3, 0),
            lambda r: r["cases"][0]["spans"][1].__setitem__(1, 1),
            lambda r: r["cases"][0]["spans"].pop(),
            lambda r: r["cases"].pop(),
            lambda r: r.update(wasm="yes"),
            lambda r: r["route"].update(batches=[True, True]),
            lambda r: r["route"]["decisions"][0].update(name="print"),
        ):
            local = copy.deepcopy(report)
            mutate(local)
            with self.assertRaises(ValueError):
                verify(local)
        check_route({**report["route"], "batches": [1, 1]})

    def test_invalid_record_cannot_replace_output(self):
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "existing"
            f.write_bytes(b"old file")
            with (
                patch("lab.dispatch.rebuild", return_value={"broken": True}),
                self.assertRaises(SystemExit),
                patch("sys.stderr", io.StringIO()),
            ):
                main(["--rebuild", "--write", str(f)])
            self.assertEqual(f.read_bytes(), b"old file")
            f.write_bytes(b'{"route":{},"route":[]}')
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                read(f)
            f.write_bytes(b"x" * 262145)
            with self.assertRaisesRegex(ValueError, "256"):
                read(f)


class GuardTests(unittest.TestCase):
    def test_suggestions_must_match_the_order(self):
        for suggestion in (
            intent(12),
            intent(21.0),
            {"name": "print"},
            [1],
            {**intent(21), "extra": 1},
        ):
            with self.assertRaises(ModelError):
                CheckPolicy(21, suggestion).decide([], [])
        self.assertEqual(
            CheckPolicy(21, intent(21)).decide([], []), {"tool": "eligibility", "args": {}}
        )

    def _start(self, path, contents):
        directory = Path(path)
        root = directory / "src"
        root.mkdir()
        (root / "returns.md").write_text(contents, encoding="utf8")
        store = Store(directory / "orders.db")
        Router(store).submit("open", "order", "Return this?", actor="buyer", event_id="checkout")
        tool = ReturnCheck(21, Runner(allowed={"eligibility"}, timeout=4))
        session = Harness(
            store, root, policy=CheckPolicy(21, intent(21)), evidence_tools={"eligibility": tool}
        ).claim("reader")
        return root, session, store

    def test_document_changes_after_decision(self):
        with TemporaryDirectory() as tmp:
            old = "# Returns\n\nReturns accepted within 30 days of delivery."
            root, session, store = self._start(tmp, old)
            self.assertEqual(session.step(), "checkpoint")
            session.prepare()
            (root / "returns.md").write_text(old.replace("30", "14"))
            self.assertEqual(session.commit(), "checkpoint")
            self.assertEqual(store.outbox(), [])
            self.assertEqual(session.run().state, "done")
            self.assertFalse(store.outbox()[0]["details"]["eligibility"]["eligible"])

    def test_whole_document_required_including_after_visible_search_page(self):
        with TemporaryDirectory() as tmp:
            s = "# Returns\n\nReturns accepted within 30 days of delivery."
            _, session, store = self._start(
                tmp, s + "\n" * 82 + "Returns accepted within 14 days of delivery."
            )
            self.assertEqual(session.run().state, "failed")
            self.assertEqual(store.outbox()[0]["details"]["reason"], "evidence_error")


@unittest.skipUnless(LIBRARIES, "install source-window and tool-receipts for cross-project tests")
class DispatchTests(unittest.TestCase):
    def test_recovery_and_rejection(self):
        for mode, requests, labels in [
            ("clean", 1, 1),
            ("retry", 2, 1),
            ("manual", 1, 1),
            ("deny", 0, 0),
        ]:
            record = run_case(12, "before", mode, intent(12), Trace())
            self.assertEqual(record["memory"], "stale")
            self.assertEqual(record["worker_print"], "denied")
            receipt = record["receipt"]
            self.assertEqual((receipt["requests"], receipt["labels"]), (requests, labels))

    def test_age_changed_after_recall(self):
        with patch("lab.dispatch_flow.deliver") as delivery:
            record = run_case(21, "during", "outside", intent(21), Trace())
        self.assertEqual(record["steps"], ["eligibility", "feedback", "eligibility"])
        self.assertFalse(record["eligible"])
        delivery.assert_not_called()

    @unittest.skipUnless(WASM, "install .[wasm] to run a second policy")
    def test_policy_disagreement_prevents_delivery(self):
        import wasmtime

        plugin = bytes(
            wasmtime.wat2wasm(
                '(module (func (export "allow") (param i32 i32) (result i32) i32.const 0))'
            )
        )
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "src"
            root.mkdir()
            (root / "returns.md").write_text("Returns accepted within 14 days of delivery.")
            store = Store(Path(tmp) / "orders.db")
            Router(store).submit("open", "order", "Return this?", actor="buyer", event_id="request")
            tool = ReturnCheck(12, Runner(allowed={"eligibility"}, timeout=4), plugin)
            session = Harness(
                store,
                root,
                policy=CheckPolicy(12, intent(12)),
                evidence_tools={"eligibility": tool},
            ).claim("agent")
            self.assertEqual(session.run().state, "failed")
            self.assertEqual([r["state"] for r in store.outbox()], ["failed"])
            self.assertNotIn("within", store.outbox()[0]["text"])
        with (
            patch("lab.dispatch_flow.deliver") as delivery,
            self.assertRaisesRegex(RuntimeError, "Expected a single checked reply"),
        ):
            run_case(12, "never", "clean", intent(12), Trace(), plugin=plugin)
        delivery.assert_not_called()
