"""Check, reproduce or record the two-order return-label experiment."""

import argparse
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from signal_yard.tracing import Trace

from .dispatch_check import check_route, matrix, verify
from .dispatch_flow import run_case

ROOT = Path(__file__).resolve().parents[1]
RECORD = ROOT / "docs" / "dispatch" / "orders.json"


def _compact(rows):
    # Publish timings relative to this order only. Leave IDs and the wall clock local.
    if not rows or any(not r["ok"] for r in rows):
        raise ValueError("Incomplete trace")
    start = rows[0]["start_ns"]
    ids = {row["id"]: i for i, row in enumerate(rows)}
    ids[rows[0]["parent"]] = -1
    return [
        [
            r["name"],
            ids[r["parent"]],
            (r["start_ns"] - start) // 1000,
            (r["end_ns"] - start) // 1000,
        ]
        for r in rows
    ]


def rebuild(route, trace, *, plugin=None):
    check_route(route)
    cases = []
    for days, change, mode in matrix():
        offset = trace.checkpoint()
        suggestion = next(item for item in route["decisions"] if item["age_days"] == days)
        with trace.span("dispatch.run", age_days=days):
            case = run_case(days, change, mode, suggestion, trace, plugin=plugin)
        view = trace.snapshot(since=offset)
        if view["dropped"]:
            raise ValueError("Increase the trace capacity to record all cases")
        case["spans"] = _compact(view["spans"])
        cases.append(case)
    recording = {
        "format": "yard.dispatch/1",
        "model": "scripted",
        "wasm": plugin is not None,
        "route": route,
        "cases": cases,
    }
    verify(recording)
    return recording


def encode(capture: dict) -> bytes:
    # Keep each branch on one line so diffs do not bury the actual source changes.
    verify(capture)
    header = {k: v for k, v in capture.items() if k != "cases"}
    rows = ",\n".join(json.dumps(case, separators=(",", ":")) for case in capture["cases"])
    return (json.dumps(header)[:-1] + ', "cases": [\n' + rows + "\n]}\n").encode()


def _write(path, data):
    tmp = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(data)
        tmp.replace(path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _pairs(items):
    d = dict(items)
    if len(d) != len(items):
        raise ValueError("Duplicate JSON key")
    return d


def read(path):
    with path.open("rb") as stream:
        data = stream.read(256 * 1024 + 1)
    if len(data) > 256 * 1024:
        raise ValueError("Recording exceeds 256 KiB")
    result = json.loads(data.decode("utf8"), object_pairs_hook=_pairs)
    verify(result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    command = parser.add_mutually_exclusive_group()
    command.add_argument("--live", metavar="DIR", type=Path, help="Trusted queue parent directory")
    command.add_argument(
        "--rebuild", action="store_true", help="Reuse only the two recorded intents"
    )
    command.add_argument("--check", type=Path, help="Validate a different capture")
    parser.add_argument("--write", type=Path, help="Save a verified recording")
    parser.add_argument("--otlp", type=Path, help="Write a local binary ExportTraceServiceRequest")
    parser.add_argument("--wasm", action="store_true", help="Cross-check the merchant policy")
    args = parser.parse_args(argv)
    try:
        if args.live is not None or args.rebuild:
            if args.write and args.otlp and args.write.resolve() == args.otlp.resolve():
                parser.error("Choose different files for traces and recordings")
            trace = Trace()
            with trace.span("dispatch.experiment"):
                if args.live is not None:
                    from .dispatch_infra import run_infra

                    with trace.span("inference.route") as fields:
                        route = run_infra(args.live)
                        fields.update(jobs=route["jobs"], calls=route["provider_calls"])
                else:
                    route = read(RECORD)["route"]
                plugin = None
                if args.wasm:
                    import wasmtime

                    plugin = bytes(
                        wasmtime.wat2wasm((ROOT / "examples/return-window.wat").read_bytes())
                    )
                capture = rebuild(route, trace, plugin=plugin)
            if args.otlp:
                _write(args.otlp, trace.otlp())
            if args.write:
                _write(args.write, encode(capture))
            print("Ran the harness with", "live services." if args.live else "recorded intents.")
        else:
            if args.write or args.otlp or args.wasm:
                parser.error("Use --live or --rebuild to generate new results")
            capture = read(args.check or RECORD)
            print("Verified the recording offline.")
        n = len(capture["cases"])
        print(f"{n} cases checked. No duplicate labels.")
    except (OSError, ValueError, ImportError, RuntimeError, RecursionError) as exc:
        parser.error(str(exc) or "The dispatch experiment failed")


if __name__ == "__main__":
    main()
