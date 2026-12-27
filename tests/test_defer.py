"""Exercise durable read throttling with explicit timestamps, including a fresh process."""

import multiprocessing
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, patch

from signal_yard.runtime import Confirmation, Harness, RetryLater
from signal_yard.store import InputRejected, Store
from signal_yard.tracing import Trace

ACTION = {"tool": "returns", "args": {}}
QUOTE = "Returns accepted within 14 days of delivery."
FACTS = {"citations": [{"path": "terms.md", "line": 1, "quote": QUOTE}]}


class Rules:
    def inspect(self, workspace, messages):
        return FACTS

    def resolve(self, messages, observation):
        args = {"text": "Yes.", "citations": observation["citations"]}
        return {"tool": "answer", "args": args}, {}


def resume_inspection(path):
    policy = Mock()
    policy.decide.side_effect = AssertionError("A pending read must not re-run the model")
    worker = Harness(
        Store(path),
        path.parent / "rules",
        policy=policy,
        evidence_tools={"returns": Rules()},
        clock=lambda: 108,
        max_attempts=1,
    )
    result = worker.claim("new").run()
    if result.state != "done" or result.token != 2:
        raise AssertionError(result)


class DeferTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = base / "rules"
        self.root.mkdir()
        (self.root / "terms.md").write_text(QUOTE, encoding="utf8")
        self.store = Store(base / "yard.sqlite")
        self.now = 100
        self.submit("open", "a")
        self.policy = Mock()
        self.policy.decide.return_value = ACTION
        self.tool = Mock(wraps=Rules())

    def submit(self, kind, event, thread="t"):
        return self.store.submit(event, thread, "owner", "能退吗？", kind=kind, now=self.now)

    def harness(self, **kwargs):
        settings = {
            "policy": self.policy,
            "retry_window": 30,
            "max_retries": 2,
            "max_attempts": 1,
            "evidence_tools": {"returns": self.tool},
        }
        return Harness(
            Store(self.store.path),
            self.root,
            clock=lambda: self.now,
            **(settings | kwargs),
        )

    def expect_failure(self, reason):
        (message,) = self.store.outbox()
        self.assertEqual((message["state"], message["details"]["reason"]), ("failed", reason))
        self.assertEqual(self.store.retry_status("t")["reason"], reason)
        (failure,) = [entry for entry in self.store.events() if entry["kind"] == "failed"]
        self.assertEqual(failure["details"]["reason"], reason)

    def test_trace_keeps_deferred_and_expired_transitions_without_contents(self):
        trace = Trace()
        self.policy.decide.side_effect = [RetryLater(8), ACTION]
        worker = self.harness(trace=trace)
        self.assertEqual(worker.claim("one").step(), "deferred")
        self.now = 108
        session = worker.claim("two")
        self.assertEqual(session.step(), "checkpoint")
        self.now = 130
        self.assertEqual(session.step(), "failed")
        spans = trace.snapshot()["spans"]
        outcomes = [s["fields"] for s in spans if s["name"] == "agent.commit"]
        self.assertEqual(outcomes, [{"deferred": True}, {"checkpoint": True}, {"failed": True}])
        self.assertNotIn(QUOTE, str(spans))
        self.assertNotIn("能退吗", str(spans))

    def test_model_throttle_releases_slot_and_pins_deadline_from_first_claim(self):
        self.policy.decide.side_effect = [RetryLater(delay=8), ACTION]
        self.assertIsNone(self.store.retry_status("t"))
        worker = self.harness()
        original = worker.claim("w")
        self.assertEqual(self.store.retry_status("t")["deadline"], 130)
        result = original.run()
        self.assertEqual((result.state, result.steps, result.token), ("deferred", 0, 1))
        self.assertTrue(self.submit("open", "a")["duplicate"])
        self.assertEqual(self.store.outbox(), [])
        self.assertEqual(self.store.snapshot("t")["state"], "queued")
        status = self.store.retry_status("t")
        self.assertEqual((status["deadline"], status["retry_at"], status["retries"]), (130, 108, 1))
        self.assertEqual((status["phase"], status["tool"]), ("decide", "model"))
        audit = self.store.events()[-1]
        self.assertEqual(audit["kind"], "deferred")
        for key in ("deadline", "retry_at", "retries", "max_retries", "phase", "tool"):
            self.assertEqual(audit["details"][key], status[key])
        self.now = 107.999
        self.assertEqual(worker.drain(), [])
        self.now = 108
        fresh = self.harness(retry_window=900, max_retries=99).claim("w")
        self.assertEqual((fresh.lease.rev, fresh.lease.token, fresh.lease.attempt), (1, 2, 1))
        self.assertEqual((fresh.lease.deadline, fresh.lease.until), (130, 130))
        self.assertFalse(self.store.finish(original.lease, "done", "old", now=self.now))
        self.assertEqual(fresh.run().state, "done")
        self.assertEqual(self.policy.decide.call_count, 2)
        self.assertEqual(self.tool.inspect.call_count, 2)  # observation and provenance recheck
        self.assertIsNone(self.store.retry_status("t")["retry_at"])
        self.assertEqual([m["token"] for m in self.store.outbox()], [2])

    def test_a_second_process_resumes_the_requested_read_without_the_model(self):
        self.tool.inspect.side_effect = RetryLater(8)
        result = self.harness().claim("first").run()
        self.assertEqual(result.state, "deferred")
        self.assertEqual(self.store.retry_status("t")["phase"], "inspect")
        child = multiprocessing.get_context("spawn").Process(
            target=resume_inspection, args=(self.store.path,)
        )
        child.start()
        try:
            child.join(timeout=30)
            self.assertEqual(child.exitcode, 0)
        finally:
            if child.is_alive():
                child.terminate()
                child.join()
            child.close()
        (answer,) = self.store.outbox()
        self.assertEqual((answer["token"], answer["at"], answer["text"]), (2, 108, "Yes."))

    def test_throttled_recheck_preserves_checkpoint_and_cannot_skip_changed_evidence(self):
        changed = {**FACTS, "version": 2}
        self.tool.inspect.side_effect = [FACTS, RetryLater(8), changed, changed, changed]
        result = self.harness().claim("one").run()
        self.assertEqual((result.state, result.steps), ("deferred", 1))
        self.assertEqual(self.store.retry_status("t")["phase"], "verify")
        self.assertEqual(self.store.outbox(), [])
        self.now = 108
        resumed = self.harness().claim("two")
        self.assertEqual(resumed.steps[0]["observation"], FACTS)
        self.assertEqual(resumed.step(), "checkpoint")
        self.assertEqual(resumed.steps[-1]["retry"], "returns")
        self.assertEqual(self.store.outbox(), [])
        self.assertEqual(resumed.run().state, "done")
        self.assertEqual(resumed.steps[-1]["observation"], changed)
        self.policy.decide.assert_called_once()

    def test_wait_must_fit_strictly_before_deadline(self):
        self.policy.decide.side_effect = RetryLater(8)
        self.assertEqual(self.harness(retry_window=5).claim("w").run().state, "failed")
        self.expect_failure("deadline")
        self.assertEqual(self.store.retry_status("t")["retries"], 0)
        self.assertFalse(any(e["kind"] == "deferred" for e in self.store.events()))
        self.submit("reply", "second")
        self.assertEqual(self.harness(retry_window=8).claim("w").run().state, "failed")
        self.assertEqual(self.store.retry_status("t", 2)["reason"], "deadline")

    def test_expired_queue_generates_one_failure_and_makes_progress_on_other_work(self):
        self.policy.decide.side_effect = [RetryLater(8), ACTION]
        worker = self.harness()
        self.assertEqual(worker.claim("w").run().state, "deferred")
        self.now = 130
        self.submit("open", "b", "other")
        results = worker.drain(jobs=4)
        self.assertCountEqual(
            [(r.thread, r.state) for r in results], [("t", "failed"), ("other", "done")]
        )
        self.assertEqual(self.policy.decide.call_count, 2)
        self.assertEqual(self.store.retry_status("t")["reason"], "deadline")
        self.assertEqual(len(self.store.outbox()), 2)
        self.assertEqual(worker.drain(), [])

    def test_no_sleeping_or_head_of_line_blocking(self):
        self.submit("open", "b", "other")
        self.policy.decide.side_effect = [RetryLater(8), ACTION]
        with patch("time.sleep", side_effect=AssertionError("Worker slept")):
            results = self.harness().drain(jobs=1)
        self.assertEqual([r.state for r in results], ["deferred", "done"])
        self.assertEqual([m["thread"] for m in self.store.outbox()], ["other"])

    def test_renewal_cannot_extend_deadline_and_a_late_answer_is_discarded(self):
        session = self.harness(retry_window=5, ttl=2).claim("w")
        self.assertEqual(session.step(), "checkpoint")
        self.now = 101
        self.assertTrue(self.store.renew(session.lease, now=self.now, ttl=90))
        self.assertEqual(self.store.snapshot("t")["until"], 105)
        session.prepare()
        self.now = 105
        self.assertEqual(session.commit(), "failed")
        self.expect_failure("deadline")
        self.tool.inspect.assert_called_once()

    def test_read_returning_after_deadline_cannot_publish_even_if_it_passes_recheck(self):
        def read(*args):
            if self.tool.inspect.call_count == 2:
                self.now = 131
            return FACTS

        self.tool.inspect.side_effect = read
        self.assertEqual(self.harness().claim("w").run().state, "failed")
        self.expect_failure("deadline")

    def test_config_changes_cannot_add_retries_or_leak_counters_to_a_new_revision(self):
        self.policy.decide.side_effect = RetryLater(8)
        self.assertEqual(self.harness(max_retries=1).claim("w").run().state, "deferred")
        self.now = 108
        self.assertEqual(self.harness(max_retries=10).claim("w").run().state, "failed")
        self.expect_failure("retry_limit")
        self.submit("reply", "b")
        self.assertIsNone(self.store.retry_status("t"))
        self.assertEqual(self.harness().claim("w").run().state, "deferred")
        self.assertEqual(self.store.retry_status("t", 1)["max_retries"], 1)
        self.assertEqual(self.store.retry_status("t", 2)["max_retries"], 2)
        self.assertEqual(self.store.retry_status("t")["deadline"], 138)

    def test_cancel_and_supersession_retire_the_scheduled_wakeup(self):
        self.policy.decide.side_effect = RetryLater(8)
        worker = self.harness()
        worker.claim("w").run()
        self.submit("reply", "b")
        self.assertEqual(self.store.retry_status("t", 1)["reason"], "superseded")
        current = worker.claim("two")
        self.assertEqual(current.lease.rev, 2)
        current.run()
        self.submit("cancel", "c")
        self.now = 200
        self.assertEqual(worker.drain(), [])
        self.assertEqual(self.store.outbox(), [])
        self.assertEqual(self.store.retry_status("t")["reason"], "cancelled")
        for rev in (1, 2):
            self.assertIsNone(self.store.retry_status("t", rev)["retry_at"])

    def test_prepared_delay_cannot_undo_a_reply_or_cancellation(self):
        self.policy.decide.side_effect = RetryLater(8)
        for event, kind in (("b", "reply"), ("c", "cancel")):
            session = self.harness().claim("w")
            session.prepare()
            self.submit(kind, event)
            self.assertEqual(session.commit(), "stale")
        self.assertEqual(self.store.outbox(), [])
        self.assertFalse(any(e["kind"] == "deferred" for e in self.store.events()))

    def test_cancel_during_recheck_fences_the_returned_facts(self):
        def read(*args):
            if self.tool.inspect.call_count == 2:
                self.submit("cancel", "cancel")
            return FACTS

        self.tool.inspect.side_effect = read
        self.assertEqual(self.harness().claim("w").run().state, "stale")
        self.assertEqual(self.store.outbox(), [])

    def test_retry_never_reuses_consent_for_another_subject(self):
        scope = {"returns": Confirmation("order A", "Check order A?")}
        worker = self.harness(confirmations=scope)
        self.assertEqual(worker.claim("one").run().state, "waiting")
        self.store.submit("yes", "t", "owner", "", kind="confirm", expected_rev=1, now=self.now)
        self.tool.inspect.side_effect = RetryLater(8)
        self.assertEqual(worker.claim("two").run().state, "deferred")
        self.now = 108
        changed = self.harness(confirmations={"returns": Confirmation("order B", "Check B?")})
        self.assertEqual(changed.claim("three").run().state, "waiting")
        self.tool.inspect.assert_called_once()
        self.assertEqual(self.store.outbox()[-1]["text"], "Check B?")

    def test_one_fence_wins_when_workers_wake_together(self):
        self.policy.decide.side_effect = [RetryLater(8), ACTION]
        worker = self.harness()
        original = worker.claim("same-name")
        original.run()
        self.now = 108
        gate = Barrier(6, timeout=20)

        def compete(_):
            gate.wait()
            return worker.claim("same-name")

        with ThreadPoolExecutor(6) as pool:
            sessions = list(pool.map(compete, range(6)))
        (winner,) = [s for s in sessions if s]
        self.assertEqual(
            self.store.defer(original.lease, now=108, delay=5, phase="decide", tool="model"),
            "stale",
        )
        self.assertEqual(winner.run().state, "done")
        self.assertEqual(len(self.store.outbox()), 1)

    def test_deferral_refunds_only_the_current_attempt_not_prior_crashes(self):
        worker = self.harness(ttl=1, max_attempts=2)
        worker.claim("crash")
        self.now = 101
        self.policy.decide.side_effect = RetryLater(8)
        self.assertEqual(worker.claim("w").run().state, "deferred")
        self.now = 109
        self.assertEqual(worker.claim("crash").lease.attempt, 2)
        self.now = 110
        (result,) = worker.drain()
        self.assertEqual(result.state, "failed")
        self.expect_failure("attempts_exhausted")

    def test_deferral_and_audit_commit_or_roll_back_together(self):
        lease = self.harness().claim("worker").lease
        with (
            patch("signal_yard.store._event", side_effect=sqlite3.OperationalError),
            self.assertRaises(sqlite3.OperationalError),
        ):
            self.store.defer(lease, now=100, delay=8, phase="inspect", tool="returns")
        self.assertEqual(self.store.snapshot("t")["state"], "running")
        self.assertEqual(self.store.retry_status("t")["retries"], 0)
        self.assertEqual(
            self.store.defer(lease, now=100, delay=8, phase="inspect", tool="returns"), "deferred"
        )

    def test_upgrade_from_a_database_without_retry_state_preserves_receipts_and_steps(self):
        worker = self.harness(ttl=1, max_attempts=2)
        self.assertEqual(worker.claim("old").step(), "checkpoint")
        with closing(sqlite3.connect(self.store.path)) as db:
            db.execute("DROP TABLE retry_state")  # emulate pre-upgrade schema on this temp DB
        self.now = 101
        self.assertEqual(self.harness(max_attempts=2).claim("new").run().state, "done")
        self.assertTrue(self.submit("open", "a")["duplicate"])
        self.policy.decide.assert_called_once()

    def test_ordinary_failures_stay_private_and_do_not_schedule_retries(self):
        self.tool.inspect.side_effect = ValueError("内部明文：订单号 1981")
        self.assertEqual(self.harness().claim("w").run().state, "failed")
        self.expect_failure("evidence_error")
        for data in (self.store.retry_status("t"), self.store.events(), self.store.outbox()):
            self.assertNotIn("内部明文", str(data))
            self.assertNotIn("1981", str(data))

    def test_no_retry_without_explicit_window(self):
        self.policy.decide.side_effect = RetryLater(8)
        self.assertEqual(self.harness(retry_window=None).claim("w").run().state, "failed")
        self.expect_failure("retry_disabled")

    def test_invalid_budgets_and_delays(self):
        for value in [False, True, 0, -1, float("nan"), float("inf"), 10**1000, "8"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                RetryLater(value)
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.harness(retry_window=value)
        for value in [True, -1, 0.1, 2**63]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.harness(max_retries=value)

    def test_wrong_policy_cannot_load_history_touch_budget_or_reap_an_expired_turn(self):
        self.policy.binding_id = "a" * 64
        self.policy.decide.side_effect = RetryLater(8)
        worker = self.harness()
        self.assertEqual(worker.claim("first").run().state, "deferred")
        wrong = Mock(binding_id="b" * 64)
        other = self.harness(policy=wrong)
        local = self.harness(policy=None)

        def state():
            return self.store.snapshot("t"), self.store.retry_status("t"), self.store.events()

        saved = state()
        self.assertNotIn(self.policy.binding_id, str(saved))
        with patch("signal_yard.store._history", side_effect=AssertionError("Loaded private data")):
            for self.now in (108, 130):
                for target in (other, local):
                    with self.assertRaisesRegex(InputRejected, "Worker policy"):
                        target.claim("replacement")
                with self.assertRaises(InputRejected):
                    self.store.claim("raw", now=self.now, ttl=1)
        wrong.decide.assert_not_called()
        self.assertEqual(state(), saved)
        self.assertEqual(self.store.outbox(), [])
        self.assertEqual(worker.drain()[0].state, "failed")
        self.expect_failure("deadline")

    def test_expiry_commits_before_the_next_policys_ready_job(self):
        self.policy.binding_id = "a" * 64
        self.policy.decide.side_effect = RetryLater(8)
        a = self.harness(retry_window=9)
        self.assertEqual(a.claim("first").run().state, "deferred")
        self.submit("open", "second", "other")
        other = Mock(binding_id="b" * 64)
        other.decide.side_effect = [RetryLater(9), ACTION]
        b = self.harness(policy=other)
        self.assertEqual(b.claim("second").run().state, "deferred")

        self.now = 110
        before = self.store.snapshot("other"), self.store.retry_status("other")
        with self.assertRaises(InputRejected):
            b.claim("wrong-for-first")
        (expired,) = a.drain(jobs=1)
        self.assertEqual((expired.thread, expired.state), ("t", "failed"))
        self.expect_failure("deadline")
        self.assertEqual(before, (self.store.snapshot("other"), self.store.retry_status("other")))
        with self.assertRaises(InputRejected):
            a.claim("wrong-for-second")
        self.assertEqual(b.claim("next").run().state, "done")
        self.assertEqual([m["state"] for m in self.store.outbox()], ["failed", "done"])

    def test_exhausted_lease_cannot_stall_another_policy(self):
        self.policy.binding_id = "a" * 64
        a = self.harness(ttl=1, max_attempts=1)
        a.claim("crashed")
        self.submit("open", "second", "other")
        other = Mock(binding_id="b" * 64)
        other.decide.side_effect = [RetryLater(2), ACTION]
        b = self.harness(policy=other)
        self.assertEqual(b.claim("second").run().state, "deferred")
        self.now = 102
        self.assertIsNone(a.claim("cleanup"))
        self.expect_failure("attempts_exhausted")
        self.assertEqual(b.claim("next").run().state, "done")

    def test_each_revision_can_bind_independently_and_a_sleeping_job_does_not_block(self):
        self.policy.binding_id = "a" * 64
        self.policy.decide.side_effect = RetryLater(8)
        worker = self.harness()
        worker.claim("one").run()
        other = Mock(binding_id="b" * 64)
        other.decide.return_value = ACTION
        self.now = 101
        self.submit("open", "second", "sibling")
        sibling = self.harness(policy=other)
        self.assertEqual(sibling.claim("two").run().thread, "sibling")
        self.assertIsNone(sibling.claim("two"))
        self.submit("reply", "followup")
        current = sibling.claim("two")
        self.assertEqual((current.lease.thread, current.lease.rev), ("t", 2))
        self.assertEqual(current.run().state, "done")
        self.now = 108
        self.assertIsNone(worker.claim("one"))
        self.assertEqual(self.store.retry_status("t", 1)["reason"], "superseded")

    def test_competing_bindings_cannot_take_over_or_retarget_the_winning_session(self):
        self.policy.binding_id = "a" * 64
        self.policy.decide.side_effect = RetryLater(8)
        self.harness().claim("seed").run()
        self.now = 108
        correct = Mock(binding_id="a" * 64)
        correct.decide.return_value = ACTION
        wrong = Mock(binding_id="b" * 64)
        good = self.harness(policy=correct, retry_window=90, max_retries=99)
        bad = self.harness(policy=wrong, retry_window=None)
        gate = Barrier(6, timeout=20)

        def claim(i):
            gate.wait()
            try:
                return (good if i % 2 else bad).claim(str(i))
            except InputRejected:
                if i % 2:
                    raise
                return None

        with ThreadPoolExecutor(6) as pool:
            leases = list(pool.map(claim, range(6)))
        (winner,) = [s for s in leases if s is not None]
        self.assertIn(winner.lease.worker, ("1", "3", "5"))
        self.assertEqual((winner.lease.deadline, winner.lease.token), (130, 2))
        self.assertEqual(self.store.retry_status("t")["max_retries"], 2)
        good.policy = wrong
        self.assertEqual(winner.run().state, "done")
        wrong.decide.assert_not_called()
        correct.decide.assert_called_once()

    def test_binding_applies_to_crash_recovery_without_retries(self):
        self.policy.binding_id = "a" * 64
        first = self.harness(ttl=1, retry_window=None, max_attempts=2)
        self.assertEqual(first.claim("original").step(), "checkpoint")
        self.now = 101
        with self.assertRaises(InputRejected):
            self.harness(policy=None, max_attempts=1).claim("wrong")
        self.assertEqual(self.store.outbox(), [])
        self.assertEqual(first.claim("original").run().state, "done")
        self.policy.decide.assert_called_once()

    def test_registry_upgrade_adopts_an_unbound_revision_without_resetting_its_budget(self):
        self.policy.decide.side_effect = RetryLater(8)
        self.harness(max_retries=1).claim("legacy").run()
        with closing(sqlite3.connect(self.store.path)) as db:
            db.execute("DROP TABLE worker_bindings")
        self.now = 108
        adopted = Mock(binding_id="a" * 64)
        adopted.decide.return_value = ACTION
        new = self.harness(policy=adopted, ttl=1, max_attempts=2, retry_window=99)
        recovered = new.claim("first")
        self.assertEqual(recovered.lease.deadline, 130)
        self.assertEqual(self.store.retry_status("t")["max_retries"], 1)
        self.now = 109
        with self.assertRaises(InputRejected):
            self.store.claim("raw", now=109, ttl=2)
        self.assertEqual(new.claim("second").run().state, "done")

    def test_first_binding_is_atomic_with_the_claim(self):
        self.policy.binding_id = "a" * 64
        worker = self.harness()
        with (
            patch("signal_yard.store._history", side_effect=sqlite3.OperationalError),
            self.assertRaises(sqlite3.OperationalError),
        ):
            worker.claim("first")
        self.assertIsNone(self.store.retry_status("t"))
        alternative = Mock(binding_id="b" * 64)
        self.assertEqual(self.harness(policy=alternative).claim("second").lease.token, 1)

    def test_malformed_binding_never_becomes_an_unbound_claim(self):
        for value in (True, 0, "abc", "G" * 64, "a" * 64 + "\n"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.harness(policy=Mock(binding_id=value)).claim("broken")
        self.assertEqual(self.store.snapshot("t")["token"], 0)
