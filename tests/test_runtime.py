import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from signal_yard.model import ModelError
from signal_yard.router import Router
from signal_yard.runtime import Harness
from signal_yard.store import InputRejected, Store

READ = {"tool": "read", "args": {"path": "policy.md", "start": 1, "end": 1}}
SEARCH = {"tool": "search", "args": {"query": "Retain"}}


def answer(line=1, quote="Retain files for 30 days."):
    ref = {"path": "policy.md", "line": line, "quote": quote}
    return {"tool": "answer", "args": {"text": "30 days.", "citations": [ref]}}


class Script:
    def __init__(self, *actions):
        self.actions = iter(actions)

    def decide(self, messages, steps):
        item = next(self.actions)
        if isinstance(item, Exception):
            raise item
        return item


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.db = Store(root / "inbox.sqlite")
        self.tree = root / "repo"
        self.tree.mkdir()
        self.doc = self.tree / "policy.md"
        self.doc.write_text("Retain files for 30 days.\nMaximum 100 MB.\n", encoding="utf8")
        self.router = Router(self.db)
        self.router.submit("open", "A", "What about files?", actor="sam", event_id="a1")

    def claim(self, *actions, **kwargs):
        return Harness(self.db, self.tree, policy=Script(*actions), **kwargs).claim("w")

    def test_guesses_are_not_citations_even_if_they_exist(self):
        session = self.claim(answer(), READ, answer(2, "Maximum"), answer())
        self.assertEqual(session.step(), "checkpoint")
        self.assertEqual(session.steps[0]["tool"], "feedback")
        self.assertEqual(self.db.outbox(), [])
        self.assertEqual(session.run().state, "done")
        self.assertEqual([s["tool"] for s in session.steps], ["feedback", "read", "feedback"])
        (delivered,) = self.db.outbox()
        self.assertEqual(delivered["details"]["citations"], answer()["args"]["citations"])

    def test_recheck_disk_immediately_before_delivery(self):
        session = self.claim(SEARCH, answer(), SEARCH, answer(quote="Retain"), max_steps=2)
        session.step()
        session.prepare()
        self.doc.write_text("Retain files for 3 days.", encoding="utf8")
        self.assertEqual(session.commit(), "checkpoint")
        self.assertEqual(session.steps[-1]["tool"], "feedback")
        self.assertEqual(self.db.outbox(), [])
        self.assertEqual(session.run().state, "failed")
        self.assertEqual(self.db.outbox()[0]["details"]["reason"], "step_limit")
        self.assertNotIn("30 days", self.db.outbox()[0]["text"])

    def test_deleted_source_does_not_escape_the_worker(self):
        session = self.claim(
            READ, answer(), {"tool": "ask", "args": {"question": "Where did it move?"}}
        )
        session.step()
        self.doc.unlink()
        self.assertEqual(session.run().state, "waiting")
        self.assertEqual(session.steps[-1]["tool"], "feedback")

    def test_malformed_or_unknown_action_fails_closed(self):
        session = self.claim({"tool": "delete", "args": {"path": "policy.md"}})
        self.assertEqual(session.run().state, "failed")
        self.assertTrue(self.doc.is_file())
        self.assertEqual(self.db.outbox()[0]["details"]["reason"], "model_error")

    def test_limit_applies_across_claims(self):
        t = [self.db.events()[0]["at"]]
        h = Harness(
            self.db, self.tree, policy=Script(SEARCH, READ), max_steps=2, clock=lambda: t[0], ttl=10
        )
        old = h.claim("w")
        old.step()
        t[0] += 10
        successor = h.claim("w")
        self.assertEqual(len(successor.steps), 1)
        self.assertEqual(successor.run().state, "failed")
        self.assertEqual(len(self.db.snapshot("A")["steps"]), 2)
        self.assertEqual(old.step(), "stale")

    def test_session_protocol_rejects_duplicate_publish(self):
        session = self.claim(ModelError("bad decision"))
        with self.assertRaises(RuntimeError):
            session.commit()
        session.prepare()
        with self.assertRaises(RuntimeError):
            session.prepare()
        self.assertEqual(session.commit(), "failed")
        with self.assertRaises(RuntimeError):
            session.step()
        self.assertEqual(len(self.db.outbox()), 1)

    def test_new_revision_has_dialogue_but_needs_fresh_evidence(self):
        self.claim(READ, answer()).run()
        self.router.submit("reply", "A", "Still true?", actor="sam", event_id="a2")
        session = self.claim(answer(), max_steps=1)
        self.assertEqual([m["role"] for m in session.lease.messages], ["user", "assistant", "user"])
        self.assertEqual(session.steps, [])
        self.assertEqual(session.run().state, "failed")
        self.assertEqual(session.steps[0]["tool"], "feedback")

    def test_same_database_cannot_silently_read_a_different_root(self):
        Harness(self.db, self.tree)
        with self.assertRaises(InputRejected):
            Harness(self.db, self.tree.parent)

    def test_offline_lookup_keeps_a_match_beyond_the_read_prefix(self):
        self.doc.write_text("a" * 520 + " files are archived", encoding="utf8")
        outcome = Harness(self.db, self.tree).drain(1)
        self.assertEqual(outcome[0].state, "done")
        self.assertIn("files", self.db.outbox()[0]["text"])

    def test_idle_slot_accepts_later_work_while_another_call_is_blocked(self):
        entered, release, delivered, stop = (threading.Event() for _ in range(4))
        failures = []

        class Blocking:
            def decide(self, messages, steps):
                if messages[-1]["text"] == "What about files?":
                    entered.set()
                    if not release.wait(8):
                        raise RuntimeError("second thread did not make progress")
                return {"tool": "ask", "args": {"question": "Which file?"}}

        h = Harness(self.db, self.tree, policy=Blocking())

        def report(result):
            if result.thread == "B":
                delivered.set()

        def background():
            try:
                h.watch(stop, jobs=2, poll=0.02, report=report)
            except BaseException as exc:  # noqa: BLE001 - propagate worker failures to the test thread
                failures.append(exc)

        worker = threading.Thread(target=background)
        worker.start()
        try:
            self.assertTrue(entered.wait(5))
            self.router.submit("open", "B", "Which policy?", actor="toni", event_id="b1")
            self.assertTrue(delivered.wait(5))
            self.assertEqual([m["thread"] for m in self.db.outbox()], ["B"])
        finally:
            stop.set()
            release.set()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(failures, [])
        self.assertEqual([m["thread"] for m in self.db.outbox()], ["B", "A"])
