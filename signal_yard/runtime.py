"""Coordinate workers without holding a database transaction during a model call."""

import math
import os
import time
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Protocol

from .local import LocalPolicy
from .model import ModelError, validate_action
from .store import Lease, Store
from .workspace import ToolError, Workspace


class Policy(Protocol):
    def decide(self, messages: list[dict], steps: list[dict]) -> dict:
        """Return one tool call, question or proposed answer."""


@dataclass(frozen=True)
class Result:
    thread: str
    rev: int
    token: int
    state: str
    steps: int


def _observed(steps: list[dict]) -> Iterator[tuple[str, int, str]]:
    for step in steps:
        data = step["observation"]
        if step["tool"] == "search":
            for item in data.get("matches", []):
                yield item["path"], item["line"], item["text"]
        if step["tool"] == "read":
            for item in data.get("lines", []):
                yield data["path"], item["line"], item["text"]


def _verify(citations: list[dict], steps: list[dict], workspace: Workspace) -> list[dict]:
    # A line must be present both in this revision's observations and on disk.
    # This checks provenance, not whether the prose follows from the quote.
    checked = []
    for item in citations:
        # A dot or a lone letter can match an unrelated line. This is a cheap
        # noise filter, not a judgement about the truth of an answer.
        if sum(char.isalnum() for char in item["quote"]) < 2:
            raise ToolError("Include the surrounding text. Quote at least two letters or digits.")
        if not any(
            item["path"] == path and item["line"] == number and item["quote"] in text
            for path, number, text in _observed(steps)
        ):
            raise ToolError("Quote a line returned by search or read in this revision.")
        checked.append(workspace.verify(item))
    return checked


@dataclass(frozen=True)
class _Pending:
    state: str
    text: str = ""
    data: dict | None = None


class Session:
    """One lease, driven by one worker. Only commit() may publish a prepared decision."""

    def __init__(self, harness: "Harness", lease: Lease):
        self.harness = harness
        self.lease = lease
        self.steps = deepcopy(lease.steps)
        self._pending: _Pending | None = None
        self.result: Result | None = None

    def prepare(self) -> None:
        """Compute outside the write lock. A reply or cancellation can still win."""
        if self._pending is not None or self.result is not None:
            raise RuntimeError("Session is finished or already has a pending decision")
        h = self.harness
        if not h.store.renew(self.lease, now=h.clock(), ttl=h.ttl):
            self._pending = _Pending("stale")
            return
        if len(self.steps) >= h.max_steps:
            self._pending = _Pending("failed", "Step limit reached.", {"reason": "step_limit"})
            return
        try:
            action = h.policy.decide(deepcopy(self.lease.messages), deepcopy(self.steps))
            validate_action(action)
        except ModelError as exc:
            self._pending = _Pending("failed", str(exc), {"reason": "model_error"})
            return
        tool, args = action["tool"], action["args"]
        if tool == "ask":
            self._pending = _Pending("waiting", args["question"])
        elif tool == "answer":
            self._pending = _Pending("done", args["text"], deepcopy(args))
        else:
            try:
                observation = h.workspace.run(tool, args)
            except ToolError as exc:
                observation = {"error": str(exc)}
            self._pending = _Pending(
                "checkpoint", data={"tool": tool, "args": args, "observation": observation}
            )

    def commit(self) -> str:
        """Return the recorded transition. A fenced worker can only report 'stale'."""
        pending = self._pending
        if pending is None:
            raise RuntimeError("Call prepare before commit")
        h, lease = self.harness, self.lease
        state, details = pending.state, pending.data or {}
        text = pending.text
        if state == "done":
            try:
                citations = _verify(details["citations"], self.steps, h.workspace)
                details = {"citations": citations}
                if h.quotes_only:
                    text = "\n".join(item["quote"] for item in citations)
                    details["mode"] = "quotes_only"
            except ToolError as exc:
                # Discard ungrounded prose. Let the next decision seek better evidence.
                state = "checkpoint"
                details = {"tool": "feedback", "args": {}, "observation": {"error": str(exc)}}
        if state == "checkpoint":
            if h.store.checkpoint(lease, details, now=h.clock()):
                self.steps.append(details)
            else:
                state = "stale"
        elif state != "stale" and not h.store.finish(
            lease, state, text, now=h.clock(), details=details
        ):
            state = "stale"
        self._pending = None
        if state != "checkpoint":
            self.result = Result(lease.thread, lease.rev, lease.token, state, len(self.steps))
        return state

    def step(self) -> str:
        self.prepare()
        return self.commit()

    def run(self) -> Result:
        while self.result is None:
            self.step()
        return self.result


class Harness:
    def __init__(
        self,
        store: Store,
        root: str | Path,
        *,
        policy: Policy | None = None,
        clock: Callable[[], float] = time.time,
        ttl: float = 60.0,
        max_steps: int = 8,
        max_attempts: int = 3,
        quotes_only: bool = False,
    ):
        if not math.isfinite(ttl) or ttl <= 0:
            raise ValueError("ttl must be positive and finite")
        if not 1 <= max_steps <= 64 or not 1 <= max_attempts <= 20:
            raise ValueError("Use 1–64 steps and 1–20 attempts")
        self.store = store
        self.workspace = Workspace(root)
        self.store.bind_workspace(os.path.normcase(str(self.workspace.root)))
        self.policy = LocalPolicy() if policy is None else policy
        self.clock = clock
        self.ttl = ttl
        self.max_steps = max_steps
        self.max_attempts = max_attempts
        self.quotes_only = quotes_only

    def _pull(self, worker: str) -> tuple[Session | None, list[Result]]:
        lease, expired = self.store.claim_batch(
            worker, now=self.clock(), ttl=self.ttl, max_attempts=self.max_attempts
        )
        return (Session(self, lease) if lease else None), [Result(**row) for row in expired]

    def claim(self, worker: str) -> Session | None:
        return self._pull(worker)[0]

    def drain(self, jobs: int = 2) -> list[Result]:
        """Work until there are no immediately claimable revisions. Waiting doesn't block."""
        if not 1 <= jobs <= 32:
            raise ValueError("Use 1–32 worker slots")

        def run_slot(index: int) -> list[Result]:
            results = []
            while True:
                session, expired = self._pull(f"w{index}")
                results.extend(expired)
                if session is None:
                    return results
                results.append(session.run())

        with ThreadPoolExecutor(max_workers=jobs, thread_name_prefix="yard") as pool:
            return [item for group in pool.map(run_slot, range(1, jobs + 1)) for item in group]

    def watch(
        self,
        stop: Event,
        *,
        jobs: int = 2,
        poll: float = 0.5,
        report: Callable[[Result], None] | None = None,
    ) -> None:
        """Run independent slots. Stop taking new work when the caller sets stop."""
        if not 1 <= jobs <= 32 or not math.isfinite(poll) or poll <= 0:
            raise ValueError("Use 1–32 slots and a positive poll interval")

        def serve_slot(index: int) -> None:
            while not stop.is_set():
                session, expired = self._pull(f"w{index}")
                if report is not None:
                    for item in expired:
                        report(item)
                if session is None:
                    stop.wait(poll)
                    continue
                result = session.run()
                if report is not None:
                    report(result)

        with ThreadPoolExecutor(max_workers=jobs, thread_name_prefix="yard") as pool:
            tasks = [pool.submit(serve_slot, i) for i in range(1, jobs + 1)]
            try:
                # A finite wait lets the Windows main thread notice Ctrl+C.
                while True:
                    done, pending = wait(tasks, timeout=0.25, return_when=FIRST_EXCEPTION)
                    for job in done:
                        job.result()
                    if not pending:
                        return
            finally:
                stop.set()
