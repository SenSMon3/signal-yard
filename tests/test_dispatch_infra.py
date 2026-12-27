"""Offline contract checks. The optional four-project run is in docs/dispatch-infra.md."""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import UUID

from lab import dispatch_infra as infra
from lab import dispatch_local_infra as local

IDS = {12: str(UUID(int=1)), 21: str(UUID(int=2))}


def response(data, status=200, **headers):
    obj = Mock(status_code=status, headers=headers)
    obj.raise_for_status.return_value = obj
    obj.json.return_value = data
    return obj


def accepted(job, duplicate):
    return response(
        {"id": job, "deduplicated": duplicate},
        200 if duplicate else 202,
        location="/jobs/" + job,
    )


def finished(job, age):
    return {
        "id": job,
        "attempts": 1,
        "status": "succeeded",
        "output": json.dumps({"name": "eligibility", "age_days": age}),
    }


HISTORY = [{"type": kind} for kind in ("submitted", "started", "succeeded")]


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.orders = {
            age: [accepted(job, duplicate) for duplicate in (False, True)]
            for age, job in IDS.items()
        }

    def test_duplicate_keys_and_independent_orders(self):
        self.assertEqual(infra._receipts(self.orders), IDS)

    def test_duplicate_must_return_original_id(self):
        self.orders[12][1] = accepted(IDS[21], True)
        with self.assertRaisesRegex(RuntimeError, "reuse"):
            infra._receipts(self.orders)

    def test_keys_must_not_alias(self):
        self.orders[12] = self.orders[21]
        with self.assertRaisesRegex(RuntimeError, "shared"):
            infra._receipts(self.orders)

    def test_receipt_must_refer_to_the_returned_job(self):
        self.orders[12][1].headers["location"] = "/jobs/" + IDS[21]
        with self.assertRaisesRegex(RuntimeError, "reuse"):
            infra._receipts(self.orders)

    def test_order_survives_batching(self):
        for age, job in IDS.items():
            result = infra._result(age, job, HISTORY, finished(job, age))
            self.assertEqual(result, {"name": "eligibility", "age_days": age})

    def test_wrong_order_or_unexpected_action_stops_before_any_tool_runs(self):
        original = finished(IDS[12], 12)
        for changed in (
            {"output": finished(IDS[12], 21)["output"]},
            {"output": '{"name": "print", "age_days": 12}'},
            {"output": '{"name": "eligibility", "age_days": 12.0}'},
            {"output": '{"name": "eligibility", "age_days": 12, "path": "order"}'},
            {"id": IDS[21]},
            {"attempts": 2},
        ):
            with self.subTest(changed=changed), self.assertRaises(RuntimeError):
                infra._result(12, IDS[12], HISTORY, {**original, **changed})

    def test_unexpected_history_is_not_replayed_as_a_clean_run(self):
        with self.assertRaisesRegex(RuntimeError, "history"):
            infra._result(12, IDS[12], HISTORY[1:], finished(IDS[12], 12))

    def test_report_preserves_the_actual_batch_split(self):
        health = {
            "totals": {"submitted": 2, "duplicates": 2, "succeeded": 2},
            "queue": dict.fromkeys(("pending", "ready", "dead", "delayed"), 0),
        }
        for sizes in ([2], [1, 1]):
            stats = Mock(accepted=2, succeeded=2, batches=len(sizes))
            report = infra._report(health, [], 2, 2, sizes, stats)
            self.assertEqual(report["batches"], sizes)
            self.assertEqual(report["submissions"], 4)
            with self.assertRaisesRegex(RuntimeError, "counts"):
                infra._report(health, [], 2, 3, sizes, stats)
            health["queue"]["pending"] = 1
            with self.assertRaisesRegex(RuntimeError, "counts"):
                infra._report(health, [], 2, 2, sizes, stats)
            health["queue"]["pending"] = 0


class StartupTests(unittest.TestCase):
    def test_http_failure_does_not_expose_the_original_error(self):
        class HTTPError(Exception):
            pass

        with (
            patch.dict(sys.modules, {"httpx": Mock(HTTPError=HTTPError)}),
            patch.object(infra, "checkout", return_value=Path(".")),
            patch.object(infra, "_run", Mock(side_effect=HTTPError("private detail"))),
            self.assertRaisesRegex(RuntimeError, "local dispatch") as failed,
        ):
            infra.run_infra(Path("."))
        self.assertNotIn("private detail", str(failed.exception))
        self.assertTrue(failed.exception.__suppress_context__)

    def test_missing_checkout_never_spawns(self):
        with tempfile.TemporaryDirectory() as parent, patch.object(local, "_start") as start:
            with self.assertRaisesRegex(ValueError, "npm ci"):
                infra.run_infra(Path(parent))
            start.assert_not_called()

    def test_child_has_no_provider_key_or_inherited_startup_options(self):
        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": "unused", "NODE_OPTIONS": "--inspect"}),
            patch.object(local.shutil, "which", return_value="node"),
            patch.object(local.subprocess, "Popen") as spawn,
        ):
            process = spawn.return_value
            process.poll.return_value = None
            process.wait.side_effect = [subprocess.TimeoutExpired("node", 3), 0]
            with self.assertRaisesRegex(RuntimeError, "abort"), ExitStack() as stack:
                local._start(stack, ".", "node", "worker.ts")
                raise RuntimeError("abort")
            env = spawn.call_args.kwargs["env"]
            self.assertNotIn("OPENAI_API_KEY", env)
            self.assertNotIn("NODE_OPTIONS", env)
            process.terminate.assert_called_once()
            process.kill.assert_called_once()


@unittest.skipUnless(find_spec("uvicorn"), "Install the optional HTTP server")
class ServiceDeadlineTests(unittest.IsolatedAsyncioTestCase):
    async def test_lifespan_and_server_are_cancelled_on_stalled_start_and_stop(self):
        import uvicorn

        for started in (False, True):
            cancelled = set()

            async def blocked(scope, receive, send, *, cancelled=cancelled):
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.add("lifespan")

            async def stalled(server, sockets, *, started=started, cancelled=cancelled):
                asyncio.create_task(server.config.app({"type": "lifespan"}, None, None))
                server.started = started
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.add("server")

            with (
                self.subTest(started=started),
                patch.object(uvicorn.Server, "serve", stalled),
                patch.object(local, "_STARTUP_S", 0.2),
                patch.object(local, "_SHUTDOWN_S", 0.05),
            ):
                async with asyncio.timeout(2):
                    with self.assertRaises(TimeoutError):
                        async with local.serve(blocked):
                            self.assertTrue(started)
                self.assertEqual(cancelled, {"server", "lifespan"})
