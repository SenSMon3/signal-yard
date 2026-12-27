"""Offline policy tests. HTTP traffic stays on an ephemeral loopback port."""

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from signal_yard.model import (
    MAX_REQUEST_BYTES,
    MAX_RESPONSE_BYTES,
    ChatPolicy,
    ModelError,
    validate_action,
)
from signal_yard.runtime import Harness
from signal_yard.store import Store

SEARCH = {"tool": "search", "args": {"query": "TTL"}}
CITATION = {"path": "docs.md", "line": 2, "quote": "TTL = 20"}
ANSWER = {"tool": "answer", "args": {"text": "20 seconds.", "citations": [CITATION]}}
KEY = "fictional-unit-test-value"


def completion(action, finish="stop"):
    content = action if isinstance(action, str) else json.dumps(action)
    message = {"role": "assistant", "content": content, "reasoning_content": "discard me"}
    return json.dumps({"choices": [{"message": message, "finish_reason": finish}]}).encode()


class ActionTests(unittest.TestCase):
    def test_shared_action_grammar(self):
        for action in [
            {"tool": "list", "args": {}},
            SEARCH,
            {"tool": "read", "args": {"path": "docs.md", "start": 1, "end": 2}},
            {"tool": "ask", "args": {"question": "Which setting?"}},
            ANSWER,
        ]:
            self.assertIsNone(validate_action(action))

    def test_invalid_actions_are_rejected_before_dispatch(self):
        for action in [
            None,
            [],
            {},
            {**SEARCH, "reasoning": "private"},
            {"tool": "list", "args": []},
            {"tool": "write", "args": {}},
            {"tool": "search", "args": {"query": " "}},
            {"tool": "read", "args": {"path": "../docs.md", "start": 1, "end": 2}},
            {"tool": "ask", "args": {"question": " "}},
            {"tool": "ask", "args": {"question": "x" * 4097}},
            {"tool": "ask", "args": {"question": "\x1b[31m"}},
            {"tool": "answer", "args": {"text": "No evidence", "citations": []}},
            {"tool": "answer", "args": {"text": " ", "citations": [CITATION]}},
            {"tool": "answer", "args": {"text": "x" * 4097, "citations": [CITATION]}},
            {"tool": "answer", "args": {"text": "A", "citations": [CITATION] * 6}},
            {"tool": "answer", "args": {"text": "A", "citations": [{**CITATION, "line": False}]}},
        ]:
            with self.subTest(action=action), self.assertRaises(ModelError):
                validate_action(action)

    def test_errors_and_conflicting_envelopes_cannot_supply_a_valid_action(self):
        policy = ChatPolicy("https://example.invalid/chat", "fake")
        valid = json.loads(completion(SEARCH))
        choice = valid["choices"][0]
        message = choice["message"]
        for reply in [
            {**valid, "error": {"message": KEY}},
            {"choices": [{**choice, "error": KEY}]},
            {"choices": [choice, choice]},
            {"choices": [None]},
            {"choices": [{"message": KEY}]},
            {"choices": [{"message": {**message, "role": "user"}}]},
            {"choices": [{"message": {**message, "refusal": KEY}}]},
            {"choices": [{"message": {**message, "tool_calls": [{}]}}]},
            {"choices": [{"message": {**message, "function_call": {"name": KEY}}}]},
            {"choices": [{"message": {**message, "error": KEY}}]},
        ]:
            with self.subTest(reply=reply), patch.object(policy, "_post", return_value=reply):
                with self.assertRaises(ModelError) as error:
                    policy.decide([], [])
                self.assertNotIn(KEY, str(error.exception))

    def test_endpoint_and_config_validation_without_network(self):
        for url in [
            "https://example.invalid/v1/chat/completions",
            "http://127.0.0.1:8000/chat/completions",
            "http://localhost/v1/chat/completions",
            "http://[::1]:9000/v1/chat/completions",
        ]:
            ChatPolicy(url, "fake")
        for url in [
            None,
            "example.org/v1",
            "http://example.org/v1",
            "http://localhost.example.org/v1",
            "file:///model",
            "https://example.invalid",
            "http://127.0.0.1:99999/v1",
            "http://localhost/chat#fragment",
            "https://user:pass@example.org/chat",
            "http://localhost/chat\r\nX-Injected: yes",
            "http://[::1/v1",
        ]:
            with self.subTest(url=url), self.assertRaises(ModelError):
                ChatPolicy(url, "fake")
        for kwargs in [
            {"timeout": -1},
            {"timeout": True},
            {"timeout": float("nan")},
            {"timeout": float("inf")},
            {"api_key": "bad\r\nheader"},
            {"api_key": ""},
        ]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ModelError):
                ChatPolicy("http://localhost/chat", "fake", **kwargs)
        with self.assertRaises(ModelError):
            ChatPolicy("http://localhost/chat", "  ")


class LoopbackTests(unittest.TestCase):
    def setUp(self):
        self.requests = requests = []
        self.responses = responses = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                requests.append((self.path, self.headers, json.loads(body)))
                code, data = responses.pop(0) if responses else (500, b"unexpected retry")
                self.send_response(code)
                if code == 307:
                    self.send_header("Location", "/redirect")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}/v1/chat/completions?version=test"
        self.policy = ChatPolicy(self.url, "fake", api_key=KEY, timeout=3)

    def test_request_contains_only_dialogue_and_current_steps(self):
        self.responses.append((200, completion(SEARCH)))
        message = {"role": "user", "text": "查找 TTL"}
        step = {"tool": "list", "args": {}, "observation": {"paths": ["docs.md"]}}
        result = self.policy.decide(
            [{**message, "owner": "private"}], [{**step, "token": "private"}]
        )
        self.assertEqual(result, SEARCH)
        path, headers, body = self.requests[0]
        self.assertEqual(path, "/v1/chat/completions?version=test")
        self.assertEqual(headers["Authorization"], "Bearer " + KEY)
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(body["model"], "fake")
        self.assertFalse(body["stream"])
        self.assertEqual(body["response_format"], {"type": "json_object"})
        system, user = body["messages"]
        self.assertEqual(system["role"], "system")
        self.assertEqual(user["role"], "user")
        self.assertEqual(json.loads(user["content"]), {"messages": [message], "steps": [step]})
        self.assertNotIn(KEY, str(body))
        self.assertNotIn(KEY, repr(self.policy))

    def test_model_can_choose_a_check_without_supplying_its_own_limit(self):
        from signal_yard.replay import FIXTURE

        self.responses.append((200, completion({"tool": "deadline", "args": {}})))
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "model.db")
            store.submit(
                "one", "q", "reader", "文件还剩 2 小时，链接能用多久？", kind="open", now=1
            )
            Harness(store, FIXTURE, policy=self.policy).drain(1)
            (reply,) = store.outbox()
        self.assertEqual(reply["details"]["deadline"]["valid_seconds"], 7200)
        self.assertIn("2 小时", reply["text"])
        self.assertEqual(len(self.requests), 1)

    def test_run_harness_with_a_local_server_and_real_evidence(self):
        self.responses.extend([(200, completion(SEARCH)), (200, completion(ANSWER))])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            root.mkdir()
            (root / "docs.md").write_text("Cache\nTTL = 20 seconds", encoding="utf-8")
            store = Store(Path(temp) / "inbox.db")
            policy = ChatPolicy(self.url, "fake")
            harness = Harness(store, root, policy=policy, clock=lambda: 1)
            store.submit("event", "cache", "owner", "What is the TTL?", kind="open", now=1)
            self.assertEqual(harness.drain(jobs=1)[0].state, "done")
            result = store.outbox()[0]
            self.assertEqual(result["text"], ANSWER["args"]["text"])
            self.assertEqual(result["details"]["citations"], [CITATION])
        self.assertEqual(len(self.requests), 2)
        _, headers, body = self.requests[1]
        self.assertNotIn("Authorization", headers)
        context = json.loads(body["messages"][1]["content"])
        match = context["steps"][0]["observation"]["matches"][0]
        self.assertEqual(match, {"path": "docs.md", "line": 2, "text": "TTL = 20 seconds"})
        self.assertNotIn("discard me", str(body))

    def test_no_retries_redirects_or_error_body_disclosure(self):
        for status in (307, 401, 429, 500):
            self.responses.append((status, KEY.encode()))
            count = len(self.requests)
            with (
                self.subTest(status=status),
                self.assertRaisesRegex(ModelError, str(status)) as err,
            ):
                self.policy.decide([], [])
            self.assertEqual(len(self.requests), count + 1)
            self.assertNotIn(KEY, str(err.exception))

    def test_reject_malformed_incomplete_and_oversized_responses(self):
        for data in [
            b"\xff",
            b"{}",
            b"[]",
            b'{"choices":[]}',
            completion("not JSON " + KEY),
            completion("[]"),
            completion('{"tool":"ask","tool":"list","args":{}}'),
            completion('{"tool":"ask","args":{"question":"\\ud800"}}'),
            completion({"tool": "ask", "args": {"question": KEY}}),
            completion(SEARCH, finish="length"),
            completion({"tool": "shell", "args": {"command": KEY}}),
            b"x" * (MAX_RESPONSE_BYTES + 1),
        ]:
            self.responses.append((200, data))
            with self.subTest(size=len(data)), self.assertRaises(ModelError) as err:
                self.policy.decide([], [])
            self.assertNotIn(KEY, str(err.exception))

    def test_reject_invalid_or_oversized_input_before_sending(self):
        for messages in [[{}], [{"role": "user", "text": "x" * MAX_REQUEST_BYTES}]]:
            with self.assertRaises(ModelError):
                self.policy.decide(messages, [])
        self.assertFalse(self.requests)

    def test_transport_errors_are_sanitized(self):
        for error in (TimeoutError(KEY), OSError(KEY)):
            with patch("http.client.HTTPConnection.request", side_effect=error) as request:
                with self.assertRaises(ModelError) as caught:
                    self.policy.decide([], [])
                self.assertNotIn(KEY, str(caught.exception))
                request.assert_called_once()
