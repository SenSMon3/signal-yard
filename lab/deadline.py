"""Put conflicting copies of the rule in a throwaway checkout and ask the real worker."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from signal_yard.replay import FIXTURE
from signal_yard.router import Router
from signal_yard.runtime import Harness
from signal_yard.store import Store

LEGACY = """from datetime import timedelta

RETENTION = timedelta(days=30)
PUBLIC = timedelta(hours=4)


def expiry(uploaded, issued):
    return min(issued + PUBLIC, uploaded + RETENTION)
"""
SCOPES = ("single", "conflict", "exports", "legacy")


def experiment(hours: int, scope: str, lang: str = "en") -> dict:
    question = (
        f"文件还剩 {hours} 小时，分享链接能用多久？"
        if lang == "zh"
        else f"When does a link expire if the file has only {hours} hours left?"
    )
    with TemporaryDirectory(prefix="yard-deadline-") as tmp:
        root = Path(tmp) / "checkout"
        root.mkdir()
        (root / "exports.py").write_bytes((FIXTURE / "exports.py").read_bytes())
        if scope != "single":
            (root / "legacy.py").write_text(LEGACY, encoding="utf8")

        def clock():
            return 0.0

        store = Store(Path(tmp) / "yard.db")
        router = Router(store, clock=clock)
        harness = Harness(store, root, clock=clock)
        router.submit("open", "expiry", question, actor="reader", event_id="1")
        harness.drain(1)
        if scope in {"exports", "legacy"}:
            router.submit("reply", "expiry", f"`{scope}.py`", actor="reader", event_id="2")
            harness.drain(1)
        return {"events": store.events(), "outbox": store.outbox()}


def recorded_rules() -> dict:
    """The browser reuses verified bounds and event order as the user moves the slider."""
    rules, traces = {}, {}
    for scope in SCOPES:
        run = experiment(6, scope)
        traces[scope] = [[e["rev"], e["kind"], e["details"].get("tool", "")] for e in run["events"]]
        message = run["outbox"][-1]
        if scope == "conflict":
            if message["state"] != "waiting":
                raise ValueError("Expected a question about the conflicting policies")
        elif scope in {"exports", "legacy"}:
            details = message["details"]
            rules[scope] = {
                "citations": details["citations"],
                "cap": details["deadline"]["link_ttl"] // 3600,
            }
    return {"rules": rules, "traces": traces}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hours", type=int, default=6)
    parser.add_argument("--scope", choices=SCOPES, default="single")
    parser.add_argument("--lang", choices=("en", "zh"), default="en")
    print(json.dumps(experiment(**vars(parser.parse_args())), ensure_ascii=False, indent=2))
