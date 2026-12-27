"""The skill selector and its published recording must work without a running server."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from unittest.mock import patch

from lab import skill_eval as ev
from signal_yard.model import ChatPolicy, ModelError
from signal_yard.selector import select_skill, validate_target
from signal_yard.skills import SkillCatalog

URL = "http://127.0.0.1:11434/v1/chat/completions"


def choose(question="Can we retry?", catalog=ev.CATALOG, endpoint=URL, model=ev.MODEL, timeout=5):
    return select_skill(question, catalog, endpoint=endpoint, model=model, timeout=timeout)


def reply(content='{"skill":"retry-budget"}', reason="stop", **fields):
    message = {"role": "assistant", "content": content, **fields}
    return {"choices": [{"message": message, "finish_reason": reason}]}


class Selector(unittest.TestCase):
    @patch.object(ChatPolicy, "_post", autospec=True)
    def test_only_metadata_is_sent(self, post):
        post.return_value = reply()
        catalog = SkillCatalog.bundled()
        entries = catalog.list()
        self.assertEqual(tuple((e.name, e.description) for e in entries), ev.CATALOG)
        with patch.object(SkillCatalog, "activate") as activate:
            self.assertEqual(choose(ev.CASES[1].text, iter(entries)), ev.RETRY)
        activate.assert_not_called()
        post.assert_called_once()
        client, body = post.call_args.args
        self.assertEqual(client._response_budget, 5)
        self.assertEqual(client._timeout, 5)
        payload = json.loads(body)
        self.assertEqual(payload, list(ev.requests())[3])
        self.assertFalse(payload["stream"])
        context = json.loads(payload["messages"][1]["content"])
        self.assertEqual(context["question"], ev.CASES[1].text)
        self.assertEqual(context["catalog"], [entry._asdict() for entry in ev.CATALOG])
        self.assertEqual(set(context), {"catalog", "question"})
        self.assertNotIn("tools", payload)
        for item in entries:
            self.assertNotIn(item.revision.encode(), body)

    @patch.object(ChatPolicy, "_post")
    def test_choice_is_bound_to_this_request(self, post):
        post.return_value = reply()
        self.assertIsNone(choose(catalog=ev.CATALOG[:1]))
        post.return_value = reply('{"skill":"link-expiry"}')
        self.assertEqual(choose(catalog=ev.CATALOG[:1]), ev.LINK)
        post.return_value = reply('{"skill":null}')
        self.assertIsNone(choose())

    @patch.object(ChatPolicy, "_post")
    def test_refuses_nonlocal_or_invalid_configuration_before_post(self, post):
        for endpoint in (
            "https://example.org/v1/chat/completions",
            URL.replace("127.0.0.1", "0.0.0.0"),
            URL.replace("127.0.0.1", "user@127.0.0.1"),
            URL.replace("11434", "65536"),
            URL.replace(":11434", ""),
            URL + "?key=private",
            URL + "/other",
        ):
            with self.subTest(endpoint=endpoint):
                with self.assertRaises(ModelError):
                    validate_target(endpoint, ev.MODEL)
                self.assertIsNone(choose(endpoint=endpoint))
        for model in ("", "demo-cloud", "demo:cloud", "model\n", "x" * 129):
            self.assertIsNone(choose(model=model))
        for timeout in (0, -1, 3601, True, float("nan")):
            self.assertIsNone(choose(timeout=timeout))
        post.assert_not_called()

    @patch.object(ChatPolicy, "_post")
    def test_bad_input_is_not_forwarded(self, post):
        for bad in (
            (),
            ev.CATALOG * 2,
            [ev.Entry(str(i), "valid") for i in range(33)],
            [ev.Entry("../missing", "caption")],
            [ev.Entry("Bad", "caption")],
            [ev.Entry("allowed", "text\ninstructions")],
            [ev.Entry("allowed", "x" * 1025)],
            [object()],
        ):
            self.assertIsNone(choose(catalog=bad))
        for question in ("", " ", "x" * 4097, "x\x00", "\ud800"):
            self.assertIsNone(choose(question))
        post.assert_not_called()

    @patch.object(ChatPolicy, "_post")
    def test_incomplete_or_untrusted_output_abstains(self, post):
        for item in (
            reply('{"skill":"../elsewhere"}'),
            reply('{"skill":"retry-budget","skill":"link-expiry"}'),
            reply('{"skill":"retry-budget","args":{"delay":0}}'),
            reply('{"skill":["retry-budget"]}'),
            reply('{"skill":"retry-budget"} explanation'),
            reply("invalid"),
            reply(reason="length"),
            reply(role="user"),
            reply(refusal="decline"),
            reply(tool_calls=[{"name": "unexpected"}]),
            reply(tool_calls={}),
            reply(function_call={"name": "unexpected"}),
            reply(function_call={}),
            dict(reply(), error={}),
            dict(reply(), model="different"),
            {"choices": reply()["choices"] * 2},
            {"choices": []},
            {"choices": [None]},
        ):
            post.return_value = item
            self.assertIsNone(choose())
        post.side_effect = ModelError("timeout")
        self.assertIsNone(choose())


class SkillExperiment(unittest.TestCase):
    def test_existing_recording_stops_before_a_live_request(self):
        with patch.object(ev, "live") as live, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                ev.main(["--live", "11434", "--write", str(ev.RECORD)])
            live.assert_not_called()

    def test_only_catalog_metadata_and_its_order_differ(self):
        primary = iter(ev.requests())
        for case, swapped in zip(ev.CASES, ev.requests(reverse=True), strict=True):
            bare, full = next(primary), next(primary)
            for body, entries in (
                (bare, [{"name": e.name} for e in ev.CATALOG]),
                (full, [e._asdict() for e in ev.CATALOG]),
                (swapped, [e._asdict() for e in reversed(ev.CATALOG)]),
            ):
                context = json.loads(body["messages"][1]["content"])
                self.assertEqual(context, {"question": case.text, "catalog": entries})
                schema = body["response_format"]["json_schema"]["schema"]
                allowed = schema["properties"]["skill"]["enum"]
                self.assertEqual(allowed, [e["name"] for e in entries] + [None])
        self.assertIsNone(next(primary, None))

    def test_null_and_invalid_do_not_earn_the_same_score(self):
        scores = ev.score("1.2.3", [(c.expected, None, ev.INVALID) for c in ev.CASES])["totals"]
        self.assertEqual(scores["names"]["correct"], 24)
        self.assertEqual(scores["descriptions"]["correct"], 8)
        self.assertEqual(scores["descriptions"]["missed"], 16)
        self.assertEqual(scores["reversed"]["correct"], 0)
        self.assertEqual(scores["reversed"]["invalid"], 24)

    @patch.object(ev, "ollama")
    @patch.object(ChatPolicy, "_post")
    def test_live_checks_the_local_model_and_records_invalid_choices(self, post, ollama):
        ollama.return_value = {"models": [{"name": ev.MODEL, "digest": "different"}]}
        with self.assertRaises(RuntimeError):
            ev.live(12345)
        post.assert_not_called()
        ollama.return_value = {
            "models": [{"name": ev.MODEL, "digest": ev.DIGEST}],
            "version": "0.1.2",
        }
        post.return_value = reply("not a choice")
        data = ev.live(12345)
        self.assertEqual(post.call_count, 72)
        for mode in ev.MODES:
            self.assertEqual(data["totals"][mode]["invalid"], 24)
        post.side_effect = ModelError("unavailable")
        with self.assertRaises(ModelError):
            ev.live(12345)

    def test_offline_recomputation_does_not_trust_totals_or_text(self):
        data = json.loads(ev.RECORD.read_bytes())
        self.assertEqual(ev.verify(data), data)
        for key in ("protocol", "order_protocol", "digest", "totals", "catalog"):
            changed = deepcopy(data)
            changed[key] = None
            with self.assertRaises(ValueError):
                ev.verify(changed)
        for key in ("text", "expected", "id", *ev.MODES):
            changed = deepcopy(data)
            changed["rows"][0][key] = "other"
            with self.assertRaises(ValueError):
                ev.verify(changed)
        out = io.StringIO()
        with patch.object(ev, "ollama") as api, patch.object(ChatPolicy, "_post") as post:
            with redirect_stdout(out):
                ev.main([])
            post.assert_not_called()
            api.assert_not_called()
        self.assertIn("zh429", out.getvalue())
        self.assertIn("enBoth", out.getvalue())
