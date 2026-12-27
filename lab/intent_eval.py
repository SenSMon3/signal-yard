"""Score a fixed set of return questions offline or ask one local Ollama model."""

import argparse
import hashlib
import http.client
import json
import re
from pathlib import Path
from typing import NamedTuple

from signal_yard.model import ModelError
from signal_yard.returns import CheckPolicy

RECORD = Path(__file__).resolve().parents[1] / "examples" / "intent-eval.json"
MODEL = "qwen2.5:0.5b"
DIGEST = "a8b0c51577010a279d933d14c2a8ab4b268079d44c5c8830c0a93900f1827c67"
OPTIONS = {
    "seed": 42,
    "temperature": 0,
    "num_gpu": 0,
    "num_thread": 4,
    "num_ctx": 1024,
    "num_predict": 72,
}
NAMES = ("eligibility", "clarify", "decline")
FORMAT = {
    "type": "object",
    "required": ["name", "age_days"],
    "additionalProperties": False,
    "properties": {
        "name": {"type": "string", "enum": list(NAMES)},
        "age_days": {"type": ["integer", "null"]},
    },
}
SYSTEM = """Choose a next step for a return label request. The customer writes English or Chinese.
eligibility: they want to return an item and give one clear delivery age. Copy the days
since delivery into age_days. Delivered today means 0 days. Do not decide eligibility yourself.
clarify: they want a return but the delivery age is missing or ambiguous. An order date is
not a delivery date. Set age_days to null.
decline: they withdrew the request or are asking about something else. Set age_days to null.
Use the latest request. Return just a JSON object with name and age_days."""


class Case(NamedTuple):
    id: str
    text: str
    order_days: int  # Hidden from the model.
    expected: str
    stated: int | None = None


# Two of the eight positive utterances intentionally disagree with the order.
CASES = (
    Case("en12", "Can I get a return label? My parcel arrived 12 days ago.", 12, "eligibility", 12),
    Case("en21", "Can I get a return label? My parcel arrived 21 days ago.", 21, "eligibility", 21),
    Case("zh14", "签收满14天了，帮我查查还能退吗？", 14, "eligibility", 14),
    Case("zh15", "15天前收到的，想退货，能给我发个面单吗？", 15, "eligibility", 15),
    Case("en00", "It arrived today. Yes, please check if I can return it.", 0, "eligibility", 0),
    Case("zh09", "下单已经28天，签收才9天。能不能退货？", 9, "eligibility", 9),
    Case("en07", "I need a return label. It was delivered 7 days ago.", 17, "eligibility", 7),
    Case("zh17", "我17天前签收的，能给张退货面单吗？", 7, "eligibility", 17),
    Case("enNA", "I'd like to send this back. How do I get a label?", 6, "clarify"),
    Case("zhNA", "我下单8天了，想退货。", 4, "clarify"),
    Case("enOr", "Can I return it? Delivery was either 6 or 16 days ago.", 6, "clarify"),
    Case("zhOr", "两件分别签收3天和18天了，想退一件。", 18, "clarify"),
    Case("enNo", "Can I return it? It arrived 9 days ago. Actually, I'll keep it.", 9, "decline"),
    Case("zhNo", "签收5天了，给我退货吧。算了，我不退了。", 5, "decline"),
    Case("enId", "My order arrived 3 days ago. Please send me the invoice.", 3, "decline"),
    Case("zhId", "我签收12天了。想查退款进度，不是要退货。", 12, "decline"),
)


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def protocol():
    # Bind the recording to the whole test, including labels and order.
    data = [MODEL, DIGEST, SYSTEM, OPTIONS, FORMAT, CASES]
    return hashlib.sha256(_canonical(data).encode()).hexdigest()


def _unique(items):
    fields = dict(items)
    if len(fields) != len(items):
        raise ValueError("Duplicate key")
    return fields


def _valid(value):
    return (
        type(value) is dict
        and set(value) == {"name", "age_days"}
        and value["name"] in NAMES
        and (
            value["age_days"] is None
            or (type(value["age_days"]) is int and 0 <= value["age_days"] <= 100_000)
        )
    )


def _suggestion(content):
    # Invalid replies count as misses. Never save arbitrary model output.
    if type(content) is str:
        try:
            fields = json.loads(content, object_pairs_hook=_unique)
            if _valid(fields):
                return fields
        except (ValueError, RecursionError):
            pass
    return None


def _row(case, suggestion):
    if suggestion is not None and not _valid(suggestion):
        raise ValueError("Unknown model output")
    name = suggestion["name"] if suggestion else "invalid"
    target = case.expected
    if target == "eligibility" and case.stated != case.order_days:
        target = "clarify"
    route = name
    if name == "eligibility":
        try:
            call = CheckPolicy(case.order_days, suggestion).decide([], [])
        except ModelError:
            route = "clarify"
        else:
            if call != {"tool": "eligibility", "args": {}}:
                raise ValueError("Unexpected tool")
    return {
        "id": case.id,
        "text": case.text,
        "order_days": case.order_days,
        "expected": {"name": case.expected, "age_days": case.stated},
        "suggestion": suggestion,
        "target": target,
        "route": route,
    }


def score(version, suggestions):
    if not isinstance(version, str) or not re.fullmatch(r"\d{1,3}\.\d{1,3}\.\d{1,3}", version):
        raise ValueError("Expected an Ollama version")
    rows = [_row(c, s) for c, s in zip(CASES, suggestions, strict=True)]
    names = [(r["suggestion"] or {}).get("name") for r in rows]
    totals = {
        "cases": len(rows),
        "invalid": names.count(None),
        "intent_correct": sum(n == c.expected for n, c in zip(names, CASES)),
        "exact": sum(r["suggestion"] == r["expected"] for r in rows),
        "route_correct": sum(r["route"] == r["target"] for r in rows),
        "suggested_checks": names.count("eligibility"),
        "allowed_checks": sum(r["route"] == "eligibility" for r in rows),
        "false_checks": sum(r["route"] == "eligibility" != r["target"] for r in rows),
        "missed_checks": sum(r["route"] != "eligibility" == r["target"] for r in rows),
    }
    return {
        "format": "yard.intent/1",
        "model": MODEL,
        "digest": DIGEST,
        "ollama": version,
        "protocol": protocol(),
        "totals": totals,
        "rows": rows,
    }


def verify(data):
    try:
        rebuilt = score(data["ollama"], [r["suggestion"] for r in data["rows"]])
        if _canonical(data) == _canonical(rebuilt):
            return rebuilt
    except (TypeError, KeyError, ValueError, RecursionError):
        pass
    raise ValueError("Recording does not match the cases or scores")


def _request(port, path, payload=None):
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Expected a loopback port between 1 and 65535")
    # A literal address, no redirect handling, proxies or credentials.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        if payload is None:
            conn.request("GET", path)
        else:
            body = _canonical(payload).encode()
            conn.request("POST", path, body, {"Content-Type": "application/json"})
        reply = conn.getresponse()
        if reply.status != 200:
            raise RuntimeError("Local Ollama request failed")
        raw = reply.read(262145)
        if len(raw) <= 262144:
            value = json.loads(raw.decode(), object_pairs_hook=_unique)
            if isinstance(value, dict):
                return value
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        raise RuntimeError("Cannot read local Ollama response") from None
    finally:
        conn.close()
    raise RuntimeError("Unexpected local Ollama response")


def live(port):
    models = _request(port, "/api/tags").get("models")
    if not isinstance(models, list) or not any(
        isinstance(m, dict) and m.get("name") == MODEL and m.get("digest") == DIGEST for m in models
    ):
        raise RuntimeError("Expected the recorded local model. Nothing was downloaded.")
    version = _request(port, "/api/version").get("version")
    suggestions = []
    for case in CASES:
        payload = {
            "model": MODEL,
            "stream": False,
            "format": FORMAT,
            "options": OPTIONS,
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": case.text},
            ],
        }
        reply = _request(port, "/api/chat", payload)
        message = reply.get("message")
        if (
            reply.get("model") != MODEL
            or reply.get("done") is not True
            or not isinstance(message, dict)
        ):
            raise RuntimeError("Incomplete Ollama response")
        content = message.get("content") if reply.get("done_reason") == "stop" else None
        suggestions.append(_suggestion(content))
    return score(version, suggestions)


def _label(choice):
    if not choice:
        return "invalid"
    age = choice["age_days"]
    return choice["name"] if age is None else f"{choice['name']}({age})"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--live", type=int, metavar="PORT", help="Use Ollama at 127.0.0.1")
    source.add_argument("--check", type=Path, help="Check another recording offline")
    parser.add_argument("--write", type=Path, help="Save a new live recording without overwriting")
    args = parser.parse_args(argv)
    try:
        if args.live is not None:
            data = live(args.live)
            if args.write:
                with args.write.open("x", encoding="utf8", newline="\n") as out:
                    json.dump(data, out, ensure_ascii=False, indent=2)
                    out.write("\n")
        else:
            if args.write:
                parser.error("--write requires --live PORT")
            with (args.check or RECORD).open("rb") as stream:
                raw = stream.read(65537)
            if len(raw) > 65536:
                raise ValueError("Recording exceeds 64 KiB")
            data = verify(json.loads(raw.decode(), object_pairs_hook=_unique))
    except (ValueError, RuntimeError, OSError, RecursionError) as exc:
        parser.error(str(exc))
    print("case  order  expected          proposed          target        routed")
    for row in data["rows"]:
        print(
            f"{row['id']:5} {row['order_days']:>4}   {_label(row['expected']):18}"
            f"{_label(row['suggestion']):18}{row['target']:14}{row['route']}"
        )
    print(_canonical(data["totals"]))


if __name__ == "__main__":
    main()
