import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from signal_yard.router import Router
from signal_yard.store import InputRejected, Store

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def sample(filename="comment.json"):
    return json.loads((EXAMPLES / filename).read_text("utf8"))


class IntakeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Store(Path(tmp.name) / "yard.sqlite")
        self.router = Router(self.db, clock=lambda: 7.0)

    def route(self, payload):
        return self.router.issue_comment(payload, repo="PaperKite/app", allow=["Ada", "ren"])

    def test_double_delivery_and_followup(self):
        self.assertFalse(self.route(sample())["duplicate"])
        self.assertEqual(self.route(sample("follow-up.json"))["rev"], 2)
        self.assertTrue(self.route(sample())["duplicate"])
        (thread,) = self.db.threads()
        self.assertEqual(thread["rev"], 2)
        self.assertEqual(thread["thread"], "paperkite/app#42")
        self.assertEqual(thread["owner"], "ada")
        self.assertEqual([event["kind"] for event in self.db.events()], ["open", "reply"])

    def test_bot_chatter_code_blocks_and_edits_are_silent(self):
        for body in (
            "what is this?",
            "see /yard ask hi",
            "/yard assistant",
            "```\n/yard ask hi\n```",
        ):
            item = sample()
            item["comment"]["body"] = body
            self.assertIsNone(self.route(item))
        self.assertIsNone(self.route({"action": "edited"}))
        bot = sample()
        bot["comment"]["user"]["type"] = "Bot"
        self.assertIsNone(self.route(bot))
        self.assertEqual(self.db.events(), [])

    def test_repo_sender_and_explicit_allowlist_are_checked(self):
        record = sample()
        wrong = deepcopy(record)
        wrong["repository"]["full_name"] = "different/repo"
        with self.assertRaises(InputRejected):
            self.route(wrong)
        wrong = deepcopy(record)
        wrong["sender"]["login"] = "ren"
        with self.assertRaises(InputRejected):
            self.route(wrong)
        with self.assertRaises(InputRejected):
            self.router.issue_comment(record, repo="paperkite/app", allow=["no"])
        with self.assertRaises(InputRejected):
            self.router.issue_comment(record, repo="paperkite/app", allow="ada")
        self.assertEqual(self.db.events(), [])

    def test_allowlisted_collaborator_cannot_hijack_a_thread(self):
        self.route(sample())
        other = sample("follow-up.json")
        other["sender"]["login"] = other["comment"]["user"]["login"] = "ren"
        with self.assertRaises(InputRejected):
            self.route(other)
        self.assertEqual(self.db.threads()[0]["rev"], 1)

    def test_invalid_comment_cannot_burn_a_stable_id(self):
        for text in ("/yard ask", "/yard ask " + ("a" * 4097), "/yard cancel why?"):
            item = sample()
            item["comment"]["body"] = text
            with self.assertRaises(InputRejected):
                self.route(item)
        item = sample()
        item["issue"]["number"] = True
        with self.assertRaises(InputRejected):
            self.route(item)
        self.assertFalse(self.route(sample())["duplicate"])

    def test_github_line_endings(self):
        item = sample()
        item["comment"]["body"] = "/yard ask\r\nWhere is LINK_TTL?"
        self.route(item)
        self.assertEqual(
            self.db.snapshot("paperkite/app#42")["messages"][0]["text"], "Where is LINK_TTL?"
        )

    def test_cancel_fences_a_worker_and_replay_is_inert(self):
        self.route(sample())
        lease = self.db.claim("solo", now=8, ttl=120)
        item = sample("follow-up.json")
        item["comment"]["body"] = "/yard cancel"
        self.assertEqual(self.route(item)["state"], "cancelled")
        self.assertTrue(self.route(item)["duplicate"])
        self.assertFalse(self.db.finish(lease, "done", "too late", now=9))
        self.assertEqual(self.db.outbox(), [])
