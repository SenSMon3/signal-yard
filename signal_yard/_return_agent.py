"""One externally leased return maps to a scoped, replayable Signal Yard turn."""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from ._return_intake import REASONS, Classifier, Intake, propose
from .returns import CheckPolicy
from .runner import Runner
from .runtime import Harness
from .store import Store
from .workspace import Workspace, bounded_text

_VERSION = "aftercare/v1"
_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def valid_lease(job: object) -> bool:
    return isinstance(job, dict) and all(
        isinstance(job.get(k), str) and _ID.fullmatch(job[k]) for k in ("id", "lease")
    )


def _fingerprint(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def _validate(job: dict) -> None:
    if (
        not valid_lease(job)
        or not isinstance(job.get("caseId"), str)
        or not _ID.fullmatch(job["caseId"])
        or not isinstance(job.get("orderId"), str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", job["orderId"])
        or not bounded_text(job.get("item"), 160)
        or type(job.get("ageDays")) is not int
        or not 0 <= job["ageDays"] <= 100_000
        or type(job.get("attempt")) is not int
        or not 1 <= job["attempt"] <= 3
        or type(job.get("returnable")) is not bool
        or job.get("lang") not in ("en", "zh")
        or not isinstance(job.get("reason"), str)
        or job["reason"] not in REASONS
        or not bounded_text(job.get("detail"), 1200)
    ):
        raise ValueError("Invalid return job")


@dataclass(frozen=True)
class PolicyCheck:
    """The only input to the subprocess is a fixed filename, its text and order age."""

    filename: str
    age: int

    def inspect(self, workspace: Workspace, messages: list[dict]) -> dict:
        result = Runner(allowed={"eligibility"}).run(
            "eligibility",
            {"age_days": self.age},
            documents={self.filename: workspace.document(self.filename)},
        )
        if result["window_days"] > 3650:
            raise ValueError("Return policy exceeds the desk limit")
        return result

    def resolve(self, messages: list[dict], observation: dict) -> tuple[dict, dict]:
        facts = json.loads(messages[-1]["text"])
        draft, proof = propose(facts, observation)
        args = {"text": draft, "citations": observation["citations"]}
        return {"tool": "answer", "args": args}, proof


class ReturnsAgent:
    def __init__(
        self,
        origin: str,
        data_dir: Path,
        policy: Path,
        classifier: Classifier | None = None,
        *,
        clock=time.time,
    ):
        self.origin = origin
        self.data_dir = data_dir
        self.policy = policy
        self.classifier = classifier
        self.clock = clock

    def _harness(self, age: int) -> Harness:
        self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        return Harness(
            Store(self.data_dir / "aftercare.sqlite"),
            self.policy.parent,
            clock=self.clock,
            ttl=30,
            max_steps=6,
            policy=CheckPolicy(age, {"name": "eligibility", "age_days": age}),
            evidence_tools={"eligibility": PolicyCheck(self.policy.name, age)},
        )

    def check(self) -> None:
        """Validate the SQLite binding and run the same isolated parser used for orders."""
        harness = self._harness(0)
        PolicyCheck(self.policy.name, 0).inspect(harness.workspace, [])

    def _prepare(self, job: dict) -> tuple[Harness, str, str]:
        _validate(job)
        harness = self._harness(job["ageDays"])
        store = harness.store
        document = harness.workspace.document(self.policy.name)
        # Never make lease tokens or attempt counters part of a retry identity.
        # A changed handbook gets a new turn even when the previous one finished.
        thread = _fingerprint(_VERSION, self.origin, job["id"], self.policy.name, document)
        fingerprint = _fingerprint(
            job["id"],
            job["caseId"],
            job["orderId"],
            job["item"],
            job["ageDays"],
            job["returnable"],
            job["lang"],
            job["reason"],
            job["detail"],
        )
        prior = store.snapshot(thread)
        if prior is None:
            tag = Intake.assess(job["reason"], job["detail"], self.classifier)
            # The worker volume contains no raw note, item name, order id or bearer.
            facts = {
                "schema": _VERSION,
                "input": fingerprint,
                "attempt": job["attempt"],
                "ageDays": job["ageDays"],
                "returnable": job["returnable"],
                "lang": job["lang"],
                "reason": job["reason"],
                "issue": tag.issue,
                "source": tag.source,
            }
            store.submit(thread, thread, "desk", json.dumps(facts), kind="open", now=self.clock())
        else:
            original = prior["messages"][0]["text"]
            if json.loads(original)["input"] != fingerprint:
                raise ValueError("Return payload changed under the same job id")
            if prior["state"] == "failed":
                # A subprocess failure may be transient. A new desk attempt is
                # allowed one new turn; repeated delivery of that attempt is inert.
                latest = json.loads(prior["messages"][-2]["text"])
                if job["attempt"] <= latest["attempt"]:
                    raise ValueError("This attempt has already failed")
                latest["attempt"] = job["attempt"]
                store.submit(
                    f"{thread}/{job['attempt']}",
                    thread,
                    "desk",
                    json.dumps(latest),
                    kind="reply",
                    now=self.clock(),
                )
        return harness, thread, document

    def assess(self, job: dict) -> dict:
        harness, thread, original = self._prepare(job)
        session = harness.claim("aftercare", only_thread=thread)
        if session:
            session.run()
        snapshot = harness.store.snapshot(thread)
        if not snapshot or snapshot["state"] != "done":
            raise ValueError("No completed assessment")
        # The last assistant message is the durable outbox entry. On redelivery
        # require the exact current policy, including uncited lines.
        if harness.workspace.document(self.policy.name) != original:
            raise ValueError("Policy changed during screening")
        result = snapshot["messages"][-1]
        details = result["details"]
        (citation,) = details["citations"]
        harness.workspace.verify(citation)
        return {**details["eligibility"], "policy": citation, "draft": result["text"]}
