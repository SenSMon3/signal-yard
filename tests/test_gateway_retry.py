"""Check the transport, store and CLI together, including the opt-in boundary."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

from lab.shift import WEB, check
from signal_yard.backpressure import retry_delay
from signal_yard.cli import main
from signal_yard.drill import FIXTURE, A, B, _provider, run
from signal_yard.model import ChatPolicy, ModelError
from signal_yard.skills import SkillCatalog
from signal_yard.store import RetryLater, Store
from signal_yard.tracing import Trace

QUESTION = "When does a link expire if the file has only 6 hours left?"
ENDPOINT = "http://127.0.0.1:9010/v1/chat/completions"


def cli(*args, code=0):
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        status = main(args)
    if status != code:
        raise AssertionError((status, code, err.getvalue(), out.getvalue()))
    return json.loads(out.getvalue()) if out.getvalue() else err.getvalue()


class ProviderTests(unittest.TestCase):
    def test_binding_follows_model_route_and_skill_but_allows_key_rotation(self):
        self.assertIsNone(ChatPolicy(ENDPOINT, "model").binding_id)
        pack = SkillCatalog.bundled()

        def key(url=ENDPOINT, model="m", skill="link-expiry", retry=True, credential="one"):
            return ChatPolicy(
                url,
                model,
                api_key=credential,
                honor_retry_after=retry,
                skill=pack.activate(skill) if skill else None,
            ).binding_id

        self.assertRegex(key(), r"^[a-f0-9]{64}$")
        self.assertEqual(key(), key(credential="two"))
        self.assertEqual(
            len(
                {
                    key(),
                    key(ENDPOINT + "/new"),
                    key(model="new"),
                    key(skill="retry-budget"),
                    key(skill=None),
                    key(retry=False),
                    key(credential=None),
                }
            ),
            7,
        )

    def test_only_unambiguous_wait_hints(self):
        for values in [
            [],
            ["10", "10"],
            ["3, 5"],
            ["2.0"],
            ["-1"],
            ["+2"],
            ["２"],
            ["8\r"],
            ["not a date"],
            ["9" * 11],
            [" "],
            [True],
            "8",
        ]:
            with self.subTest(value=values):
                self.assertIsNone(retry_delay(values))
        for value, delay in [("0", 1), ("  8\t", 8), ("0023", 23), ("3601", 3601)]:
            self.assertEqual(retry_delay([value]), delay)

    def test_utc_dates_wait_for_the_next_whole_second(self):
        epoch = datetime(2024, 1, 1, tzinfo=UTC).timestamp()
        header = "Mon, 01 Jan 2024 00:00:08 GMT"
        self.assertEqual(retry_delay([header], now=epoch + 0.1), 8)
        self.assertEqual(retry_delay([header], now=epoch + 8), 1)
        self.assertIsNone(retry_delay([header.replace("Mon", "Tue")], now=epoch))
        self.assertIsNone(retry_delay([header.replace("GMT", "UTC")], now=epoch))
        with self.assertRaises(ValueError):
            retry_delay([header], now=float("nan"))

    def test_only_registered_model_retries_with_one_header(self):
        for status in [400, 401, 403, 408, 429, 500, 502, 503, 504]:
            for enabled in (False, True):
                for values in (["8"], ["8", "9"], None):
                    with self.subTest(status=status, enabled=enabled, values=values):
                        conn = MagicMock()
                        reply = conn.getresponse.return_value.__enter__.return_value
                        reply.status = status
                        reply.headers.get_all.return_value = values
                        policy = ChatPolicy(ENDPOINT, "test", honor_retry_after=enabled)
                        retry = enabled and status in (429, 503) and values == ["8"]
                        with (
                            patch(
                                "signal_yard.model.http.client.HTTPConnection", return_value=conn
                            ),
                            self.assertRaises(RetryLater if retry else ModelError) as caught,
                        ):
                            policy.decide([{"role": "user", "text": QUESTION}], [])
                        if retry:
                            self.assertEqual(caught.exception.delay, 8)
                        conn.request.assert_called_once()
                        reply.read.assert_not_called()

    def test_slow_response_exhausts_budget_even_when_headers_request_a_retry(self):
        for status in (429, 503):
            for elapsed in (0.1, 1.1):
                conn = MagicMock()
                reply = conn.getresponse.return_value.__enter__.return_value
                reply.status = status
                reply.headers.get_all.return_value = ["8"]
                policy = ChatPolicy(ENDPOINT, "test", response_budget=1, honor_retry_after=True)
                with (
                    patch("signal_yard.model.http.client.HTTPConnection", return_value=conn),
                    patch("signal_yard.model.Timer"),
                    patch("signal_yard.model.time.monotonic", side_effect=[0, elapsed, elapsed]),
                ):
                    if elapsed < 1:
                        with self.assertRaises(RetryLater):
                            policy._post(b"{}")
                    else:
                        with self.assertRaisesRegex(ModelError, "response budget exceeded"):
                            policy._post(b"{}")

    def test_no_skill_body_or_retry_without_opt_in(self):
        for field in ({"skill": "link-expiry"}, {"honor_retry_after": 1}):
            with self.assertRaises(ModelError):
                ChatPolicy(ENDPOINT, "test", **field)
        policy = ChatPolicy(ENDPOINT, "test")
        with (
            patch.object(policy, "_post", side_effect=ModelError("stopped")) as post,
            self.assertRaises(ModelError),
        ):
            policy.decide([{"role": "user", "text": QUESTION}], [])
        body = json.loads(post.call_args.args[0])
        self.assertNotIn("skill", json.loads(body["messages"][-1]["content"]))

    def test_drill_http_trace_and_receipt_order(self):
        trace = Trace()
        row = run(trace=trace)
        check(row, "resume", 12)
        self.assertEqual(row["answers"], [B, A])
        self.assertEqual([x["line"] for x in row["citations"]], [5, 6, 10])
        debug = trace.snapshot()
        self.assertTrue(any(s["fields"].get("deferred") for s in debug["spans"]))
        self.assertNotIn("6 hours", json.dumps(debug))
        self.assertEqual(debug["dropped"], 0)

    def test_recorded_states_survive_restart_and_refusal(self):
        rows = json.loads((WEB / "runs.json").read_bytes())["cases"]
        self.assertEqual(len({(r["scene"], r["budget"]) for r in rows}), 20)
        for row in rows:
            check(row, row["scene"], row["budget"])
        for budget, scene, event, status in [
            (8, "resume", "restart", 429),
            (12, "late", "late", 429),
            (12, "cancel", "cancel", 429),
            (20, "busy", "repeat", 503),
            (12, "auth", "restart", 401),
        ]:
            with self.subTest(scene=scene):
                check(run(budget, 8, status, event), scene, budget)

    def test_cli_drill_input_and_translation(self):
        self.assertIn("whole seconds", cli("drill", "--after", "0", code=2))
        row = cli("drill", "--lang", "zh", "--json", "--budget", "12")
        self.assertIn("6 小时", row["answer"])
        self.assertEqual(row["calls"], [429, 200])
        self.assertEqual(cli("drill", "--json", "--after", "1", "--budget", "2")["answers"], [B, A])


class AgentCommands(unittest.TestCase):
    def test_unpaired_flags_are_rejected_even_for_default_or_empty_values(self):
        self.assertIn(
            "--retry-window", cli("work", "--root", str(FIXTURE), "--max-retries", "2", code=2)
        )
        self.assertIn(
            "--skill-revision requires",
            cli("ask", QUESTION, "--root", str(FIXTURE), "--skill-revision", "", code=2),
        )

    def test_catalog_does_not_read_instructions_into_listing(self):
        rows = cli("skills")
        self.assertEqual([r["name"] for r in rows], ["link-expiry", "retry-budget"])
        self.assertTrue(all("instructions" not in r for r in rows))
        self.assertIn("deadline", cli("skills", "link-expiry")["instructions"])
        self.assertIn("unknown", cli("skills", "../secret", code=2))

    def test_one_route_per_scope_with_an_explicit_activation_step(self):
        with tempfile.TemporaryDirectory() as folder:
            memory = Path(folder) / "choices.db"
            args = [
                "route",
                QUESTION,
                "--memory",
                str(memory),
                "--model",
                "test",
                "--endpoint",
                ENDPOINT,
                "--scope",
            ]
            with patch("signal_yard.selector.select_skill", return_value="link-expiry") as decide:
                a = cli(*args, "public")
                b = cli(*args, "public")
                c = cli(*args, "other")
                self.assertEqual(decide.call_count, 2)
                self.assertEqual([a["cached"], b["cached"], c["cached"]], [False, True, False])
                self.assertNotIn("instructions", a)
                self.assertEqual(a["revision"], cli("skills", "link-expiry")["revision"])
            with patch("signal_yard.selector.select_skill", return_value=None):
                self.assertEqual(cli(*args, "declined", code=1), {"skill": None})
            self.assertNotIn(QUESTION.encode(), memory.read_bytes())

    def test_worker_reopens_the_db_and_does_not_spin(self):
        revision = SkillCatalog.bundled().activate("link-expiry").revision
        with (
            tempfile.TemporaryDirectory() as tmp,
            _provider(429, 600, False, revision) as (url, calls),
        ):
            database = str(Path(tmp) / "inbox.db")
            db = ["--db", database]
            cli(*db, "open", "link", QUESTION)
            opts = [
                *db,
                "work",
                "--root",
                str(FIXTURE),
                "--jobs",
                "1",
                "--model",
                "test",
                "--endpoint",
                url,
                "--skill",
                "link-expiry",
                "--skill-revision",
                revision,
                "--retry-window",
                "900",
            ]
            self.assertEqual(cli(*opts)[0]["state"], "deferred")
            self.assertEqual(cli(*opts), [])
            self.assertEqual(cli(*db, "show", "link")["retry"]["retries"], 1)
            self.assertEqual(calls, [429])
            self.assertEqual(Store(database).outbox(), [])
            cli(*db, "cancel", "link")

    def test_json_is_portable_over_legacy_windows_pipes(self):
        out = io.BytesIO()
        with io.TextIOWrapper(out, encoding="cp1252") as stream, redirect_stdout(stream):
            self.assertEqual(main(["skills"]), 0)
            self.assertIn("分享链接", json.loads(out.getvalue())[0]["description"])

    def test_only_matching_worker_resumes_the_gateway_request(self):
        from signal_yard.runtime import Harness
        from signal_yard.store import InputRejected

        catalog = SkillCatalog.bundled()
        skill = catalog.activate("link-expiry")
        with (
            tempfile.TemporaryDirectory() as tmp,
            _provider(429, 8, False, skill.revision) as (url, calls),
        ):
            database = Path(tmp) / "work.db"
            cli("--db", str(database), "open", "link", QUESTION)
            clock = 10**10

            def worker(server=url, model="test", active=skill, retry=True):
                return Harness(
                    Store(database),
                    FIXTURE,
                    clock=lambda: clock,
                    policy=ChatPolicy(server, model, skill=active, honor_retry_after=retry),
                    retry_window=12 if retry else None,
                )

            self.assertEqual(worker().claim("one").run().state, "deferred")
            clock += 8
            for other in (
                worker(url + "/invalid"),
                worker(model="new"),
                worker(active=catalog.activate("retry-budget")),
                worker(retry=False),
            ):
                with self.assertRaisesRegex(InputRejected, "policy"):
                    other.claim("two")
            self.assertEqual(calls, [429])
            self.assertEqual(worker().claim("three").run().state, "done")
            self.assertEqual(calls, [429, 200])
            self.assertEqual(len(Store(database).outbox()), 1)

    def test_invalid_skill_never_contacts_a_server(self):
        opts = ["ask", QUESTION, "--root", str(FIXTURE)]
        self.assertIn("requires", cli(*opts, "--skill", "link-expiry", code=2))
        with patch("signal_yard.model.ChatPolicy._post") as send:
            error = cli(
                *opts,
                "--model",
                "m",
                "--endpoint",
                ENDPOINT,
                "--skill",
                "link-expiry",
                "--skill-revision",
                "0" * 64,
                code=2,
            )
            self.assertIn("changed", error)
            send.assert_not_called()
