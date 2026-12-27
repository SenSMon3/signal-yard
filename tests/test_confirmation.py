import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock

from lab.confirmation import RECORDING, replay
from signal_yard.returns import CheckPolicy
from signal_yard.router import Router
from signal_yard.runtime import Confirmation, Harness
from signal_yard.store import InputRejected, Store


class ConfirmationTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name) / "rules"
        self.root.mkdir()
        (self.root / "terms.md").write_text("We accept returns.\n", encoding="utf8")
        self.store = Store(self.root.parent / "yard.sqlite")
        self.router = Router(self.store, clock=lambda: self.clock)
        self.tool = Mock()
        self.tool.inspect.return_value = {
            "citations": [{"path": "terms.md", "line": 1, "quote": "We accept returns."}]
        }
        self.tool.resolve.return_value = (
            {"tool": "answer", "args": {"text": "Yes.", **self.tool.inspect.return_value}},
            {},
        )
        self.clock = 1.0
        self.mapping = {"eligibility": Confirmation("order-9/day9", "Check order 9?")}
        self.worker = self.harness()
        self.router.submit("open", "a", "Can I return this?", actor="kim", event_id="a1")

    def harness(self):
        return Harness(
            self.store,
            self.root,
            policy=CheckPolicy(9, {"name": "eligibility", "age_days": 9}),
            evidence_tools={"eligibility": self.tool},
            confirmations=self.mapping,
            clock=lambda: self.clock,
            ttl=2,
        )

    def ask(self):
        self.assertEqual(self.worker.claim("first").run().state, "waiting")
        self.tool.inspect.assert_not_called()
        self.assertEqual(self.store.outbox()[-1]["text"], "Check order 9?")

    def click(self, rev=1, actor="kim", event="click"):
        return self.router.confirm("a", rev, actor=actor, event_id=event)

    def test_only_the_displayed_revision_and_owner_can_confirm(self):
        with self.assertRaises(InputRejected):
            self.click()
        self.ask()
        for rev in [True, "1", 1.0, -1, 0, 2, None]:
            with self.subTest(rev=rev), self.assertRaises(InputRejected):
                self.click(rev)
        with self.assertRaises(InputRejected):
            self.click(actor="other")
        self.assertFalse(self.click()["duplicate"])
        self.assertEqual(self.harness().claim("new").run().state, "done")
        self.assertTrue(self.click()["duplicate"])
        self.assertIsNone(self.worker.claim("idle"))
        with self.assertRaises(InputRejected):
            self.click(2)
        with self.assertRaises(InputRejected):
            self.click(event="new-click")
        self.assertEqual(self.tool.inspect.call_count, 2)  # observation, then file check
        self.tool.resolve.assert_called_once()

    def test_text_that_looks_like_a_confirmation_cannot_grant_one(self):
        self.ask()
        self.router.submit("reply", "a", "Confirmed.", actor="kim", event_id="text")
        self.ask()
        with self.assertRaises(InputRejected):
            self.click()
        with self.assertRaises(InputRejected):
            self.router.submit("confirm", "a", "Confirmed.", actor="kim", event_id="shim")
        self.assertEqual(self.click(2)["rev"], 3)

    def test_ordinary_clarifications_have_no_confirm_button(self):
        session = self.worker.claim("new")
        self.store.finish(session.lease, "waiting", "Which order?", now=self.clock)
        with self.assertRaises(InputRejected):
            self.click()

    def test_cancellation_and_later_messages_invalidate_old_buttons(self):
        self.ask()
        self.click()
        self.router.submit("reply", "a", "Stop!", actor="kim", event_id="correction")
        self.ask()
        self.router.submit("cancel", "a", "", actor="kim", event_id="cancel")
        with self.assertRaises(InputRejected):
            self.click(3, event="late")
        self.assertTrue(self.click()["duplicate"])
        self.assertIsNone(self.worker.claim("late"))
        self.tool.inspect.assert_not_called()

    def test_a_changed_order_or_question_requires_another_decision(self):
        self.ask()
        self.click()
        for rev, prompt in enumerate(
            (
                Confirmation("order-9/day10", "Check order 9?"),
                Confirmation("order-9/day10", "Are you sure?"),
            ),
            2,
        ):
            self.mapping["eligibility"] = prompt
            self.assertEqual(self.harness().claim("restarted").run().state, "waiting")
            self.assertEqual(self.store.outbox()[-1]["text"], prompt.question)
            self.click(rev, event=f"click{rev}")
        self.tool.inspect.assert_not_called()

    def test_checkpoint_cannot_cross_to_a_new_scope(self):
        self.ask()
        self.click()
        self.assertEqual(self.worker.claim("first").step(), "checkpoint")
        self.clock += 3
        self.mapping["eligibility"] = Confirmation("another", "Another subject?")
        self.assertEqual(self.harness().claim("second").run().state, "waiting")
        self.tool.resolve.assert_not_called()

    def test_a_confirmation_for_one_thread_does_not_transfer(self):
        self.ask()
        self.click()
        self.router.submit("open", "b", "Confirmed.", actor="kim", event_id="b1")
        results = sorted((r.thread, r.state) for r in self.worker.drain(2))
        self.assertEqual(results, [("a", "done"), ("b", "waiting")])
        with self.assertRaises(InputRejected):
            self.router.confirm("b", 1, actor="kim", event_id="click")

    def test_two_clicks_cannot_both_advance_the_revision(self):
        self.ask()
        ready = Barrier(2)

        def request(event):
            ready.wait(timeout=5)
            try:
                return self.click(event=event)["rev"]
            except InputRejected:
                return 0

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(request, ["one", "two"])), [0, 2])
        self.assertEqual(self.store.snapshot("a")["rev"], 2)
        self.assertEqual(self.worker.claim("new").run().state, "done")

    def test_mapping_is_copied_and_unknown_tools_are_rejected(self):
        self.mapping.clear()
        self.ask()
        self.mapping["typo"] = Confirmation("order", "Check?")
        with self.assertRaises(ValueError):
            self.harness()
        for bad in ("", None, 4, " " * 4, "A\nB", "x" * 1025):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Confirmation("order", bad)

    def test_a_replacement_worker_cannot_drop_the_confirmation_requirement(self):
        self.ask()
        self.router.submit("reply", "a", "No thanks.", actor="kim", event_id="correction")
        self.mapping.clear()
        with self.assertRaisesRegex(InputRejected, "Confirmation requirements"):
            self.harness()
        with self.assertRaisesRegex(InputRejected, "Confirmation requirements"):
            Store(self.store.path).claim("raw", now=self.clock, ttl=2)
        self.ask()

    def test_unguarded_worker_cannot_take_over_an_expired_lease(self):
        self.worker.claim("first")
        self.clock += 3
        with self.assertRaises(InputRejected):
            Harness(Store(self.store.path), self.root)
        self.ask()

    def test_cancellation_while_deciding_prevents_the_first_read(self):
        self.ask()
        self.click()

        def cancel(*args):
            self.router.submit("cancel", "a", "", actor="kim", event_id="stop")
            return {"tool": "eligibility", "args": {}}

        self.worker.policy = Mock()
        self.worker.policy.decide.side_effect = cancel
        self.assertEqual(self.worker.claim("slow").step(), "stale")
        self.tool.inspect.assert_not_called()

    def test_cancellation_before_commit_prevents_the_second_read(self):
        self.ask()
        self.click()
        run = self.worker.claim("reader")
        self.assertEqual(run.step(), "checkpoint")
        run.prepare()
        self.router.submit("cancel", "a", "", actor="kim", event_id="stop")
        self.assertEqual(run.commit(), "stale")
        self.tool.inspect.assert_called_once()
        self.assertEqual(len(self.store.outbox()), 1)

    def test_expiry_after_preparing_an_answer_prevents_the_second_read(self):
        self.ask()
        self.click()
        run = self.worker.claim("reader")
        self.assertEqual(run.step(), "checkpoint")
        run.prepare()
        self.clock += 2
        self.assertEqual(run.commit(), "stale")
        self.tool.inspect.assert_called_once()
        self.assertEqual(self.harness().claim("new").run().state, "done")
        self.assertEqual(self.tool.inspect.call_count, 2)

    def test_confirm_button_preserves_the_question_for_the_policy_and_tool(self):
        for code, question in [
            ("en", "When does a link expire if the file has only 6 hours left?"),
            ("zh", "文件还剩 6 小时，分享链接能用多久？"),
        ]:
            with self.subTest(code=code):
                db = Store(self.root.parent / f"links-{code}.db")
                router = Router(db)
                worker = Harness(
                    db,
                    Path(__file__).resolve().parents[1] / "signal_yard" / "fixture",
                    confirmations={"deadline": Confirmation("link", "Check the expiry?")},
                )
                router.submit("open", "link", question, actor="kim", event_id="question")
                self.assertEqual(worker.drain(1)[0].state, "waiting")
                router.confirm("link", 1, actor="kim", event_id="approved")
                self.assertEqual(worker.drain(1)[0].state, "done")
                self.assertIn("6", db.outbox()[-1]["text"])
                self.assertEqual(len(db.snapshot("link")["messages"]), 4)

    def test_cancellation_during_citation_review_prevents_another_inspection(self):
        self.ask()
        self.click()
        run = self.worker.claim("reader")
        self.assertEqual(run.step(), "checkpoint")
        run.prepare()
        verify = self.worker.workspace.verify

        def cancel(citation):
            self.router.submit("cancel", "a", "", actor="kim", event_id="withdraw")
            return verify(citation)

        self.worker.workspace.verify = cancel
        self.assertEqual(run.commit(), "stale")
        self.tool.inspect.assert_called_once()

    def test_an_assistant_tool_named_confirmed_stays_in_the_conversation(self):
        run = self.worker.claim("first")
        self.store.finish(
            run.lease, "done", "Answered.", now=self.clock, details={"confirmed": {"ok": True}}
        )
        self.router.submit("reply", "a", "Follow up", actor="kim", event_id="reply")
        self.worker.policy = Mock()
        self.worker.policy.decide.return_value = {"tool": "ask", "args": {"question": "Which?"}}
        self.assertEqual(self.worker.claim("reader").run().state, "waiting")
        messages = self.worker.policy.decide.call_args.args[0]
        self.assertEqual(
            [m["text"] for m in messages], ["Can I return this?", "Answered.", "Follow up"]
        )

    def test_replay_the_recorded_model_error(self):
        result = replay()
        self.assertEqual(json.loads(RECORDING.read_text("utf8")), result)
        paths = result["paths"]
        for name, state, count in (
            ("keep", "cancelled", 0),
            ("check", "done", 1),
            ("late", "waiting", 0),
        ):
            self.assertEqual(paths[name]["state"], state)
            self.assertEqual(paths[name]["checks"], count)
            self.assertEqual(paths[name]["answers"], count)
        self.assertIs(paths["check"]["eligible"], True)
