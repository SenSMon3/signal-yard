"""Ground the minimum of two deadlines in code, including across worker restarts."""

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from signal_yard.fixture.exports import FILE_TTL, share_until
from signal_yard.model import ModelError, validate_action
from signal_yard.replay import FIXTURE
from signal_yard.router import Router
from signal_yard.runtime import Harness
from signal_yard.store import Store
from signal_yard.workspace import ToolError

QUESTION = "When does a link expire if the file has only 6 hours left?"
ALTERNATE = """from datetime import timedelta
RETENTION = timedelta(days=2)
PUBLIC = timedelta(hours=3, minutes=30)

def access_until(issued_at, uploaded):
    return min(issued_at + PUBLIC, uploaded + RETENTION)
"""


class DeadlineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / "checkout"
        self.root.mkdir()
        self.rule = self.root / "exports.py"
        self.rule.write_bytes((FIXTURE / self.rule.name).read_bytes())
        self.store = Store(self.tmp / "threads.sqlite")
        self.time = 100
        self.router = Router(self.store, clock=lambda: self.time)
        self.h = Harness(self.store, self.root, clock=lambda: self.time, ttl=5)

    def submit(self, text=QUESTION):
        events = self.store.events()
        self.router.submit(
            "reply" if events else "open", "q", text, actor="reader", event_id=str(len(events))
        )

    def ask(self, text=QUESTION):
        self.submit(text)
        self.h.drain(1)
        return self.store.outbox()[-1]

    def test_conditional_answer_cites_both_limits_and_the_operation(self):
        row = self.ask()
        self.assertEqual(row["state"], "done")
        self.assertIn("6 hours", row["text"])
        self.assertEqual([c["line"] for c in row["details"]["citations"]], [5, 6, 10])
        self.assertEqual(row["details"]["deadline"]["limit"], "file")
        next_row = self.ask("那文件还剩 36 小时呢？")
        self.assertEqual(next_row["details"]["deadline"]["remaining_seconds"], 36 * 3600)
        self.assertIn("24 小时", next_row["text"])
        self.assertEqual(next_row["details"]["deadline"]["limit"], "link")
        self.assertEqual(self.ask("Look up `LINK_TTL`.")["details"].keys(), {"citations"})

    def test_ground_truth_from_bundled_rule_across_boundaries(self):
        shared = datetime(2026, 1, 1)
        for hours in (0, 1, 6, 23, 24, 25, 719, 720):
            with self.subTest(hours=hours):
                question = f"文件还剩 {hours} 小时，链接能用多久？"
                proof = self.ask(question)["details"]["deadline"]
                created = shared - FILE_TTL + timedelta(hours=hours)
                self.assertEqual(
                    proof["valid_seconds"], (share_until(created, shared) - shared).total_seconds()
                )
                if hours == 24:
                    self.assertEqual(proof["limit"], "both")

    def test_age_is_subtracted_from_the_parent_expiry(self):
        self.assertIn(
            "6 hours", self.ask("What if the file is 714 hours old when I send the link?")["text"]
        )
        row = self.ask("文件已创建 31 天，链接还有效吗？")
        self.assertIn("过期", row["text"])
        self.assertEqual(row["details"]["deadline"]["valid_seconds"], 0)

    def test_dynamic_names_and_values_and_reversed_operands(self):
        self.rule.write_text(ALTERNATE, encoding="utf8")
        result = self.ask()
        self.assertEqual(result["details"]["deadline"]["valid_seconds"], 12600)
        self.assertIn("210 minutes", result["text"])
        self.assertEqual(
            self.ask("文件已创建 47 小时，链接能用多久？")["details"]["deadline"]["valid_seconds"],
            3600,
        )

    def test_unclear_or_impossible_input_needs_clarification(self):
        for question in (
            "What if the file expires before the link?",
            "What if the file only has 6 or 8 hours left on the link?",
            "The file has -4 hours left. How long does the link last?",
            "The file has 6.3 hours left. How long does the link last?",
            "The file has 900 hours left. How long does the link last?",
            "If the link is 3 hours old, when does the file expire?",
        ):
            with self.subTest(question=question):
                self.assertEqual(self.ask(question)["state"], "waiting")
        self.assertEqual(self.ask("8 hours")["details"]["deadline"]["valid_seconds"], 28800)

    def test_multiple_rules_require_scoping_and_each_revision_reads_fresh_evidence(self):
        (self.root / "legacy.py").write_text(ALTERNATE, encoding="utf8")
        waiting = self.ask()
        self.assertEqual(waiting["state"], "waiting")
        self.assertIn("legacy.py", waiting["text"])
        self.assertNotIn("citations", waiting["details"])
        row = self.ask("`legacy.py`")
        self.assertEqual(row["rev"], 2)
        self.assertIn("210 minutes", row["text"])
        self.assertEqual({c["path"] for c in row["details"]["citations"]}, {"legacy.py"})
        self.assertEqual(self.ask("`exports.py`")["details"]["deadline"]["limit"], "file")

    def test_do_not_assume_an_approximation_or_the_links_age_is_the_file_lifetime(self):
        for text in (
            "With 6 hours left on the link, when does the file expire?",
            "The file has 6 hours left on the link.",
            "The file has less than 6 hours left. How long does the share link work?",
            "The file has roughly 6 hours left. How long does the link last?",
            "The file has up to 6 hours left. How long does the link work?",
            "The file has 6 hours or less remaining. How long does the link work?",
            "The file has 6 hours or more left. How long does the link work?",
            "文件还剩 6 小时以上，链接能用多久？",
            "文件还剩 6 小时以下，链接能用多久？",
            "File expires in at least 10 hours. And the link?",
            "文件还剩不到 6 小时，链接能用多久？",
            "文件大约还有 8 小时，分享链接多久到期？",
            "链接仅剩 6 小时，文件还能存放多久？",
        ):
            with self.subTest(text=text):
                answer = self.ask(text)
                self.assertEqual(answer["state"], "waiting")
                self.assertNotIn("valid_seconds", answer["details"]["deadline"])
        row = self.ask("When does the link expire with 6 hours left on the file?")
        self.assertIn("6 hours", row["text"])

    def test_plain_filename_can_select_a_listed_rule_after_a_conflict(self):
        (self.root / "legacy.py").write_text(ALTERNATE, encoding="utf8")
        self.assertEqual(self.ask("文件只剩 6 小时，链接能用多久？")["state"], "waiting")
        row = self.ask("legacy.py")
        self.assertIn("210 分钟", row["text"])
        self.assertEqual(row["details"]["deadline"]["path"], "legacy.py")

    def test_numeric_follow_up_keeps_the_language_of_the_clarification(self):
        self.assertEqual(self.ask("文件和链接谁先过期？")["state"], "waiting")
        self.assertIn("6 小时", self.ask("6h")["text"])

    def test_competing_policy_between_prepare_and_commit_blocks_delivery(self):
        self.submit()
        worker = self.h.claim("A")
        self.assertEqual(worker.step(), "checkpoint")
        worker.prepare()
        (self.root / "legacy.py").write_text(ALTERNATE, encoding="utf8")
        self.assertEqual(worker.commit(), "checkpoint")
        self.assertEqual(worker.steps[-1]["tool"], "feedback")
        self.assertEqual(self.store.outbox(), [])
        self.assertEqual(worker.run().state, "waiting")

    def test_restart_and_rule_edit_do_not_publish_the_cached_bound(self):
        self.submit()
        old = self.h.claim("A")
        old.step()
        old.prepare()
        self.time += 6
        self.rule.write_text(ALTERNATE, encoding="utf8")
        new = Harness(self.store, self.root, clock=lambda: self.time).claim("B")
        self.assertEqual(new.steps[0]["tool"], "deadline")
        self.assertEqual(new.run().state, "done")
        self.assertEqual(old.commit(), "stale")
        (reply,) = self.store.outbox()
        self.assertIn("210 minutes", reply["text"])

    def test_followup_fences_a_computed_answer(self):
        self.submit()
        old = self.h.claim("A")
        old.step()
        old.prepare()
        self.submit("文件还剩 48 小时，分享链接能用多久？")
        self.assertEqual(old.commit(), "stale")
        self.h.drain(1)
        (reply,) = self.store.outbox()
        self.assertEqual(reply["details"]["deadline"]["limit"], "link")
        self.assertEqual(reply["rev"], 2)

    def test_source_is_never_imported_and_unsupported_rules_stay_open(self):
        sentinel = self.tmp / "must-not-exist"
        for unsupported in (
            ALTERNATE.replace("min(", "max("),
            ALTERNATE.replace("days=2", "days=True"),
            ALTERNATE.replace("issued_at + PUBLIC", "issued_at + external()"),
            ALTERNATE + "PUBLIC = timedelta(hours=1)\n",
            ALTERNATE + f"open({str(sentinel)!r}, 'w').close()\n",
            ALTERNATE + "min = max\n",
            ALTERNATE + "broken(\n",
            ALTERNATE.split("def")[0],
        ):
            with self.subTest(rule=unsupported):
                self.rule.write_text(unsupported, encoding="utf8")
                self.assertEqual(self.ask()["state"], "waiting")
                self.assertFalse(sentinel.exists())

    def test_missing_rule_and_scanner_limits_never_fall_back_to_one_quote(self):
        with patch("signal_yard.workspace.MAX_ENTRIES", 0):
            self.assertEqual(self.ask()["state"], "waiting")
        self.rule.unlink()
        self.assertEqual(self.ask()["state"], "waiting")

    def test_quotes_only_and_model_argument_boundary(self):
        self.h.quotes_only = True
        row = self.ask()
        self.assertEqual(row["text"], "\n".join(c["quote"] for c in row["details"]["citations"]))
        self.assertNotIn("6 hours", row["text"])
        validate_action({"tool": "deadline", "args": {}})
        for args in ({"path": "exports.py"}, {"remaining": 10}, {"limit": 100}):
            with self.assertRaises(ModelError):
                validate_action({"tool": "deadline", "args": args})
        for path in ("../outside.py", ".hidden.py", "config.yaml", "secret.py"):
            with self.assertRaises(ToolError):
                self.h.workspace.run("deadline", {"path": path})
            self.assertEqual(self.ask(QUESTION + " `" + path + "`")["state"], "waiting")
