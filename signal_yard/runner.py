"""Run trusted read-only tools on a bounded snapshot supplied by the host."""

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from . import _worker
from .workspace import MAX_LINE_CHARS, MAX_QUERY, bounded_text, validate_citation, validate_tool

_TOOLS = frozenset({"lookup", "eligibility"})
_CHILD = Path(_worker.__file__).resolve()
_MAX_BYTES = 128 * 1024
_MAX_FILES = 16
_MAX_LINES = 4096
# A legal query can take four UTF-8 bytes per character, plus the JSON envelope.
_DOCUMENT_WIRE_LIMIT = _worker.MAX_REQUEST - (4 * MAX_QUERY + 256)


class RunnerError(ValueError):
    """Only fixed reason codes cross the tool boundary."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _arguments(tool: str, args: dict) -> dict:
    if type(args) is not dict or not 1 <= len(args) <= 2:
        raise RunnerError("invalid")
    args = args.copy()
    if any(type(k) is not str for k in args):
        raise RunnerError("invalid")
    if tool == "eligibility":
        age = args.get("age_days")
        if len(args) != 1 or type(age) is not int or not 0 <= age <= 100_000:
            raise RunnerError("invalid")
    else:
        if args.keys() - {"query", "limit"} or type(args.get("query")) is not str:
            raise RunnerError("invalid")
        validate_tool("search", {"query": args["query"]})
        limit = args.get("limit", 5)
        if type(limit) is not int or not 1 <= limit <= 10:
            raise RunnerError("invalid")
    return args


def _snapshot(documents: dict) -> dict[str, str]:
    if type(documents) is not dict:
        raise RunnerError("invalid")
    if len(documents) > _MAX_FILES:
        raise RunnerError("limit")
    files = {}
    names = set()
    size = lines = 0
    for path, text in documents.copy().items():
        if type(path) is not str or type(text) is not str:
            raise RunnerError("invalid")
        validate_tool("read", {"path": path, "start": 1, "end": 1})
        name = path.casefold()
        if not name.endswith((".md", ".txt")) or name in names:
            raise RunnerError("invalid")
        names.add(name)
        if len(text) > _MAX_BYTES:
            raise RunnerError("limit")
        size += len(text.encode("utf-8"))
        if size > _MAX_BYTES:
            raise RunnerError("limit")
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        lines += text.count("\n") + 1
        if lines > _MAX_LINES or any(len(line) > MAX_LINE_CHARS for line in text.split("\n")):
            raise RunnerError("limit")
        if not bounded_text(text, _MAX_BYTES) and text.strip(" \t\r\n"):
            raise RunnerError("invalid")
        files[path] = text
    # A snapshot accepted at startup must also fit after JSON escapes and arguments.
    encoded = json.dumps(files, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > _DOCUMENT_WIRE_LIMIT:
        raise RunnerError("limit")
    return files


def snapshot(documents: dict[str, str]) -> dict[str, str]:
    """Check host-supplied names and bounds, returning a copy with LF line endings."""
    try:
        return _snapshot(documents)
    except RunnerError:
        raise
    except ValueError:
        pass
    raise RunnerError("invalid")


def _exchange(payload: bytes, timeout: float) -> bytes:
    # Windows pipe writes can block before communicate(timeout=...) starts waiting.
    # Keep the deadline on a separate thread from both blocking pipe operations.
    env = {"SystemRoot": os.environ["SystemRoot"]} if os.name == "nt" else {}
    end = time.monotonic() + timeout
    with subprocess.Popen(
        [sys.executable, "-I", "-S", "-B", str(_CHILD)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=_CHILD.parent,
        env=env,
        close_fds=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as child:
        output = []

        def transfer():
            try:
                with child.stdin:
                    child.stdin.write(payload)
                output.append(child.stdout.read(_worker.MAX_REPLY + 1))
            except OSError:
                pass  # A short write or broken pipe means there is no valid reply.

        pipe = threading.Thread(target=transfer, name="yard-tool-io")
        try:
            pipe.start()
            pipe.join(max(0, end - time.monotonic()))
            if pipe.is_alive() or time.monotonic() >= end:
                raise RunnerError("timeout")
            if not output:
                raise RunnerError("worker")
            if len(output[0]) > _worker.MAX_REPLY:
                raise RunnerError("limit")
            if child.wait(timeout=max(0, end - time.monotonic())):
                raise RunnerError("worker")
            return output[0]
        finally:
            if child.poll() is None:
                child.kill()
            if pipe.is_alive():
                pipe.join()


def _reply(raw: bytes, tool: str, args: dict, files: dict[str, str]) -> dict:
    result = json.loads(raw)
    if type(result) is not dict:
        raise RunnerError("worker")
    if result.keys() == {"error"}:
        code = result["error"]
        if code in ("limit", "missing_rule", "ambiguous_rule", "denied"):
            raise RunnerError(code)
        raise RunnerError("worker")
    hits = result.get("citations")
    if type(hits) is not list or len(hits) > args.get("limit", 5):
        raise RunnerError("worker")
    for hit in hits:
        validate_citation(hit)
        if files[hit["path"]].split("\n")[hit["line"] - 1] != hit["quote"]:
            raise RunnerError("worker")
    if tool == "lookup":
        if (
            set(result) != {"citations", "truncated"}
            or type(result["truncated"]) is not bool
            or any(args["query"].casefold() not in h["quote"].casefold() for h in hits)
        ):
            raise RunnerError("worker")
    else:
        days = result.get("window_days")
        if (
            set(result) != {"citations", "window_days", "eligible"}
            or len(hits) != 1
            or type(days) is not int
            or not 1 <= days <= 9999
            or hits[0]["quote"] != f"Returns accepted within {days} days of delivery."
            or result["eligible"] is not (args["age_days"] <= days)
        ):
            raise RunnerError("worker")
    return result


@dataclass(frozen=True, slots=True, kw_only=True)
class Runner:
    """An explicit allowlist. Neither arguments nor documents are executable."""

    allowed: Collection[str]
    timeout: float = 3.0

    def __post_init__(self):
        if (
            type(self.allowed) not in (set, frozenset, list, tuple)
            or any(type(name) is not str or name not in _TOOLS for name in self.allowed)
            or type(self.timeout) not in (int, float)
            or not 0 < self.timeout <= 60
        ):
            raise RunnerError("invalid")
        object.__setattr__(self, "allowed", frozenset(self.allowed))

    def run(self, tool: str, args: dict, *, documents: dict[str, str]) -> dict:
        """Run one permitted operation in a fresh interpreter, without consulting a tree."""
        if type(tool) is not str or tool not in self.allowed:
            raise RunnerError("denied")
        reason = "invalid"
        try:
            args = _arguments(tool, args)
            files = snapshot(documents)
            request = {"tool": tool, "args": args, "documents": files}
            payload = json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if len(payload) > _worker.MAX_REQUEST:
                raise RunnerError("limit")
            reason = "worker"
            return _reply(_exchange(payload, self.timeout), tool, args, files)
        except RunnerError:
            raise
        except subprocess.TimeoutExpired:
            reason = "timeout"
        except (OSError, ValueError, KeyError, IndexError, RuntimeError):
            pass
        # Attach no parser exception. Its .doc or .object may contain a whole message.
        raise RunnerError(reason)
