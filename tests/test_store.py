"""Exercise the store with real SQLite files and an explicit clock."""

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from signal_yard.store import InputRejected, Store

STEP = {"tool": "list", "args": {}, "observation": {"files": ["a.py"]}}


class StoreTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "yard.db"
        self.store = Store(self.path)

    def open_thread(self, thread="A", now=0):
        return self.store.submit(f"open-{thread}", thread, "alice", "First", kind="open", now=now)

    def test_receipts_replay_original_revision_and_enforce_ownership(self):
        self.assertIsNone(self.store.snapshot("A"))
        with self.assertRaises(InputRejected):
            self.store.submit("r", "A", "alice", "Second", kind="reply", now=0)
        first = self.open_thread()
        self.assertEqual(first, {"thread": "A", "state": "queued", "rev": 1, "duplicate": False})
        self.assertEqual(self.store.snapshot("A")["token"], 0)
        self.store.submit("r", "A", "alice", "Second", kind="reply", now=1)
        self.assertEqual(self.open_thread(now=2), dict(first, duplicate=True))
        for event, thread, actor, kind in [
            ("open-A", "A", "alice", "open"),  # changed text
            ("r", "B", "alice", "open"),  # id belongs to another thread
            ("new", "A", "alice", "open"),
            ("new", "A", "bob", "reply"),
            ("new", "A", "bob", "cancel"),
            ("", "A", "alice", "reply"),
        ]:
            with (
                self.subTest(event=event, actor=actor, kind=kind),
                self.assertRaises(InputRejected),
            ):
                self.store.submit(event, thread, actor, "Different", kind=kind, now=3)
        state = Store(self.path).snapshot("A")
        self.assertEqual(state["rev"], 2)
        self.assertEqual([m["text"] for m in state["messages"]], ["First", "Second"])
        self.assertEqual([e["kind"] for e in self.store.events()], ["open", "reply"])

    def test_renewal_then_expiry_fences_all_writes_before_and_after_takeover(self):
        self.open_thread()
        old = self.store.claim("w", now=0, ttl=2)
        self.assertFalse(self.store.renew(replace(old, worker="other"), now=1, ttl=50))
        self.assertTrue(self.store.renew(old, now=1, ttl=4))
        self.assertIsNone(self.store.claim("w", now=2, ttl=2))
        self.assertTrue(self.store.checkpoint(old, STEP, now=3))
        self.assertFalse(self.store.renew(old, now=5, ttl=10))
        self.assertFalse(self.store.checkpoint(old, STEP, now=5))
        self.assertFalse(self.store.finish(old, "done", "late-before-claim", now=5))
        reopened = Store(self.path)
        recovered = reopened.claim("w", now=5, ttl=2)
        self.assertEqual((recovered.token, recovered.attempt, recovered.steps), (2, 2, [STEP]))
        self.assertFalse(self.store.finish(old, "done", "late-after-claim", now=6))
        self.assertTrue(reopened.finish(recovered, "done", "Recovered", now=6))
        self.assertEqual([item["text"] for item in reopened.outbox()], ["Recovered"])
        events = reopened.events()
        self.assertTrue([e for e in events if e["kind"] == "claim"][-1]["details"]["recovered"])
        self.assertEqual([e["seq"] for e in events], list(range(1, len(events) + 1)))
        self.assertNotIn("late-", str(events) + str(reopened.snapshot("A")))
        self.assertNotIn(b"late-", self.path.read_bytes())

    def test_reply_resets_progress_and_cancellation_revokes_work(self):
        self.open_thread()
        first = self.store.claim("w", now=0, ttl=10)
        self.store.checkpoint(first, STEP, now=1)
        self.store.submit("r", "A", "alice", "Revised", kind="reply", now=2)
        self.assertFalse(self.store.finish(first, "done", "obsolete", now=2))
        revised = self.store.claim("w", now=2, ttl=10)
        self.assertEqual(
            (revised.rev, revised.token, revised.attempt, revised.steps), (2, 2, 1, [])
        )
        self.assertFalse(self.store.checkpoint(first, STEP, now=3))
        self.store.submit("c", "A", "alice", "", kind="cancel", now=4)
        self.assertFalse(self.store.finish(revised, "done", "obsolete", now=5))
        with self.assertRaises(InputRejected):
            self.store.submit("r2", "A", "alice", "Again", kind="reply", now=6)
        self.assertIsNone(self.store.claim("w", now=99, ttl=10))
        self.assertEqual(self.store.snapshot("A")["state"], "cancelled")
        self.assertEqual(self.store.outbox(), [])

    def test_history_is_thread_local_and_steps_are_revision_local(self):
        self.open_thread()
        self.open_thread("B", now=1)
        a = self.store.claim("x", now=1, ttl=10)
        b = self.store.claim("y", now=1, ttl=10)
        self.store.checkpoint(a, STEP, now=2)
        self.store.finish(b, "done", "Answer B", now=2)
        self.store.finish(a, "waiting", "Which file?", now=3, details={"key": "file"})
        self.store.submit("reply", "A", "alice", "a.py", kind="reply", now=4)
        resumed = Store(self.path).claim("z", now=4, ttl=10)
        self.assertEqual([m["text"] for m in resumed.messages], ["First", "Which file?", "a.py"])
        self.assertEqual(resumed.messages[1]["details"], {"key": "file"})
        self.assertEqual(resumed.steps, [])
        self.assertEqual([item["thread"] for item in self.store.outbox()], ["B", "A"])
        self.assertEqual([row["state"] for row in self.store.threads()], ["running", "done"])

    def test_queue_orders_by_readiness_and_skips_exhausted_work(self):
        self.open_thread()
        self.store.claim("crashed", now=0, ttl=2)
        self.open_thread("B", now=1)
        self.open_thread("C", now=3)
        first = self.store.claim("x", now=4, ttl=2, max_attempts=1)
        self.assertEqual(first.thread, "B")
        self.assertEqual(self.store.outbox(), [])
        second = self.store.claim("y", now=4, ttl=2, max_attempts=1)
        self.assertEqual(second.thread, "C")
        (failure,) = self.store.outbox()
        self.assertEqual((failure["thread"], failure["state"]), ("A", "failed"))
        self.assertEqual(failure["details"]["reason"], "attempts_exhausted")
        self.store.submit("retry", "A", "alice", "Again", kind="reply", now=5)
        self.assertEqual(self.store.claim("z", now=5, ttl=2, max_attempts=1).attempt, 1)

    def test_batch_reports_current_revision_failures_in_outbox_order(self):
        self.open_thread()
        previous = self.store.claim("w", now=0, ttl=1)
        self.store.checkpoint(previous, STEP, now=0)
        self.store.finish(previous, "failed", "Earlier failure", now=0)
        self.store.submit("retry", "A", "alice", "Again", kind="reply", now=1)
        a = self.store.claim("w", now=1, ttl=3)
        self.store.checkpoint(a, STEP, now=1)
        self.store.checkpoint(a, STEP, now=1)
        self.open_thread("B", now=1)
        self.store.claim("x", now=1, ttl=2)
        self.open_thread("C", now=5)

        lease, failures = self.store.claim_batch("y", now=5, ttl=2, max_attempts=1)
        self.assertEqual(lease.thread, "C")
        self.assertEqual(
            failures,
            [
                {"thread": "B", "rev": 1, "token": 1, "state": "failed", "steps": 0},
                {"thread": "A", "rev": 2, "token": 2, "state": "failed", "steps": 2},
            ],
        )
        self.assertEqual([m["thread"] for m in self.store.outbox()], ["A", "B", "A"])
        self.assertEqual(self.store.claim_batch("z", now=5, ttl=2), (None, []))

    def test_competing_batches_report_failure_once_even_without_a_new_lease(self):
        self.open_thread()
        self.store.claim("lost", now=0, ttl=1)
        gate = Barrier(4, timeout=20)

        def compete(index):
            gate.wait()
            return self.store.claim_batch(f"w{index}", now=1, ttl=1, max_attempts=1)

        with ThreadPoolExecutor(max_workers=4) as pool:
            batches = list(pool.map(compete, range(4)))
        failure = {"thread": "A", "rev": 1, "token": 1, "state": "failed", "steps": 0}
        self.assertCountEqual(batches, [(None, [failure])] + [(None, [])] * 3)
        self.assertEqual(len(self.store.outbox()), 1)

    def test_batch_rolls_back_exhaustion_if_loading_the_next_lease_fails(self):
        self.open_thread()
        self.store.claim("lost", now=0, ttl=1)
        self.open_thread("B", now=2)
        with (
            patch("signal_yard.store._history", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            self.store.claim_batch("w", now=2, ttl=5, max_attempts=1)
        self.assertEqual(self.store.outbox(), [])
        self.assertEqual([t["state"] for t in self.store.threads()], ["running", "queued"])
        lease, failures = self.store.claim_batch("w", now=2, ttl=5, max_attempts=1)
        self.assertEqual((lease.thread, lease.token, failures[0]["thread"]), ("B", 1, "A"))

    def test_equal_timestamps_use_revision_arrival_order(self):
        self.open_thread()
        lease = self.store.claim("runner", now=0, ttl=5)
        self.store.finish(lease, "done", "First answer", now=1)
        self.open_thread("B", now=1)
        self.store.submit("again", "A", "alice", "Follow-up", kind="reply", now=1)
        self.assertEqual(self.store.claim("x", now=1, ttl=2).thread, "B")
        self.assertEqual(self.store.claim("y", now=1, ttl=2).rev, 2)

    def test_bad_checkpoint_does_not_poison_recovery(self):
        self.open_thread()
        lease = self.store.claim("runner", now=0, ttl=5)
        with self.assertRaises(ValueError):
            self.store.checkpoint(lease, {"tool": "list"}, now=1)
        self.assertEqual(self.store.claim("replacement", now=5, ttl=5).steps, [])

    def test_failed_delivery_rolls_back_and_can_be_retried(self):
        self.open_thread()
        lease = self.store.claim("w", now=0, ttl=10)
        with self.assertRaises(ValueError):
            self.store.finish(lease, "done", "Bad", now=1, details={"value": float("nan")})
        self.assertEqual(self.store.snapshot("A")["state"], "running")
        self.assertEqual(self.store.outbox(), [])
        self.assertEqual([e["kind"] for e in self.store.events()], ["open", "claim"])
        self.assertTrue(self.store.finish(lease, "done", "Good", now=1))

    def test_workspace_binding_is_exact_persistent_and_private(self):
        self.store.bind_workspace("/private/Repo")
        other = Store(self.path)
        other.bind_workspace("/private/Repo")
        with self.assertRaises(InputRejected) as error:
            other.bind_workspace("/private/repo")
        self.assertNotIn("private", str(error.exception))
        self.assertEqual(self.store.events(), [])
        self.store.bind_workspace("/private/Repo")

    def test_concurrent_duplicate_submissions_claims_and_completions(self):
        workers = 8
        gate = Barrier(workers, timeout=20)

        def compete(i):
            gate.wait()
            duplicate = self.open_thread()["duplicate"]
            gate.wait()
            return duplicate, self.store.claim(f"w{i}", now=0, ttl=5)

        def finish(i):
            gate.wait()
            return self.store.finish(winner, "done", f"Answer {i}", now=1)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(compete, range(workers)))
            self.assertEqual(sum(not duplicate for duplicate, _ in results), 1)
            (winner,) = [lease for _, lease in results if lease is not None]
            deliveries = list(pool.map(finish, range(workers)))
        self.assertEqual(sum(deliveries), 1)
        (item,) = self.store.outbox()
        self.assertEqual(item["text"], f"Answer {deliveries.index(True)}")
        self.assertEqual(len(self.store.snapshot("A")["messages"]), 2)
