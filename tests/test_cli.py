import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from signal_yard.cli import main
from signal_yard.replay import FIXTURE, SCENARIOS, replay

ROOT = Path(__file__).resolve().parents[1]


class CommandTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.db = Path(scratch.name) / "inbox.sqlite"

    def call(self, *argv, code=0):
        output = io.StringIO()
        error = io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            status = main(["--db", str(self.db), *map(str, argv)])
        self.assertEqual(status, code, error.getvalue())
        return json.loads(output.getvalue()) if code == 0 else error.getvalue()

    def test_import_process_and_cursor(self):
        args = ["--repo", "paperkite/app", "--allow", "ada"]
        base = ROOT / "examples"
        self.call("ingest", base / "comment.json", *args)
        self.call("ingest", base / "follow-up.json", *args)
        self.assertTrue(self.call("ingest", base / "comment.json", *args)["duplicate"])
        self.call("work", "--root", FIXTURE)
        (result,) = self.call("outbox")
        self.assertEqual(result["rev"], 2)
        self.assertIn("24 hours", result["text"])
        self.assertEqual(self.call("outbox", "--after", result["id"]), [])
        events = self.call("events", "--thread", "paperkite/app#42")
        self.assertEqual(self.call("events", "--after", events[-2]["seq"]), events[-1:])
        self.assertEqual(self.call("work", "--root", FIXTURE), [])

    def test_owner_and_id_errors_return_nonzero(self):
        self.call("open", "one", "How long?", "--actor", "p", "--id", "42")
        self.call("work", "--root", FIXTURE)
        self.assertEqual(self.call("show", "one")["state"], "waiting")
        self.call("cancel", "one", code=2)
        self.call("reply", "one", "LINK_TTL", "--actor", "p", "--id", "42", code=2)
        self.call("reply", "one", "LINK_TTL", "--actor", "p", "--id", "43")
        self.call("work", "--root", FIXTURE)
        self.assertEqual(self.call("threads")[0]["state"], "done")
        self.call("show", "other", code=2)

    def test_one_shot_stays_local_without_explicit_opt_in(self):
        with patch("signal_yard.cli.ChatPolicy") as network:
            self.call("ask", "--root", FIXTURE, "--model", "example", "find this", code=2)
            result = self.call("ask", "--root", FIXTURE, "How many webhooks?")
        self.assertIn("three attempts", result["text"])
        self.assertFalse(self.db.exists())
        network.assert_not_called()

    def test_scripted_runs_need_no_persistent_db_or_api(self):
        with patch("signal_yard.cli.ChatPolicy") as network:
            for scenario in SCENARIOS:
                data = self.call("demo", "--scenario", scenario, "--json")
                self.assertEqual(data, replay(scenario))
                actions = data["frames"]
                if scenario == "redirect":
                    self.assertEqual(actions[-1]["event"]["kind"], "stale")
                    self.assertNotIn("30 days", str(data["outbox"]))
                if scenario == "recovery":
                    resumed = [e for e in data["events"] if e["details"].get("recovered")]
                    self.assertEqual(len(resumed), 1)
                    self.assertEqual(resumed[0]["token"], 2)
                    searches = [
                        f
                        for f in actions
                        if f["lane"] == "A" and f["event"]["details"].get("tool") == "search"
                    ]
                    self.assertEqual(len(searches), 1)
                if scenario == "clarify":
                    self.assertEqual(
                        [m["state"] for m in data["outbox"]], ["waiting", "done", "done"]
                    )
        self.assertFalse(self.db.exists())
        network.assert_not_called()

    def test_jobs_or_empty_root_never_bind_the_wrong_checkout(self):
        self.call("work", "--root", "", code=2)
        self.call("work", "--root", ROOT, "--jobs", 0, code=2)
        self.assertEqual(self.call("work", "--root", FIXTURE), [])
        self.assertEqual(self.call("ask", "--root", FIXTURE, "FILE_TTL.")["state"], "done")

    def test_worker_reports_expired_final_attempt_even_when_queue_is_empty(self):
        from signal_yard.store import Store

        db = Store(self.db)
        db.submit("e", "x", "owner", "text", kind="open", now=1)
        db.claim("x", now=2, ttl=3)
        out = io.StringIO()
        with redirect_stdout(out):
            status = main(["--db", str(self.db), "work", "--root", str(FIXTURE), "--attempts", "1"])
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(out.getvalue())[0]["state"], "failed")
        self.assertEqual(self.call("work", "--root", FIXTURE), [])

    def test_api_key_needs_explicit_variable_name(self):
        args = (
            "work",
            "--root",
            FIXTURE,
            "--model",
            "stub",
            "--endpoint",
            "http://localhost:8000/chat",
        )
        with (
            patch.dict("os.environ", {"SIGNAL_YARD_API_KEY": "test-value"}),
            patch("signal_yard.cli.ChatPolicy") as chat,
        ):
            self.call(*args)
            self.assertIsNone(chat.call_args.kwargs["api_key"])
            self.call(*args, "--api-key-env", "SIGNAL_YARD_API_KEY")
            self.assertEqual(chat.call_args.kwargs["api_key"], "test-value")
            self.call(*args, "--api-key-env", "NOT_SET_YARD_TEST_KEY", code=2)

    def test_published_replay_is_reproducible(self):
        from lab.render import TARGET, javascript

        self.assertEqual(javascript(), TARGET.read_text(encoding="utf8"))
