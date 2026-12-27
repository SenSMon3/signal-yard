"""Exercise the real pipe, including failures before the worker reads stdin."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from signal_yard.runner import Runner, RunnerError, snapshot
from signal_yard.workspace import Workspace

RULE = "Returns accepted within 14 days of delivery."
DOCS = {"returns.md": "# Returns\n\n" + RULE + "\n"}
HIT = {"path": "returns.md", "line": 3, "quote": RULE}
AGE = {"age_days": 12}


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.runner = Runner(allowed={"lookup", "eligibility"})

    def error(self, code, tool, args, docs, *, runner=None):
        with self.assertRaises(RunnerError) as caught:
            (runner or self.runner).run(tool, args, documents=docs)
        exc = caught.exception
        self.assertEqual(vars(exc), {"code": code})
        self.assertEqual(exc.args, (code,))
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)
        return exc

    def test_boundary_and_reusable_citations(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        raw = DOCS["returns.md"].replace("\n", "\r\n")
        (base / "returns.md").write_bytes(raw.encode("utf8"))
        for age in (0, 12, 14, 15):
            result = self.runner.run(
                "eligibility", {"age_days": age}, documents={"returns.md": raw}
            )
            self.assertEqual(result, {"window_days": 14, "eligible": age <= 14, "citations": [HIT]})
            self.assertEqual(Workspace(base).verify(result["citations"][0]), HIT)

    def test_snapshot_preflight_copies_and_normalizes_without_starting_a_worker(self):
        with patch("signal_yard.runner.subprocess.Popen") as spawn:
            source = {"a.txt": "一\r\n二\r三"}
            result = snapshot(source)
            source.clear()
            self.assertEqual(result, {"a.txt": "一\n二\n三"})
            for path in ("../a.txt", "a.py"):
                with self.assertRaisesRegex(RunnerError, "invalid"):
                    snapshot({path: "private message"})
            with self.assertRaisesRegex(RunnerError, "limit"):
                snapshot({"a.txt": "a" * 501})
            spawn.assert_not_called()

    def test_startup_reserves_space_for_arguments_after_json_escaping(self):
        text = ('"' * 255 + "\n") * 512
        self.assertEqual(len(text.encode()), 128 * 1024)
        with self.assertRaisesRegex(RunnerError, "limit"):
            snapshot({"a.md": text.rstrip()})
        files = snapshot({"a.md": text[: 127 * 1024]})
        result = self.runner.run("lookup", {"query": "𠀀" * 200, "limit": 10}, documents=files)
        self.assertEqual(result, {"citations": [], "truncated": False})

    def test_missing_duplicate_conflicting_and_conditional_policies(self):
        for text in ("", "# Returns\n", "Returns accepted.", RULE.replace("14", "0")):
            self.error("missing_rule", "eligibility", AGE, {"returns.md": text})
        for extra in (RULE, RULE.replace("14", "30"), "Except on weekends."):
            for docs in ({"a.md": RULE + "\n" + extra}, {"b.txt": extra, **DOCS}):
                self.error("ambiguous_rule", "eligibility", AGE, docs)
        self.error("missing_rule", "eligibility", AGE, {})

    def test_lookup_is_literal_and_preserves_physical_line_numbers(self):
        docs = {"z.txt": "STRASSE?", "a.md": "# 手册\r\n使用说明\rStraße?\n..."}
        args = {"query": "straße?", "limit": 1}
        expected = {"path": "a.md", "line": 3, "quote": "Straße?"}
        self.assertEqual(
            self.runner.run("lookup", args, documents=docs),
            {"citations": [expected], "truncated": True},
        )
        self.assertEqual(
            self.runner.run("lookup", {"query": ".*"}, documents=docs),
            {"citations": [], "truncated": False},
        )
        hits = self.runner.run("lookup", {"query": "手册"}, documents=docs)
        self.assertEqual(hits["citations"][0]["quote"], "# 手册")
        self.assertFalse(hits["truncated"])

    def test_denial_precedes_all_input_handling_and_process_start(self):
        names = {"lookup"}
        reader = Runner(allowed=names)
        names.add("eligibility")
        with patch("signal_yard.runner.subprocess.Popen") as spawn:
            for tool in ("print", "shell", "read", "python", "http", ["lookup"]):
                self.error("denied", tool, {}, {})
            self.error("denied", "eligibility", AGE, DOCS, runner=reader)
            self.error("denied", "lookup", None, None, runner=Runner(allowed=set()))
            spawn.assert_not_called()

    def test_reject_bad_configuration(self):
        for timeout in (True, 0, -1, 61, float("nan"), float("inf"), "10"):
            with self.assertRaisesRegex(RunnerError, "invalid"):
                Runner(allowed={"lookup"}, timeout=timeout)
        for names in ({"print"}, "lookup", None, ["lookup", {}]):
            with self.assertRaisesRegex(RunnerError, "invalid"):
                Runner(allowed=names)

    def test_invalid_names_data_and_arguments_stay_out_of_the_child(self):
        with patch("signal_yard.runner.subprocess.Popen") as spawn:
            for path in ("/file.md", "../a.txt", "C:\\a.md", ".env.txt", "job.py", "a/b/../c.md"):
                self.error("invalid", "eligibility", AGE, {path: RULE})
            for docs in ({"a.md": "a", "A.md": "b"}, {"a.md": "\0"}, {"a.txt": b"bytes"}, None):
                self.error("invalid", "eligibility", AGE, docs)
            for age in (False, -1, 3.5, 100_001, "12", [12]):
                self.error("invalid", "eligibility", {"age_days": age}, DOCS)
            for args in ({"query": ""}, {"query": "\n"}, {"query": "x", "url": "https://example"}):
                self.error("invalid", "lookup", args, DOCS)
            for limit in (0, True, 11, 1.2):
                self.error("invalid", "lookup", {"query": "x", "limit": limit}, DOCS)
            self.error("invalid", "eligibility", {**AGE, "command": "ship"}, DOCS)
            spawn.assert_not_called()

    def test_count_byte_line_and_wire_limits_precede_spawn(self):
        with patch("signal_yard.runner.subprocess.Popen") as spawn:
            self.error("limit", "eligibility", AGE, {f"{n}.txt": RULE for n in range(17)})
            for text in (
                "a" * 501,
                "\n" * 4096,
                ("包" * 400 + "\n") * 110,
                ('"' * 255 + "\n") * 512,
            ):
                self.error("limit", "eligibility", AGE, {"a.txt": text})
            spawn.assert_not_called()

    def test_real_process_gets_no_message_in_command_or_environment(self):
        with (
            patch.dict(os.environ, {"YARD_API_KEY": "MY-CANARY"}),
            patch("signal_yard.runner.subprocess.Popen", wraps=subprocess.Popen) as spawn,
        ):
            self.runner.run("eligibility", AGE, documents=DOCS)
        pos, kw = spawn.call_args
        self.assertEqual(pos[0][1:4], ["-I", "-S", "-B"])
        self.assertNotIn(RULE, str(spawn.call_args))
        self.assertNotIn("MY-CANARY", str(spawn.call_args))
        self.assertEqual(set(kw["env"]), {"SystemRoot"} if os.name == "nt" else set())
        self.assertTrue(kw["close_fds"])
        self.assertIs(kw["stderr"], subprocess.DEVNULL)

    def test_private_values_do_not_reach_errors_or_parser_exception_chains(self):
        private = "ticket-219-private-customer-message"
        docs = {"notes.txt": private}
        self.error("missing_rule", "eligibility", AGE, docs)
        self.error("invalid", "lookup", {"query": private}, {"a.txt": private + "\ud801"})
        self.error("denied", private, {}, docs)
        for raw in (
            private.encode(),
            json.dumps({"error": private}).encode(),
            json.dumps({"error": "missing_rule", "debug": private}).encode(),
            json.dumps({"window_days": private}).encode(),
        ):
            with patch("signal_yard.runner._exchange", return_value=raw):
                exc = self.error("worker", "eligibility", AGE, docs)
                self.assertNotIn(private, repr(exc))
        with patch("signal_yard.runner._exchange", side_effect=OSError(private)):
            self.error("worker", "eligibility", AGE, docs)

    def test_bad_worker_reply_cannot_change_the_window_or_citation(self):
        ok = {"window_days": 14, "eligible": True, "citations": [HIT]}
        for edit in (
            {"window_days": 30},
            {"eligible": 1},
            {"citations": [{**HIT, "line": 4}]},
            {"citations": [{**HIT, "quote": RULE[:5]}]},
            {"citations": [{**HIT, "path": "elsewhere.md"}]},
            {"citations": []},
        ):
            raw = json.dumps({**ok, **edit}).encode()
            with patch("signal_yard.runner._exchange", return_value=raw):
                self.error("worker", "eligibility", AGE, DOCS)

    def child_failure(self, code, body, *, timeout=3):
        spawn = subprocess.Popen
        processes = []

        def substitute(command, **options):
            child = spawn([sys.executable, "-I", "-S", "-B", "-c", body], **options)
            processes.append(child)
            return child

        docs = {"notes.md": ("x" * 480 + "\n") * 240}
        with patch("signal_yard.runner.subprocess.Popen", side_effect=substitute):
            agent = Runner(allowed={"lookup"}, timeout=timeout)
            self.error(code, "lookup", {"query": "ab"}, docs, runner=agent)
        (child,) = processes
        self.assertIsNotNone(child.returncode)
        self.assertTrue(child.stdout.closed and child.stdin.closed)
        self.assertFalse(any(t.name == "yard-tool-io" for t in threading.enumerate()))

    def test_timeout_also_covers_a_full_stdin_pipe(self):
        self.child_failure("timeout", "import time; time.sleep(8)", timeout=0.15)

    def test_overproducing_worker_is_stopped_and_reaped(self):
        self.child_failure("limit", "import sys; sys.stdin.read(); sys.stdout.write('x'*2000000)")

    def test_worker_exiting_early_is_not_a_success(self):
        self.child_failure("worker", "import sys; sys.exit(7)")

    def test_overlapping_requests_do_not_share_snapshots(self):
        def check(n):
            docs = {"a.txt": f"Parcel {n}"}
            result = self.runner.run("lookup", {"query": "parcel"}, documents=docs)
            return result["citations"][0]["quote"]

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(check, range(8))), [f"Parcel {n}" for n in range(8)])


if __name__ == "__main__":
    unittest.main()
