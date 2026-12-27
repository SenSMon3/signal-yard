"""A real subprocess, a TCP endpoint and a disk-backed SQLite database."""

import unittest
from itertools import pairwise

from lab.crossing import LINES, run


class DeliveryTests(unittest.TestCase):
    def crossing(self, name, rev):
        r = run(name)
        self.assertEqual(r["B"]["state"], "done")
        self.assertEqual(r["final"]["state"], "done")
        self.assertEqual(len(r["outbox"]), 1)
        sent = r["outbox"][0]
        self.assertEqual((sent["rev"], sent["token"], sent["state"]), (rev, 2, "done"))
        self.assertEqual(sent["text"], LINES[rev - 1])
        self.assertEqual(sent["text"], r["B"]["proposal"])
        self.assertEqual(sent["details"]["citations"][0]["line"], rev)
        self.assertEqual([e["token"] for e in r["events"] if e["kind"] == "claim"], [1, 2])
        self.assertEqual(len([e for e in r["events"] if e["kind"] == "done"]), 1)
        self.assertLessEqual(sent["at"], r["released_at"])
        self.assertLess(r["blocked_at"], r["blocked"]["until"])
        self.assertEqual([s["tool"] for s in r["blocked"]["steps"]], ["search"])
        return r

    def assert_fenced(self, r):
        self.assertEqual(r["A"]["state"], "stale")
        self.assertEqual(r["A"]["token"], 1)
        self.assertEqual(r["A"]["proposal"], LINES[0])
        self.assertEqual([e["kind"] for e in r["events"][-2:]], ["done", "stale"])
        self.assertEqual(r["events"][-1]["token"], 1)
        self.assertEqual(r["events"][-1]["details"]["operation"], "finish")
        self.assertGreaterEqual(r["events"][-1]["at"], r["released_at"])

    def assert_resumed(self, r):
        self.assertEqual(r["final"]["steps"], r["blocked"]["steps"])
        self.assertEqual(r["final"]["attempt"], 2)
        self.assertEqual([q["tool"] for q in r["requests"]], ["search", "answer", "answer"])
        self.assertEqual(r["requests"][-1]["worker"], "B")
        self.assertEqual(r["requests"][-1]["previous_steps"], ["search"])
        claim = [e for e in r["events"] if e["kind"] == "claim"][-1]
        self.assertTrue(claim["details"]["recovered"])
        self.assertGreaterEqual(claim["at"], r["blocked"]["until"])

    def test_follow_up_while_answer_is_in_flight(self):
        r = self.crossing("follow-up", 2)
        self.assert_fenced(r)
        self.assertEqual(r["final"]["attempt"], 1)
        self.assertNotEqual(r["final"]["steps"], r["blocked"]["steps"])
        self.assertEqual(r["requests"][2]["previous_steps"], [])
        self.assertEqual(r["requests"][2]["tool"], "search")
        self.assertLess(r["released_at"], r["blocked"]["until"])

    def test_kill_from_the_parent_after_search(self):
        r = self.crossing("crash", 1)
        self.assertEqual(r["A"]["state"], "killed")
        self.assertNotEqual(r["A"]["returncode"], 0)
        self.assertNotIn("stale", [e["kind"] for e in r["events"]])
        self.assert_resumed(r)

    def test_progress_on_the_socket_does_not_renew_the_lease(self):
        r = self.crossing("drip", 1)
        self.assert_fenced(r)
        self.assert_resumed(r)
        self.assertLess(r["socket_timeout"], r["lease_seconds"])
        times = [r["blocked_at"], *r["drip_bytes_at"], r["released_at"]]
        self.assertGreater(len(r["drip_bytes_at"]), 1)
        self.assertLess(max(b - a for a, b in pairwise(times)), r["socket_timeout"])
        self.assertGreater(r["released_at"] - r["blocked_at"], r["socket_timeout"])
