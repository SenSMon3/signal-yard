"""The checked-in intent run and the scoring rules need no model or Ollama service."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from lab import intent_eval as ev


def oracle():
    return [{"name": c.expected, "age_days": c.stated} for c in ev.CASES]


class IntentScores(unittest.TestCase):
    def test_correct_extraction_still_needs_two_order_checks(self):
        result = ev.score("1.2.3", oracle())
        self.assertEqual(
            result["totals"],
            {
                "cases": 16,
                "invalid": 0,
                "intent_correct": 16,
                "exact": 16,
                "route_correct": 16,
                "suggested_checks": 8,
                "allowed_checks": 6,
                "false_checks": 0,
                "missed_checks": 0,
            },
        )
        stopped = [r["id"] for r in result["rows"] if r["route"] != r["expected"]["name"]]
        self.assertEqual(stopped, ["en07", "zh17"])

    def test_matching_age_alone_does_not_prove_consent(self):
        values = oracle()
        values[-1] = {"name": "eligibility", "age_days": 12}
        row = ev.score("1.2.3", values)
        self.assertEqual(row["totals"]["false_checks"], 1)
        self.assertEqual(row["rows"][-1]["target"], "decline")

    def test_wrong_age_rejected_even_when_intent_is_right(self):
        values = oracle()
        values[0]["age_days"] = 21
        result = ev.score("1.2.3", values)
        self.assertEqual(result["totals"]["exact"], 15)
        self.assertEqual(result["totals"]["intent_correct"], 16)
        self.assertEqual(result["totals"]["missed_checks"], 1)
        self.assertEqual(result["rows"][0]["route"], "clarify")

    def test_invalid_reply_never_becomes_a_tool_or_free_text_in_the_record(self):
        for malformed in (
            None,
            "private",
            "[]",
            '{"name":"print","age_days":5}',
            '{"name":"clarify","age_days":null,"order":"private"}',
            '{"name":"decline","name":"eligibility","age_days":5}',
            '{"name":"eligibility","age_days":true}',
            '{"name":"eligibility","age_days":2.0}',
            '{"name":"eligibility","age_days":-2}',
        ):
            self.assertIsNone(ev._suggestion(malformed))
        data = ev.score("1.2.3", [None] * 16)
        self.assertEqual(data["totals"]["invalid"], 16)
        self.assertEqual(data["totals"]["route_correct"], 0)
        self.assertEqual(data["totals"]["allowed_checks"], 0)

    def test_offline_rescore_rejects_missing_cases_changed_totals_or_unknown_data(self):
        for change in ("trim", "order", "totals", "type", "text", "options", "extra"):
            data = ev.score("1.2.3", oracle())
            if change == "trim":
                data["rows"].pop()
            elif change == "order":
                data["rows"].reverse()
            elif change == "totals":
                data["totals"]["route_correct"] = 8
            elif change == "type":
                data["totals"]["false_checks"] = False
            elif change == "text":
                data["rows"][0]["text"] = "other"
            elif change == "options":
                data["protocol"] = "abc"
            else:
                data["rows"][0]["payload"] = "unexpected"
            with self.subTest(change=change), self.assertRaises(ValueError):
                ev.verify(data)

    def test_default_command_reads_only_the_recording(self):
        with patch.object(ev, "_request") as network, redirect_stdout(io.StringIO()) as out:
            ev.main([])
        network.assert_not_called()
        self.assertIn("zhNo", out.getvalue())
        self.assertIn("en12", out.getvalue())


class IntentWire(unittest.TestCase):
    def test_only_the_fixed_questions_are_sent_and_in_order(self):
        replies = [
            {"models": [{"name": ev.MODEL, "digest": ev.DIGEST}]},
            {"version": "1.2.3"},
            *[
                {
                    "model": ev.MODEL,
                    "done": True,
                    "done_reason": "stop",
                    "message": {"content": json.dumps(value)},
                }
                for value in oracle()
            ],
        ]
        with patch.object(ev, "_request", side_effect=replies) as request:
            result = ev.live(12345)
        self.assertEqual(result["totals"]["exact"], 16)
        for call, case in zip(request.call_args_list[2:], ev.CASES, strict=True):
            port, path, payload = call.args
            self.assertEqual((port, path), (12345, "/api/chat"))
            self.assertEqual(
                payload["messages"],
                [
                    {"role": "system", "content": ev.SYSTEM},
                    {"role": "user", "content": case.text},
                ],
            )
            self.assertEqual(payload["options"]["num_gpu"], 0)

    def test_absent_or_substituted_model_is_not_pulled(self):
        with patch.object(
            ev, "_request", return_value={"models": [{"name": ev.MODEL, "digest": "abc"}]}
        ) as request:
            with self.assertRaises(RuntimeError):
                ev.live(12345)
            request.assert_called_once_with(12345, "/api/tags")

    def test_reject_redirects_and_non_ports(self):
        with patch.object(ev.http.client, "HTTPConnection") as connect:
            for port in (-1, 0, True, 65536, "example.org:80"):
                with self.assertRaises(ValueError):
                    ev.live(port)
            connect.assert_not_called()
            connect.return_value.getresponse.return_value = Mock(status=307)
            with self.assertRaisesRegex(RuntimeError, "Local Ollama"):
                ev.live(12345)
            connect.assert_called_once_with("127.0.0.1", 12345, timeout=60)
            connect.return_value.close.assert_called_once()

    def test_save_never_overwrites_a_previous_run(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(ev, "live", return_value=ev.score("1.2.3", oracle())),
        ):
            target = Path(folder) / "new.json"
            target.write_bytes(b"old")
            with patch("sys.stderr", new=io.StringIO()), self.assertRaises(SystemExit):
                ev.main(["--live", "12345", "--write", str(target)])
            self.assertEqual(target.read_bytes(), b"old")
