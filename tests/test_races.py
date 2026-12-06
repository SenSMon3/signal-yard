"""Run real worker threads, stopping at known points instead of racing a sleep."""

import tempfile
import unittest
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from unittest.mock import patch

from signal_yard.model import ModelError
from signal_yard.router import Router
from signal_yard.runtime import Harness, Session
from signal_yard.store import InputRejected, Store


def read(path: str = "guide.md") -> dict:
    return {"tool": "read", "args": {"path": path, "start": 1, "end": 1}}


def answer(text: str) -> dict:
    citation = {"path": "guide.md", "line": 1, "quote": "Platform four"}
    return {"tool": "answer", "args": {"text": text, "citations": [citation]}}


class Script:
    def __init__(self, *actions: dict | Callable[[], dict]) -> None:
        self.actions = iter(actions)

    def decide(self, messages: list[dict], steps: list[dict]) -> dict:
        action = next(self.actions)
        return action() if callable(action) else action


class RaceTests(unittest.TestCase):
    def setUp(self) -> None:
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = base / "repo"
        self.root.mkdir()
        (self.root / "guide.md").write_text("Platform four\n", encoding="utf-8")
        self.store = Store(base / "yard.db")
        self.now = 0
        self.router = Router(self.store, clock=lambda: self.now)
        self.router.submit("open", "A", "Location?", actor="alice", event_id="start")
        self.arrived, self.release = Event(), Event()

    def claim(self, *actions: dict | Callable[[], dict]) -> Session:
        # Reuse the worker name across independent clients. Only the token and
        # revision can distinguish them when one of them takes over.
        harness = Harness(
            Store(self.store.path),
            self.root,
            policy=Script(*actions),
            clock=lambda: self.now,
            ttl=5,
        )
        session = harness.claim("runner")
        self.assertIsNotNone(session)
        return session

    def pause(self) -> None:
        self.arrived.set()
        if not self.release.wait(timeout=15):
            raise TimeoutError("Worker was never released")

    @contextmanager
    def background(self, run: Callable[[], object]) -> Iterator[Future]:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(run)
            future.add_done_callback(lambda _: self.arrived.set())
            try:
                self.assertTrue(self.arrived.wait(timeout=15), "Worker missed its pause point")
                if future.done():
                    self.fail(f"Worker exited before its pause point: {future.result()!r}")
                yield future
            finally:
                self.release.set()

    def pending(self, session: Session) -> str:
        session.prepare()
        self.pause()
        return session.commit()

    def wait_for_writer(self, store: Store, run: Callable[[], object]):
        """Hold a second SQLite writer until the worker tries BEGIN IMMEDIATE."""
        started = Event()
        connect = store._connect

        def trace(sql):
            if sql == "BEGIN IMMEDIATE":
                started.set()

        def traced_connect():
            db = connect()
            db.set_trace_callback(trace)
            return db

        with ThreadPoolExecutor(max_workers=1) as pool:
            with (
                self.store._transaction(write=True),
                patch.object(store, "_connect", traced_connect),
            ):
                pending = pool.submit(run)
                self.assertTrue(started.wait(5), "Worker never tried to acquire the lock")
                self.now += 5
            return pending.result(timeout=5)

    def test_claim_gets_a_full_lease_after_waiting_for_the_writer(self) -> None:
        harness = Harness(self.store, self.root, clock=lambda: self.now, ttl=5)
        session = self.wait_for_writer(self.store, lambda: harness.claim("runner"))
        self.assertEqual(session.lease.until, 10)
        self.assertIsNone(harness.claim("other"))

    def test_renewal_cannot_revive_a_lease_that_expired_during_lock_wait(self) -> None:
        old = self.claim(read())
        self.wait_for_writer(old.harness.store, old.prepare)
        self.assertEqual(old.commit(), "stale")
        self.assertEqual(self.store.events()[-1]["details"]["operation"], "renew")

    def test_checkpoint_expiring_during_lock_wait_is_not_replayed(self) -> None:
        old = self.claim(read())
        old.prepare()
        self.assertEqual(self.wait_for_writer(old.harness.store, old.commit), "stale")
        self.assertEqual(self.claim(read()).steps, [])

    def test_answer_expiring_during_lock_wait_never_reaches_the_outbox(self) -> None:
        old = self.claim(read(), answer("Late answer"))
        self.assertEqual(old.step(), "checkpoint")
        old.prepare()
        self.assertEqual(self.wait_for_writer(old.harness.store, old.commit), "stale")
        self.assertEqual(self.store.events()[-1]["at"], 5)
        self.assertEqual(self.store.outbox(), [])
        recovered = self.claim(answer("Recovered"))
        self.assertGreater(recovered.lease.token, old.lease.token)
        self.assertEqual(recovered.run().state, "done")
        self.assertEqual([m["text"] for m in self.store.outbox()], ["Recovered"])

    def test_revised_answer_commits_while_previous_answer_is_pending(self) -> None:
        old = self.claim(read(), answer("Superseded answer"))
        self.assertEqual(old.step(), "checkpoint")
        with self.background(lambda: self.pending(old)) as late:
            self.router.submit("reply", "A", "Be specific", actor="alice", event_id="revise")
            current = self.claim(read(), answer("Platform four."))
            self.assertEqual(current.steps, [])
            self.assertEqual(current.run().state, "done")
        self.assertEqual(late.result(), "stale")
        (delivered,) = self.store.outbox()
        self.assertEqual((delivered["rev"], delivered["text"]), (2, "Platform four."))
        self.assertNotIn(
            "Superseded answer", str(self.store.snapshot("A")) + str(self.store.events())
        )

    def test_clarification_resumes_only_its_owner_while_another_model_is_busy(self) -> None:
        def busy() -> dict:
            self.pause()
            return answer("Bob's answer")

        self.router.submit("open", "B", "Another train?", actor="bob", event_id="other")
        a = self.claim({"tool": "ask", "args": {"question": "Which train?"}})
        b = self.claim(read(), busy)
        with self.background(b.run) as other:
            self.assertEqual(a.run().state, "waiting")
            self.assertIsNone(a.harness.claim("idle"))
            with self.assertRaises(InputRejected):
                self.router.submit("reply", "A", "Wrong train", actor="bob", event_id="wrong")
            self.router.submit("reply", "A", "Express", actor="alice", event_id="clarify")
            resumed = self.claim(read(), answer("Alice's answer"))
            self.assertEqual(
                [m["text"] for m in resumed.lease.messages],
                ["Location?", "Which train?", "Express"],
            )
            self.assertEqual(resumed.run().state, "done")
        self.assertEqual(other.result().state, "done")
        self.assertEqual(
            [(m["thread"], m["rev"], m["text"]) for m in self.store.outbox()],
            [("A", 1, "Which train?"), ("A", 2, "Alice's answer"), ("B", 1, "Bob's answer")],
        )

    def test_expired_tool_error_cannot_pollute_the_recovery_checkpoint(self) -> None:
        old = self.claim({"tool": "list", "args": {}}, read("missing.md"))
        self.assertEqual(old.step(), "checkpoint")
        with self.background(lambda: self.pending(old)) as late:
            self.now = 5
            recovered = self.claim(read(), answer("Recovered"))
            self.assertEqual(recovered.lease.rev, old.lease.rev)
            self.assertGreater(recovered.lease.token, old.lease.token)
            self.assertEqual([step["tool"] for step in recovered.steps], ["list"])
        self.assertEqual(late.result(), "stale")
        (rejected,) = [e for e in self.store.events() if e["kind"] == "stale"]
        self.assertEqual(rejected["details"]["operation"], "checkpoint")
        self.assertEqual(recovered.run().state, "done")
        steps = self.store.snapshot("A")["steps"]
        self.assertEqual([step["tool"] for step in steps], ["list", "read"])
        self.assertNotIn("error", steps[-1]["observation"])

    def test_cancel_while_model_is_busy_suppresses_its_late_failure(self) -> None:
        def fail() -> dict:
            self.pause()
            raise ModelError("Late model failure")

        with self.background(self.claim(fail).run) as late:
            self.router.submit("cancel", "A", "", actor="alice", event_id="stop")
        self.assertEqual(late.result().state, "stale")
        self.assertEqual(self.store.snapshot("A")["state"], "cancelled")
        self.assertEqual(self.store.outbox(), [])
        self.assertNotIn("Late model failure", str(self.store.events()))
