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
from .skills import SkillCatalog
from .store import Store


def _worker_flags(cmd: argparse.ArgumentParser) -> None:
    cmd.add_argument("--skill", help="attach this bundled skill to the model's request")
    cmd.add_argument("--skill-revision", help="require this exact SKILL.md digest")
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
    skills = commands.add_parser("skills", help="list bundled guidance or read one named skill")
    skills.add_argument("name", nargs="?")
    route = commands.add_parser("route", help="recommend one skill locally, without executing it")
    route.add_argument("text")
    route.add_argument("--endpoint", required=True, help="loopback Chat Completions endpoint")
    route.add_argument("--model", required=True)
    route.add_argument("--memory", type=Path, required=True, help="separate local skill cache")
    route.add_argument("--scope", required=True, help="trusted workspace and account namespace")
    route.add_argument("--timeout", type=float, default=20)
    drill = commands.add_parser(
        "drill", help="replay a rate limit with a loopback model and SQLite"
    )
    drill.add_argument("--budget", type=int, default=12, help="seconds from first claim")
    drill.add_argument("--after", type=int, default=8, help="provider Retry-After, in seconds")
    drill.add_argument("--status", type=int, choices=[429, 503, 401], default=429)
    drill.add_argument(
        "--event", choices=["restart", "cancel", "late", "repeat"], default="restart"
    )
    drill.add_argument("--json", action="store_true")
    export = drill.add_mutually_exclusive_group()
    export.add_argument("--trace-json", type=Path, help="write numeric spans to a new JSON file")
    export.add_argument("--otlp", type=Path, help="write a new binary OTLP file (trace extra)")
    drill.add_argument("--lang", choices=("en", "zh"), default="en")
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
    work.add_argument(
        "--retry-window",
        type=float,
        help="opt in to replay-safe model retries within this many seconds of first claim",
    )
    work.add_argument("--max-retries", type=int, help="extra tries within that window (default 2)")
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
    encoding = (getattr(sys.stdout, "encoding", None) or "").lower()
    escaped = encoding not in {"utf-8", "utf8"}
    print(json.dumps(data, ensure_ascii=escaped, allow_nan=False), flush=True)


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
    if opts.skill_revision is not None and opts.skill is None:
        raise ValueError("--skill-revision requires --skill")
    if opts.skill is not None and opts.model is None:
        raise ValueError("--skill requires --model and --endpoint")
    window = getattr(opts, "retry_window", None)
    if window is not None and opts.model is None:
        raise ValueError("--retry-window requires a replay-safe model endpoint")
    retries = getattr(opts, "max_retries", None)
    if window is None and retries is not None:
        raise ValueError("--max-retries requires --retry-window")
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
            skill=(
                SkillCatalog.bundled().activate(opts.skill, revision=opts.skill_revision)
                if opts.skill is not None
                else None
            ),
            honor_retry_after=window is not None,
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
        retry_window=window,
        max_retries=2 if retries is None else retries,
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
    if op == "skills":
        catalog = SkillCatalog.bundled()
        if opts.name is None:
            _print([asdict(item) for item in catalog.list()])
        else:
            _print(asdict(catalog.activate(opts.name)))
        return 0
    if op == "route":
        from .guidance import select_active
        from .memory import Memory

        selected = select_active(
            opts.text,
            SkillCatalog.bundled(),
            endpoint=opts.endpoint,
            model=opts.model,
            memory=Memory(opts.memory),
            scope=opts.scope,
            timeout=opts.timeout,
        )
        if selected is None:
            _print({"skill": None})
            return 1
        _print(
            {
                "skill": selected.skill.name,
                "revision": selected.skill.revision,
                "cached": selected.cached,
            }
        )
        return 0
    if op == "drill":
        from .drill import describe, run
        from .tracing import Trace

        target = opts.trace_json or opts.otlp
        if target is not None and target.exists():
            raise ValueError("Choose a new trace file")
        trace = Trace() if target is not None else None
        result = run(opts.budget, opts.after, opts.status, opts.event, lang=opts.lang, trace=trace)
        if target is not None:
            if opts.otlp:
                try:
                    payload = trace.otlp()
                except ImportError:
                    raise ValueError("Install signal-yard[trace] for --otlp") from None
            else:
                payload = (json.dumps(trace.snapshot(), indent=2) + "\n").encode("ascii")
            with target.open("xb") as stream:
                stream.write(payload)
        if opts.json:
            _print(result)
        else:
            print(describe(result, opts.lang))
        return 0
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
        retry = db.retry_status(opts.thread, row["rev"])
        if retry is not None:
            row["retry"] = retry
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
