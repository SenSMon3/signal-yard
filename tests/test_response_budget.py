"""A socket timeout alone does not limit the entire response."""

import math
import time
import unittest

from lab.crossing import FIRST, server_for
from signal_yard.model import ChatPolicy, ModelError


class BudgetTests(unittest.TestCase):
    def test_budget_interrupts_a_drip_even_while_bytes_keep_arriving(self):
        messages = [{"role": "user", "text": FIRST}]
        with server_for("drip") as server:
            policy = ChatPolicy(
                f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                "A",
                timeout=1.5,
                response_budget=0.6,
            )
            first = policy.decide(messages, [])
            self.assertEqual(first["tool"], "search")
            match = {"path": "test.py", "line": 1, "text": "Exports expire after 30 days."}
            step = {**first, "observation": {"matches": [match]}}
            start = time.monotonic()
            with self.assertRaisesRegex(ModelError, "response budget exceeded"):
                policy.decide(messages, [step])
            elapsed = time.monotonic() - start
            self.assertTrue(server.blocked.is_set())
            self.assertLess(elapsed, 1.5)
            # Cancelling one request must not poison the next connection.
            self.assertEqual(policy.decide(messages, []), first)

    def test_invalid_budgets(self):
        for value in (True, 0, -1, 3601, math.nan, math.inf, "30"):
            with self.subTest(value=value), self.assertRaises(ModelError):
                ChatPolicy("http://127.0.0.1/v1", "test", response_budget=value)
