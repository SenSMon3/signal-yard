"""Use a second tool to test the registry without relying on the expiry fixture."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from signal_yard.runtime import Harness
from signal_yard.store import Store


class UniqueSetting:
    def inspect(self, workspace, messages):
        result = workspace.run("search", {"query": "workers="})
        if len(result["matches"]) != 1 or result["truncated"]:
            return {"ambiguous": True}
        hit = result["matches"][0]
        return {"citations": [{"path": hit["path"], "line": hit["line"], "quote": hit["text"]}]}

    def resolve(self, messages, observation):
        if not observation.get("citations"):
            return {"tool": "ask", "args": {"question": "Which config?"}}, {"matched": False}
        args = {"text": observation["citations"][0]["quote"], "citations": observation["citations"]}
        return {"tool": "answer", "args": args}, {"matched": True}


class RegistryTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.tree = base / "repo"
        self.tree.mkdir()
        (self.tree / "app.ini").write_text("workers=4\n", encoding="utf8")
        self.store = Store(base / "yard.db")
        self.store.submit("1", "t", "reader", "Workers?", kind="open", now=1)
        self.policy = Mock()
        self.policy.decide.return_value = {"tool": "workers", "args": {}}
        self.tools = {"workers": UniqueSetting()}

    def claim(self, now=1):
        return Harness(
            self.store,
            self.tree,
            policy=self.policy,
            evidence_tools=self.tools,
            clock=lambda: now,
            ttl=3,
        ).claim("worker")

    def test_resume_reuses_the_checkpoint_without_calling_the_policy_again(self):
        self.assertEqual(self.claim().step(), "checkpoint")
        self.assertEqual(self.claim(now=5).run().state, "done")
        self.policy.decide.assert_called_once()
        (message,) = self.store.outbox()
        self.assertEqual(message["text"], "workers=4")
        self.assertEqual(message["details"]["workers"], {"matched": True})

    def test_recheck_cannot_be_bypassed_by_the_next_decision(self):
        session = self.claim()
        session.step()
        session.prepare()
        (self.tree / "dev.ini").write_text("workers=8\n", encoding="utf8")
        self.assertEqual(session.commit(), "checkpoint")
        self.assertEqual(self.store.outbox(), [])
        self.assertEqual(session.run().state, "waiting")
        self.policy.decide.assert_called_once()
        self.assertEqual([s["tool"] for s in session.steps], ["workers", "feedback", "workers"])

    def test_a_worker_missing_the_tool_cannot_finish_its_checkpoint(self):
        self.claim().step()
        self.tools.clear()
        self.assertEqual(self.claim(now=5).run().state, "failed")
        self.policy.decide.assert_called_once()

    def test_oversize_observation_cannot_enter_sqlite(self):
        self.tools["workers"].inspect = lambda *_: {"huge": "x" * (128 * 1024)}
        self.assertEqual(self.claim().run().state, "failed")
        self.assertEqual(self.store.snapshot("t")["steps"], [])

    def test_nonterminal_tool_decision_is_rejected(self):
        self.tools["workers"].resolve = lambda *_: ({"tool": "list", "args": {}}, {})
        self.assertEqual(self.claim().run().state, "failed")
        self.assertEqual(len(self.store.snapshot("t")["steps"]), 1)

    def test_one_faulty_observation_does_not_take_down_the_other_worker(self):
        class Partial(UniqueSetting):
            def inspect(self, workspace, messages):
                if messages[-1]["text"] == "Workers?":
                    raise ValueError("private filename")
                return super().inspect(workspace, messages)

        self.store.submit("2", "other", "reader", "Second request", kind="open", now=1)
        harness = Harness(
            self.store, self.tree, policy=self.policy, evidence_tools={"workers": Partial()}
        )
        states = {item.thread: item.state for item in harness.drain(2)}
        self.assertEqual(states, {"t": "failed", "other": "done"})
        failure = next(row for row in self.store.outbox() if row["thread"] == "t")
        self.assertEqual(failure["details"]["reason"], "evidence_error")
        self.assertNotIn("private filename", str(failure))

    def test_bad_result_shape_cannot_kill_the_session(self):
        self.tools["workers"].resolve = Mock(return_value=None)
        self.assertEqual(self.claim().run().state, "failed")
        self.assertEqual(self.store.outbox()[0]["details"]["reason"], "evidence_error")

    def test_error_during_the_final_check_discards_the_proposal(self):
        session = self.claim()
        session.step()
        session.prepare()
        self.tools["workers"].inspect = Mock(side_effect=KeyError("sensitive value"))
        self.assertEqual(session.commit(), "failed")
        (failure,) = self.store.outbox()
        self.assertNotIn("sensitive value", str(failure))
        self.assertNotIn("workers=4", str(failure))

    def test_worker_shutdown_is_never_caught_as_a_tool_error(self):
        self.tools["workers"].inspect = Mock(side_effect=KeyboardInterrupt)
        with self.assertRaises(KeyboardInterrupt):
            self.claim().step()

    def test_tools_cannot_claim_builtins_or_protocol_fields(self):
        for name in ("", "answer", "deadline", "list", "feedback", "citations", "mode", "text"):
            self.tools = {name: UniqueSetting()}
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.claim()
