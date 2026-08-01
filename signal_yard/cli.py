"""The CLI never posts to GitHub. Outbox rows are local delivery candidates."""

import argparse
import json
import os
import sqlite3
import sys
import threading
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .model import ChatPolicy
from .replay import SCENARIOS, replay
from .router import Router
from .runtime import Harness, Result
from .store import Store


def _worker_flags(cmd: argparse.ArgumentParser) -> None:
    cmd.add_argument("--root", required=True, help="trusted read-only text tree")
    cmd.add_argument("--api-key-env", help="optional environment variable name for this endpoint")
    cmd.add_argument(
        "--quotes-only",
        action="store_true",
        help="deliver verified quotes instead of model prose for completed answers",
    )
    cmd.add_argument("--model", help="opt in to model calls (requires --endpoint)")
    cmd.add_argument("--endpoint", help="full HTTPS or loopback Chat Completions URL")
    cmd.add_argument("--timeout", type=float, default=25, help="model socket timeout in seconds")
    cmd.add_argument(
        "--response-budget",
        type=float,
        help="connected HTTP budget in seconds (default 75%% of TTL, up to 3600)",
    )
    cmd.add_argument("--ttl", type=float, default=60, help="lease between renewals in seconds")
    cmd.add_argument("--steps", type=int, default=8, help="decision limit per revision")
    cmd.add_argument("--attempts", type=int, default=3, help="claim limit per revision")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="signal-yard", description=__doc__)
    p.add_argument("--db", type=Path, default=Path(".yard/inbox.sqlite"), help="local SQLite file")
    commands = p.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="run a reproducible interleaving in a temporary DB")
    demo.add_argument("--scenario", choices=SCENARIOS, default="redirect")
    demo.add_argument("--json", action="store_true", help="include audit rows and frame snapshots")
    ask = commands.add_parser("ask", help="one question in a temporary DB")
    ask.add_argument("text")
    _worker_flags(ask)
    for op, label in (
        ("open", "queue a new thread"),
        ("reply", "supersede the current revision in a thread"),
        ("cancel", "permanently close a thread"),
    ):
        cmd = commands.add_parser(op, help=label)
        cmd.add_argument("thread")
        if op != "cancel":
            cmd.add_argument("text")
        cmd.add_argument("--actor", default="local", help="local owner label")
        cmd.add_argument("--id", help="stable intake id for retries (otherwise random)")
    ingest = commands.add_parser("ingest", help="import one trusted GitHub issue_comment JSON file")
    ingest.add_argument("source", help="file path or '-' for stdin")
    ingest.add_argument("--repo", required=True, help="expected owner/repo")
    ingest.add_argument("--allow", required=True, action="append", help="one login, repeatable")
    work = commands.add_parser("work", help="process runnable revisions")
    _worker_flags(work)
    work.add_argument("--jobs", type=int, default=2)
    work.add_argument("--watch", action="store_true", help="also pick up future work until Ctrl+C")
    show = commands.add_parser("show", help="show one thread with its active checkpoints")
    show.add_argument("thread")
    commands.add_parser("threads", help="list thread heads")
    for name, help_text in (("events", "audit log"), ("outbox", "local replies and questions")):
        rows = commands.add_parser(name, help=help_text)
        rows.add_argument("--after", type=int, default=0, help="exclusive numeric cursor")
        rows.add_argument("--thread", help="filter to one thread")
    return p


def _print(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, allow_nan=False), flush=True)


def _run_demo(scenario: str, raw: bool) -> None:
    data = replay(scenario)
    if raw:
        _print(data)
        return
    for frame in data["frames"]:
        event = frame["event"]
        details = event["details"]
        worker = details.get("worker", "--")
        action = event["kind"]
        if action == "checkpoint":
            action += " " + details["tool"]
        if details.get("recovered"):
            action += " (resume)"
        print(
            f"{event['at']:>3.0f}s  {event['thread']:17}  rev {event['rev']}  "
            f"lease {event['token']}  {worker}  {action}"
        )
    print("\nOutbox")
    for row in data["outbox"]:
        print(f"{row['thread']}  {row['text']}")


def _harness(db: Store, opts: argparse.Namespace) -> Harness:
    if (opts.model is None) != (opts.endpoint is None):
        raise ValueError("Pass both --model and --endpoint, or omit both for local lookup")
    if opts.api_key_env is not None and opts.model is None:
        raise ValueError("--api-key-env requires --model and --endpoint")
    if opts.response_budget is not None:
        if opts.model is None:
            raise ValueError("--response-budget requires --model and --endpoint")
        if opts.response_budget >= opts.ttl:
            raise ValueError("Set --ttl higher than the response budget")
    policy = None
    if opts.model is not None:
        key = None
        if opts.api_key_env is not None:
            if not opts.api_key_env.isidentifier():
                raise ValueError("Expected a variable name for --api-key-env")
            key = os.getenv(opts.api_key_env)
            if not key:
                raise ValueError("No key found in the selected environment variable")
        if opts.timeout >= opts.ttl:
            raise ValueError("Set --ttl higher than the model socket timeout")
        policy = ChatPolicy(
            opts.endpoint,
            opts.model,
            api_key=key,
            timeout=opts.timeout,
            response_budget=(
                min(3600, 0.75 * opts.ttl) if opts.response_budget is None else opts.response_budget
            ),
        )
    return Harness(
        db,
        opts.root,
        policy=policy,
        ttl=opts.ttl,
        max_steps=opts.steps,
        max_attempts=opts.attempts,
        quotes_only=opts.quotes_only,
    )


def _comment(path: str) -> dict:
    limit = 1024 * 1024
    if path == "-":
        data = sys.stdin.buffer.read(limit + 1)
    else:
        with Path(path).open("rb") as file:
            data = file.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Comment record exceeds 1 MiB")
    try:
        return json.loads(data.decode("utf8"))
    except (RecursionError, ValueError):
        raise ValueError("Expected one UTF-8 JSON record") from None


def execute(opts: argparse.Namespace) -> int:
    op = opts.command
    if op == "demo":
        _run_demo(opts.scenario, opts.json)
        return 0
    if op == "ask":
        with TemporaryDirectory(prefix="signal-yard-") as folder:
            db = Store(Path(folder) / "once.sqlite")
            h = _harness(db, opts)
            Router(db).submit("open", "once", opts.text, actor="local", event_id="1")
            h.drain(jobs=1)
            messages = db.outbox()
            if not messages:
                raise ValueError("No reply committed. Check timeout and lease settings.")
            _print(messages[-1])
            return int(messages[-1]["state"] == "failed")

    if op == "work" and not 1 <= opts.jobs <= 32:
        raise ValueError("Use 1–32 worker slots")
    db = Store(opts.db)
    router = Router(db)
    if op in {"open", "reply", "cancel"}:
        event_id = opts.id if opts.id is not None else uuid4().hex
        receipt = router.submit(
            op, opts.thread, getattr(opts, "text", ""), actor=opts.actor, event_id=event_id
        )
        _print({"id": event_id, **receipt})
    elif op == "ingest":
        result = router.issue_comment(_comment(opts.source), repo=opts.repo, allow=opts.allow)
        _print(result if result else {"ignored": True})
    elif op == "work":
        harness = _harness(db, opts)
        if opts.watch:
            lock = threading.Lock()

            def report(result: Result) -> None:
                with lock:
                    _print(asdict(result))

            harness.watch(threading.Event(), jobs=opts.jobs, report=report)
        else:
            results = harness.drain(jobs=opts.jobs)
            _print([asdict(result) for result in results])
            return int(any(result.state == "failed" for result in results))
    elif op == "show":
        row = db.snapshot(opts.thread)
        if row is None:
            raise ValueError("Unknown thread")
        _print(row)
    elif op == "threads":
        _print(db.threads())
    else:
        rows, key = (db.events(), "seq") if op == "events" else (db.outbox(), "id")
        _print(
            [
                row
                for row in rows
                if row[key] > opts.after and (not opts.thread or row["thread"] == opts.thread)
            ]
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        return execute(parser().parse_args(argv))
    except KeyboardInterrupt:
        return 130
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"signal-yard: {exc}", file=sys.stderr)
        return 2
