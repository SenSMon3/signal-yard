"""The quote can be real and the answer wrong. Keep that counterexample executable."""

import tempfile
import time
import unittest
from pathlib import Path

from signal_yard.cli import parser
from signal_yard.runtime import Harness
from signal_yard.store import Store

LINE = "Share links expire after 24 hours."
WRONG = "Share links expire after 999 hours."


class Contradiction:
    def __init__(self, quote):
        self.quote = quote

    def decide(self, messages, steps):
        if not steps:
            return {"tool": "read", "args": {"path": "policy.md", "start": 1, "end": 1}}
        citation = {"path": "policy.md", "line": 1, "quote": self.quote}
        return {"tool": "answer", "args": {"text": WRONG, "citations": [citation]}}


class EvidenceTests(unittest.TestCase):
    def run_once(self, quote, *, quotes_only=False, line=LINE):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = base / "repo"
        repo.mkdir()
        (repo / "policy.md").write_text(line + "\n", encoding="utf8")
        store = Store(base / "yard.db")
        store.submit("m", "t", "reader", "Expiry?", kind="open", now=time.time())
        session = Harness(store, repo, policy=Contradiction(quote), quotes_only=quotes_only).claim(
            "one"
        )
        self.assertEqual(session.step(), "checkpoint")
        return session.step(), session.steps[-1]["tool"], store.outbox()

    def test_no_delivery_on_punctuation_or_one_visible_letter(self):
        for token in (".", "a", "a.", "     . ", "a–", "。", "a" + "\u0300"):
            with self.subTest(token=token):
                self.assertEqual(
                    self.run_once(token, line=LINE + token), ("checkpoint", "feedback", [])
                )

    def test_noise_filter_does_not_prove_entailment(self):
        state, _, rows = self.run_once(LINE)
        self.assertEqual(state, "done")
        self.assertEqual(rows[0]["text"], WRONG)
        self.assertEqual(rows[0]["details"]["citations"][0]["quote"], LINE)

    def test_quotes_only_drops_generated_prose(self):
        state, _, rows = self.run_once(LINE, quotes_only=True)
        self.assertEqual(state, "done")
        self.assertEqual(rows[0]["text"], LINE)
        self.assertEqual(rows[0]["details"]["mode"], "quotes_only")
        self.assertNotIn("999", str(rows))

    def test_quotes_only_still_needs_real_evidence(self):
        self.assertEqual(self.run_once(WRONG, quotes_only=True), ("checkpoint", "feedback", []))

    def test_short_technical_and_non_latin_quotes_work(self):
        for text in ("24", "C11", "链接", "あい"):
            with self.subTest(quote=text):
                state, _, rows = self.run_once(text, quotes_only=True, line=text)
                self.assertEqual(state, "done")
                self.assertEqual(rows[0]["text"], text)

    def test_both_worker_commands_accept_the_option(self):
        for args in (["work"], ["ask", "expiry?"]):
            self.assertTrue(
                parser().parse_args([*args, "--root", ".", "--quotes-only"]).quotes_only
            )
            self.assertFalse(parser().parse_args([*args, "--root", "."]).quotes_only)
