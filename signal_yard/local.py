"""Choose a structured expiry check or a literal lookup without calling a model."""

import re

from . import deadline

_STOP = {
    "a",
    "an",
    "about",
    "all",
    "am",
    "and",
    "are",
    "at",
    "be",
    "can",
    "do",
    "does",
    "for",
    "get",
    "how",
    "i",
    "in",
    "is",
    "it",
    "many",
    "me",
    "my",
    "of",
    "on",
    "or",
    "please",
    "tell",
    "that",
    "the",
    "this",
    "to",
    "what",
    "when",
    "where",
    "which",
    "why",
    "will",
    "with",
    "would",
    "you",
    "long",
    "last",
    "keep",
    "kept",
    "much",
    "there",
    "any",
}


def phrases(text: str) -> list[str]:
    quoted = re.findall(r"`([^`\n]{1,200})`", text)
    if quoted:
        return list(dict.fromkeys(q for q in quoted if q.strip()))
    words = [w.strip(".") for w in re.findall(r"[\w.]+", text.casefold())]
    terms = [w for w in words if 2 < len(w) <= 200 and w not in _STOP]
    return sorted(dict.fromkeys(terms), key=len, reverse=True)


class LocalPolicy:
    """Check conditional deadlines. For ordinary searches, quote a literal match.

    This is an executable baseline for the same loop used by ChatPolicy. It
    asks for a narrower phrase when the search turns up nothing.
    """

    def decide(self, messages: list[dict], steps: list[dict]) -> dict:
        question = next(m["text"] for m in reversed(messages) if m["role"] == "user")
        if deadline.request(messages) is not None:
            return {"tool": "deadline", "args": {}}
        terms = phrases(question)
        searched = {s["args"]["query"] for s in steps if s["tool"] == "search"}
        if steps and steps[-1]["tool"] == "read":
            read = steps[-1]["observation"]
            if "lines" in read:
                line = read["lines"][0]
                value = line["text"].strip()
                if len(steps) >= 2 and steps[-2]["tool"] == "search":
                    search = steps[-2]
                    query = search["args"]["query"]
                    if query.casefold() not in value.casefold():
                        # A long match can lie beyond the read tool's prefix.
                        # Use only a matching snippet; commit rechecks it on disk.
                        value = next(
                            (
                                m["text"].strip()
                                for m in search["observation"]["matches"]
                                if m["path"] == read["path"] and m["line"] == line["line"]
                            ),
                            "",
                        )
                if value:
                    cite = {"path": read["path"], "line": line["line"], "quote": value}
                    return {
                        "tool": "answer",
                        "args": {"text": value, "citations": [cite]},
                    }
        if steps and steps[-1]["tool"] == "search":
            matches = steps[-1]["observation"].get("matches", [])
            if matches:

                def score(hit: dict) -> int:
                    return sum(word.casefold() in hit["text"].casefold() for word in terms)

                match = max(matches, key=score)
                return {
                    "tool": "read",
                    "args": {
                        "path": match["path"],
                        "start": match["line"],
                        "end": match["line"] + 2,
                    },
                }
        # Leave room for a read and an answer under the default budget.
        for query in terms[:4]:
            if query not in searched:
                return {"tool": "search", "args": {"query": query}}
        return {
            "tool": "ask",
            "args": {"question": "Which symbol or phrase should I look up? Put it in backticks."},
        }
