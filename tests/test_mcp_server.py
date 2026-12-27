"""Exercise the process boundary with the official MCP client when installed."""

import asyncio
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from datetime import timedelta
from importlib.util import find_spec
from pathlib import Path

from signal_yard.mcp_server import load_policy

HAS_MCP = find_spec("mcp") is not None
if HAS_MCP:
    from mcp import ClientSession, McpError, StdioServerParameters
    from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
MODULE = "signal_yard.mcp_server"
RULE = "Returns accepted within 14 days of delivery."
TEXT = f"# Returns\n\n{RULE}\n"


def policy_file(test):
    folder = tempfile.TemporaryDirectory()
    test.addCleanup(folder.cleanup)
    path = Path(folder.name).resolve() / "returns.md"
    path.write_bytes(TEXT.encode())
    return path


class Files(unittest.TestCase):
    def setUp(self):
        self.policy = policy_file(self)

    def test_import_leaves_host_logging_alone(self):
        subprocess.run(
            [
                sys.executable,
                "-B",
                "-S",
                "-c",
                (
                    "import logging; logging.disable(logging.INFO); "
                    "import signal_yard.mcp_server; "
                    "assert logging.root.manager.disable == logging.INFO; "
                    "assert not logging.root.handlers"
                ),
            ],
            cwd=ROOT,
            check=True,
            timeout=10,
        )

    def test_reads_one_normalized_snapshot(self):
        data = TEXT.replace("\n", "\r\n").encode("utf-8-sig")
        self.policy.write_bytes(data)
        self.assertEqual(load_policy(self.policy), {"returns.md": TEXT.rstrip("\n")})

    def test_reject_unsafe_names_content_and_size(self):
        for name in (".returns.md", "policy.txt", "secret.md", ".cache/policy.md"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                path = self.policy.parent / name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(TEXT.encode())
                load_policy(path)
        for data in (
            b"",
            b" \t\n",
            b"\xff",
            b"tx\x00t",
            b"password = 'test-marker'",
            b"password: sample-placeholder",
            b"# Policy\n\n    api_key = unit-test-value",
            b"Token: sample-value",
            b"x" * 501,
            b"x\n" * 4097,
            b"line\n" * 27000,
        ):
            self.policy.write_bytes(data)
            with self.subTest(size=len(data)), self.assertRaises(ValueError):
                load_policy(self.policy)

    def test_hard_link_rejected(self):
        copy = self.policy.with_name("other.md")
        try:
            copy.hardlink_to(self.policy)
        except OSError:
            self.skipTest("Hard links unavailable")
        with self.assertRaises(ValueError):
            load_policy(copy)

    def test_file_and_directory_symlinks_rejected(self):
        link = self.policy.with_name("link.md")
        folder = self.policy.parent / "nested"
        real = folder / "sub"
        real.mkdir(parents=True)
        (real / self.policy.name).write_bytes(TEXT.encode())
        alias = self.policy.parent / "alias"
        try:
            link.symlink_to(self.policy)
            alias.symlink_to(folder, target_is_directory=True)
        except OSError:
            self.skipTest("Cannot create a symlink here")
        for path in (link, alias / "sub" / self.policy.name):
            with self.subTest(path=path), self.assertRaises(ValueError):
                load_policy(path)

    def test_cli_before_transport_or_optional_imports(self):
        for extra, reason in (
            ([], ".[mcp]"),
            (["--policy", str(self.policy)], "exactly one"),
            (["--allow", "print"], "invalid choice"),
        ):
            with self.subTest(reason=reason):
                process = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        "-S",
                        "-m",
                        MODULE,
                        "--policy",
                        str(self.policy),
                        *extra,
                    ],
                    cwd=ROOT,
                    capture_output=True,
                    check=False,
                    timeout=10,
                )
                self.assertEqual(process.returncode, 2)
                self.assertEqual(process.stdout, b"")
                self.assertIn(reason.encode(), process.stderr)
                self.assertNotIn(str(self.policy).encode(), process.stderr)


@unittest.skipUnless(HAS_MCP, "Install .[mcp] for stdio integration")
class Stdio(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.policy = policy_file(self)

    async def test_bad_protocol_messages_do_not_log_customer_text(self):
        # The official client would reject these shapes before they reach the server.
        marker = "customer-note-475"
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-B",
            "-m",
            MODULE,
            "--policy",
            str(self.policy),
            cwd=ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        async def send(data):
            process.stdin.write((json.dumps(data) + "\n").encode())
            await process.stdin.drain()

        async def response(number):
            while line := await process.stdout.readline():
                self.assertNotIn(marker.encode(), line)
                data = json.loads(line)
                if data.get("id") == number:
                    return data
            self.fail("Server closed before answering")

        try:
            async with asyncio.timeout(30):
                await send(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-06-18",
                            "capabilities": {},
                            "clientInfo": {"name": "test", "version": "1"},
                        },
                    }
                )
                self.assertIn("result", await response(1))
                await send({"jsonrpc": "2.0", "method": "notifications/initialized"})
                await send({"note": marker})
                await send(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "lookup", "arguments": marker},
                    }
                )
                self.assertIn("error", await response(2))
                await send({"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}})
                self.assertIn("result", await response(3))
                process.stdin.close()
                out, err = await process.communicate()
                self.assertEqual(process.returncode, 0)
                self.assertNotIn(marker.encode(), out + err)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()

    @asynccontextmanager
    async def client(self, *flags):
        config = StdioServerParameters(
            command=sys.executable,
            args=["-B", "-m", MODULE, "--policy", str(self.policy), *flags],
            cwd=ROOT,
        )
        async with (
            stdio_client(config) as pipes,
            ClientSession(*pipes, read_timeout_seconds=timedelta(seconds=20)) as session,
        ):
            ready = await session.initialize()
            self.assertEqual(ready.serverInfo.name, "signal-yard")
            self.assertIsNone(ready.capabilities.resources)
            self.assertIsNone(ready.capabilities.prompts)
            yield session

    async def assert_denied(self, client, name):
        with self.assertRaises(McpError) as error:
            await client.call_tool(name, {"age_days": 2})
        self.assertEqual(error.exception.error.code, -32602)

    async def test_default_is_lookup_only_and_cannot_read_neighbor(self):
        other = self.policy.with_name("neighbor.md")
        other.write_text("蓝色纸箱", encoding="utf-8")
        async with self.client() as client:
            (tool,) = (await client.list_tools()).tools
            self.assertEqual(tool.name, "lookup")
            self.assertTrue(tool.annotations.readOnlyHint)
            self.assertFalse(tool.annotations.openWorldHint)
            self.assertFalse(tool.inputSchema["additionalProperties"])
            self.assertEqual(tool.inputSchema["required"], ["query"])
            for name in ("eligibility", "read", "approve", "print"):
                await self.assert_denied(client, name)
            for args in (
                {"query": "蓝色纸箱", "path": str(other)},
                {"query": "ok", "documents": {"other.md": "wrong"}},
                {"query": "a\nb"},
                {"query": " "},
                {"query": "x" * 201},
                {"query": "returns", "limit": 11},
                {"query": "returns", "limit": True},
                {},
            ):
                result = await client.call_tool("lookup", args)
                self.assertTrue(result.isError)
                self.assertEqual(result.content[0].text, "invalid")
                self.assertIsNone(result.structuredContent)
            miss = await client.call_tool("lookup", {"query": "蓝色纸箱"})
            self.assertEqual(miss.structuredContent["citations"], [])
            hit = await client.call_tool("lookup", {"query": "rEtUrNs", "limit": 1})
            self.assertEqual(hit.structuredContent["citations"][0]["line"], 1)
            self.assertTrue(hit.structuredContent["truncated"])

    async def test_explicit_eligibility_and_strict_integer(self):
        async with self.client("--allow", "eligibility") as client:
            self.assertEqual([t.name for t in (await client.list_tools()).tools], ["eligibility"])
            await self.assert_denied(client, "lookup")
            for age in (-1, "14", True, 14.0, None, 100001):
                result = await client.call_tool("eligibility", {"age_days": age})
                self.assertTrue(result.isError)
                self.assertEqual(result.content[0].text, "invalid")
            result = await client.call_tool("eligibility", {"age_days": 14})
            self.assertTrue(result.structuredContent["eligible"])

    async def test_snapshot_survives_file_change_during_parallel_calls(self):
        async with self.client("--allow", "lookup", "eligibility") as client:
            names = {t.name for t in (await client.list_tools()).tools}
            self.assertEqual(names, {"lookup", "eligibility"})
            self.policy.write_bytes(TEXT.replace("14", "30").encode())
            hit, decision = await asyncio.gather(
                client.call_tool("lookup", {"query": "14 days"}),
                client.call_tool("eligibility", {"age_days": 21}),
            )
            digest = hashlib.sha256(TEXT.rstrip("\n").encode()).hexdigest()
            for result in (hit, decision):
                self.assertFalse(result.isError)
                data = result.structuredContent
                self.assertEqual(json.loads(result.content[0].text), data)
                self.assertEqual(data["source"], "returns.md")
                self.assertEqual(data["revision"], digest)
                self.assertEqual(
                    data["citations"], [{"path": "returns.md", "line": 3, "quote": RULE}]
                )
            self.assertEqual(decision.structuredContent["window_days"], 14)
            self.assertFalse(decision.structuredContent["eligible"])

    async def test_ambiguous_rule_and_unicode_lookup(self):
        self.policy.write_bytes((TEXT + "特殊情况需要单独处理。\n").encode())
        async with self.client("--allow", "lookup", "--allow", "eligibility") as client:
            decision = await client.call_tool("eligibility", {"age_days": 2})
            self.assertTrue(decision.isError)
            self.assertEqual(decision.content[0].text, "ambiguous_rule")
            lookup = await client.call_tool("lookup", {"query": "特殊情况"})
            self.assertEqual(lookup.structuredContent["citations"][0]["line"], 4)
