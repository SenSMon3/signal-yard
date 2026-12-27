"""Compare a real process race with the saved run, never with a timing threshold."""

import json
import unittest
from statistics import median

from lab.contenders import CANCELLED, DUE, RECORD, _counts, run


class ContenderTests(unittest.TestCase):
    def test_replay_preserves_counts_across_processes(self):
        saved = json.loads(RECORD.read_text("utf8"))
        current = run()
        self.assertEqual(current["counts"], saved["counts"])
        self.assertEqual(current["scenario"], saved["scenario"])
        self.assertEqual(current["environment"]["process_start"], "spawn")
        self.assertEqual(current["counts"]["deferred"], 12)
        self.assertEqual(current["counts"]["claims_at_wake"], 11)
        self.assertEqual(current["counts"]["workers_with_a_claim"], 3)
        self.assertEqual(current["counts"]["recovered_claims"], 1)
        self.assertEqual(current["counts"]["answers"], 11)
        for key in ("duplicate_claims_at_wake", "duplicate_deliveries", "deliveries_after_cancel"):
            self.assertEqual(current["counts"][key], 0)
        for report in (current, saved):
            times = report["wall_ms"]
            samples = times["successful_claim_to_delivery"]
            self.assertEqual(len(samples), report["counts"]["answers"])
            self.assertEqual(samples, sorted(samples))
            self.assertEqual(median(samples), times["median"])
            self.assertGreaterEqual(times["whole_run"], max(samples))
            self.assertEqual(set(report["environment"]), {"python", "platform", "process_start"})

    def test_duplicate_and_cancelled_delivery_counters_detect_bad_records(self):
        claim = {
            "kind": "claim",
            "at": DUE,
            "thread": "order",
            "rev": 1,
            "details": {"worker": "red", "recovered": False},
        }
        reply = {"thread": "order", "rev": 1, "state": "done"}
        counts = _counts(
            [claim, claim, {**claim, "rev": 2}],
            [reply, reply, {**reply, "rev": 2}, {**reply, "thread": CANCELLED}],
        )
        self.assertEqual(counts["duplicate_claims_at_wake"], 1)
        self.assertEqual(counts["duplicate_deliveries"], 1)
        self.assertEqual(counts["deliveries_after_cancel"], 1)
