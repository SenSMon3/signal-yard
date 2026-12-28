"""Coordinate workers without holding a database transaction during a model call."""

import json
import math
import os
import time
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from copy import deepcopy
from dataclasses import dataclass
from inspect import getattr_static
from pathlib import Path
from threading import Event
from types import MappingProxyType
from typing import Protocol

from . import deadline
from .local import LocalPolicy
from .model import ModelError, validate_action
from .store import Lease, RetryLater, Store, validate_retry_policy
from .tracing import Trace
from .workspace import ToolError, Workspace, validate_citation

_RESERVED = {
    "ask",
    "answer",
    "read",
    "list",
    "search",
    "feedback",
    "citations",
    "text",
    "mode",
    "model",
    "confirmation",
}


class Policy(Protocol):
    def decide(self, messages: list[dict], steps: list[dict]) -> dict:
        """Return one tool call, question or proposed answer."""


class EvidenceTool(Protocol):
    """A trusted, read-only check with a resumable observation and a terminal decision."""

    def inspect(self, workspace: Workspace, messages: list[dict]) -> dict:
        """Return repeatable JSON data, including citations for any proposed answer."""

    def resolve(self, messages: list[dict], observation: dict) -> tuple[dict, dict]:
        """Return an ask/answer action and audit metadata. No new reads here."""


def _facts(data: dict) -> dict:
    # Enforce the same shape before and after a SQLite round trip.
    try:
        encoded = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf8")
        if isinstance(data, dict) and len(encoded) <= 128 * 1024:
            return json.loads(encoded)
    except (ValueError, TypeError, RecursionError):
        pass
    raise ModelError("Evidence tools must return JSON objects of at most 128 KiB")


@dataclass(frozen=True)
class Confirmation:
    """A host-supplied scope and the question displayed to the thread owner."""

    subject: str
    question: str

    def __post_init__(self) -> None:
        for value, limit in ((self.subject, 240), (self.question, 1024)):
            if (
                type(value) is not str
                or not value.strip()
                or len(value) > limit
                or not value.isprintable()
            ):
                raise ValueError("Expected a short, printable subject and question")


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
        if step.get("evidence"):
            for item in data.get("citations", []):
                yield item["path"], item["line"], item["quote"]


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


class _EvidenceFailure(Exception):
    """Plugin exceptions can include customer text or paths. Keep them out of SQLite."""

    message = "Evidence check failed. Review the configured tool."
    reason = "evidence_error"


class Session:
    """One lease, driven by one worker. Only commit() may publish a prepared decision."""

    def __init__(self, harness: "Harness", lease: Lease, *, policy: Policy | None = None):
        self.harness = harness
        self.lease = lease
        self._policy = harness.policy if policy is None else policy
        self.steps = deepcopy(lease.steps)
        self._pending: _Pending | None = None
        self.result: Result | None = None

    def _dialogue(self) -> list[dict]:
        # Button events belong to the audit history. The question for the model
        # and the evidence tool is still the buyer's last actual message.
        return deepcopy(
            [
                m
                for m in self.lease.messages
                if not (m["role"] == "user" and "confirmed" in m.get("details", {}))
                and not (
                    m["role"] == "assistant"
                    and m.get("state") == "waiting"
                    and "confirmation" in m.get("details", {})
                )
            ]
        )

    def _needs_confirmation(self, name: str) -> bool:
        prompt = self.harness.confirmations.get(name)
        if prompt is None:
            if self.lease.deadline is not None and not self.harness.store.is_current(
                self.lease, now=self.harness.clock
            ):
                self._pending = _Pending("stale")
                return True
            return False
        request = {"tool": name, "subject": prompt.subject, "question": prompt.question}
        latest = self.lease.messages[-1]
        if (
            latest["role"] == "user"
            and latest["rev"] == self.lease.rev
            and latest["details"] == {"confirmed": request, "requested_rev": self.lease.rev - 1}
        ):
            if self.harness.store.is_current(self.lease, now=self.harness.clock):
                return False
            self._pending = _Pending("stale")
            return True
        self._pending = _Pending("waiting", prompt.question, {"confirmation": request})
        return True

    def _inspect(self, name: str) -> dict:
        tool = self.harness.evidence_tools[name]
        try:
            data = _facts(tool.inspect(self.harness.workspace, self._dialogue()))
            citations = data.get("citations", [])
            if not isinstance(citations, list):
                raise ToolError("Expected a list of citations in the tool observation")
            for item in citations:
                validate_citation(item)
            return data
        except RetryLater:
            raise
        except Exception:  # noqa: BLE001 - a reader error may include paths or buyer data
            raise _EvidenceFailure from None

    def _resolve(self, step: dict) -> tuple[dict, dict]:
        tool = self.harness.evidence_tools[step["tool"]]
        try:
            action, proof = tool.resolve(self._dialogue(), deepcopy(step["observation"]))
            action = _facts(action)
            validate_action(action)
            if action["tool"] not in {"ask", "answer"}:
                raise ModelError("An evidence tool must answer or ask for clarification")
            return action, _facts(proof)
        except Exception:  # noqa: BLE001 - redact third-party resolver errors before delivery
            raise _EvidenceFailure from None

    def prepare(self) -> None:
        """Compute outside the write lock. A reply or cancellation can still win."""
        if self._pending is not None or self.result is not None:
            raise RuntimeError("Session is finished or already has a pending decision")
        h = self.harness
        if not h.store.renew(self.lease, now=h.clock, ttl=h.ttl):
            self._pending = _Pending("stale")
            return
        if len(self.steps) >= h.max_steps:
            self._pending = _Pending("failed", "Step limit reached.", {"reason": "step_limit"})
            return
        try:
            metadata = {}
            step = self.steps[-1] if self.steps else {}
            if step.get("evidence"):
                name = step["tool"]
                if name not in h.evidence_tools:
                    raise ModelError("This worker lacks the checkpointed evidence tool")
                if self._needs_confirmation(name):
                    return
                action, metadata[name] = self._resolve(step)
            elif step.get("retry") or self.lease.retry_tool:
                # A new observation is required. A model must not be able to
                # republish the discarded conclusion from its old evidence.
                name = step.get("retry") or self.lease.retry_tool
                if name not in h.evidence_tools:
                    raise ModelError("This worker lacks the checkpointed evidence tool")
                action = {"tool": name, "args": {}}
            else:
                action = self._policy.decide(self._dialogue(), deepcopy(self.steps))
                validate_action(action, evidence_tools=h.evidence_tools)
        except RetryLater as exc:
            self._pending = _Pending(
                "deferred", data={"tool": "model", "phase": "decide", "delay": exc.delay}
            )
            return
        except _EvidenceFailure as exc:
            self._pending = _Pending("failed", exc.message, {"reason": exc.reason})
            return
        except ModelError as exc:
            self._pending = _Pending("failed", str(exc), {"reason": "model_error"})
            return
        tool, args = action["tool"], action["args"]
        if tool == "ask":
            self._pending = _Pending("waiting", args["question"], metadata)
        elif tool == "answer":
            self._pending = _Pending("done", args["text"], {**deepcopy(args), **metadata})
        else:
            checkpoint = {"tool": tool, "args": args}
            if tool in h.evidence_tools:
                if self._needs_confirmation(tool):
                    return
                checkpoint["evidence"] = True
            try:
                observation = (
                    self._inspect(tool)
                    if checkpoint.get("evidence")
                    else h.workspace.run(tool, args)
                )
            except RetryLater as exc:
                self._pending = _Pending(
                    "deferred", data={"tool": tool, "phase": "inspect", "delay": exc.delay}
                )
                return
            except ToolError as exc:
                observation = {"error": str(exc)}
            except _EvidenceFailure as exc:
                self._pending = _Pending("failed", exc.message, {"reason": exc.reason})
                return
            self._pending = _Pending("checkpoint", data={**checkpoint, "observation": observation})

    def commit(self) -> str:
        """Return the recorded transition. A fenced worker can only report 'stale'."""
        pending = self._pending
        if pending is None:
            raise RuntimeError("Call prepare before commit")
        h, lease = self.harness, self.lease
        state, details = pending.state, pending.data or {}
        text = pending.text
        step = self.steps[-1] if self.steps else {}
        if (
            state == "done"
            and step.get("evidence")
            and (step["tool"] in h.confirmations or lease.deadline is not None)
            and not h.store.is_current(lease, now=h.clock)
        ):
            state = "stale"
        if state == "done":
            try:
                observed = [step] if step.get("evidence") else self.steps
                citations = _verify(details["citations"], observed, h.workspace)
                if step.get("evidence"):
                    # New competing rules can invalidate a conclusion without
                    # changing a single character of any cited line.
                    if (
                        step["tool"] in h.confirmations or lease.deadline is not None
                    ) and not h.store.is_current(lease, now=h.clock):
                        state = "stale"
                    elif self._inspect(step["tool"]) != step["observation"]:
                        raise ToolError("Evidence changed. Run the check again.")
                details = {**details, "citations": citations}
                details.pop("text")
                if h.quotes_only:
                    text = "\n".join(item["quote"] for item in citations)
                    details["mode"] = "quotes_only"
            except RetryLater as exc:
                state = "deferred"
                details = {"tool": step["tool"], "phase": "verify", "delay": exc.delay}
            except _EvidenceFailure as exc:
                state, text, details = "failed", exc.message, {"reason": exc.reason}
            except ToolError as exc:
                # Discard ungrounded prose. Let the next decision seek better evidence.
                state = "checkpoint"
                details = {"tool": "feedback", "args": {}, "observation": {"error": str(exc)}}
                if step.get("evidence"):
                    details["retry"] = step["tool"]
        if state == "deferred":
            state = h.store.defer(lease, now=h.clock, **details)
        elif state == "checkpoint":
            if h.store.checkpoint(lease, details, now=h.clock):
                self.steps.append(details)
            else:
                state = "stale"
        elif state != "stale" and not h.store.finish(
            lease, state, text, now=h.clock, details=details
        ):
            state = "stale"
        if state == "stale" and lease.deadline is not None and h.store.expire(lease, now=h.clock):
            state = "failed"
        self._pending = None
        if state != "checkpoint":
            self.result = Result(lease.thread, lease.rev, lease.token, state, len(self.steps))
        return state

    def step(self) -> str:
        trace = self.harness.trace
        if trace is None:
            self.prepare()
            return self.commit()
        with trace.span("agent.step", rev=self.lease.rev, steps=len(self.steps)):
            with trace.span("agent.decide"):
                self.prepare()
            with trace.span("agent.commit") as fields:
                state = self.commit()
                fields[state] = True
                return state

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
        evidence_tools: Mapping[str, EvidenceTool] | None = None,
        confirmations: Mapping[str, Confirmation] | None = None,
        clock: Callable[[], float] = time.time,
        ttl: float = 60.0,
        max_steps: int = 8,
        max_attempts: int = 3,
        retry_window: float | None = None,
        max_retries: int = 2,
        quotes_only: bool = False,
        trace: Trace | None = None,
    ):
        if not math.isfinite(ttl) or ttl <= 0:
            raise ValueError("ttl must be positive and finite")
        if not 1 <= max_steps <= 64 or not 1 <= max_attempts <= 20:
            raise ValueError("Use 1–64 steps and 1–20 attempts")
        validate_retry_policy(retry_window, max_retries)
        tools: dict[str, EvidenceTool] = {"deadline": deadline}
        for name, tool in (evidence_tools or {}).items():
            if (
                not isinstance(name, str)
                or not name.isascii()
                or not name.isidentifier()
                or name in tools
                or name in _RESERVED
                or not callable(getattr(tool, "inspect", None))
                or not callable(getattr(tool, "resolve", None))
            ):
                raise ValueError(
                    "Expected a distinct name and an evidence tool with inspect and resolve"
                )
            tools[name] = tool
        prompts = dict(confirmations or {})
        if any(
            name not in tools or not isinstance(item, Confirmation)
            for name, item in prompts.items()
        ):
            raise ValueError("Each confirmation must name a registered evidence tool")
        self.confirmations = MappingProxyType(prompts)
        self.evidence_tools = MappingProxyType(tools)
        self.store = store
        self.workspace = Workspace(root)
        self.store.bind_workspace(
            os.path.normcase(str(self.workspace.root)), confirmation_tools=tuple(self.confirmations)
        )
        self.policy = LocalPolicy() if policy is None else policy
        self.clock = clock
        self.ttl = ttl
        self.max_steps = max_steps
        self.max_attempts = max_attempts
        self.retry_window = retry_window
        self.max_retries = max_retries
        self.quotes_only = quotes_only
        self.trace = trace

    def _pull(
        self, worker: str, only_thread: str | None = None
    ) -> tuple[Session | None, list[Result]]:
        # A dynamic __getattr__ is not a declaration of a binding. Capture the
        # policy once so replacing harness.policy cannot retarget an active turn.
        policy = self.policy
        binding_id = None
        if getattr_static(policy, "binding_id", None) is not None:
            binding_id = getattr(policy, "binding_id", None)
        lease, expired = self.store.claim_batch(
            worker,
            now=self.clock,
            ttl=self.ttl,
            max_attempts=self.max_attempts,
            retry_window=self.retry_window,
            max_retries=self.max_retries,
            binding_id=binding_id,
            confirmation_tools=tuple(self.confirmations),
            only_thread=only_thread,
        )
        session = Session(self, lease, policy=policy) if lease else None
        return session, [Result(**row) for row in expired]

    def claim(self, worker: str, *, only_thread: str | None = None) -> Session | None:
        """Use only_thread when another system already leased a specific request."""
        return self._pull(worker, only_thread)[0]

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
