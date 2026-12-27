"""One request on stdin, one reply on stdout. Runs with site imports disabled."""

import json
import re
import sys

MAX_REQUEST = 256 * 1024
MAX_REPLY = 32 * 1024
RULE = re.compile(r"Returns accepted within ([1-9][0-9]{0,3}) days of delivery\.")


def _lines(documents):
    for path in sorted(documents):
        for number, text in enumerate(documents[path].split("\n"), 1):
            yield {"path": path, "line": number, "quote": text}


def _lookup(args, documents):
    query = args["query"].casefold()
    limit = args.get("limit", 5)
    hits = []
    for line in _lines(documents):
        if query in line["quote"].casefold():
            if len(hits) == limit:
                return {"citations": hits, "truncated": True}
            hits.append(line)
    return {"citations": hits, "truncated": False}


def _eligibility(args, documents):
    # A second sentence might be an exception. Never choose the first hit.
    rule = None
    for line in _lines(documents):
        text = line["quote"].strip(" \t")
        if not text or text == "# Returns":
            continue
        if rule is not None:
            return {"error": "ambiguous_rule"}
        rule = line
    match = RULE.fullmatch(rule["quote"]) if rule else None
    if not match:
        return {"error": "missing_rule"}
    window = int(match[1])
    return {
        "window_days": window,
        "eligible": args["age_days"] <= window,
        "citations": [rule],
    }


def _handle():
    raw = sys.stdin.buffer.read(MAX_REQUEST + 1)
    if len(raw) > MAX_REQUEST:
        return {"error": "limit"}
    request = json.loads(raw)
    tool = request["tool"]
    if tool == "lookup":
        return _lookup(request["args"], request["documents"])
    if tool == "eligibility":
        return _eligibility(request["args"], request["documents"])
    return {"error": "denied"}


def _main():
    if sys.platform == "linux":
        import resource

        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        budget = 192 * 1024 * 1024
        if soft == resource.RLIM_INFINITY or soft > budget:
            resource.setrlimit(resource.RLIMIT_AS, (budget, hard))

    try:
        reply = json.dumps(_handle(), ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(reply) > MAX_REPLY:
            reply = b'{"error":"limit"}'
    except (KeyError, TypeError, ValueError, RecursionError, MemoryError):
        reply = b'{"error":"worker"}'
    sys.stdout.buffer.write(reply)


if __name__ == "__main__":
    _main()
