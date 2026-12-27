"""A model may suggest a check. Only the order record can supply the delivery age."""

from contextlib import nullcontext
from dataclasses import dataclass

from .model import ModelError
from .runner import Runner
from .tracing import Trace
from .workspace import Workspace


@dataclass(frozen=True)
class CheckPolicy:
    age_days: int
    suggestion: dict

    def decide(self, messages: list[dict], steps: list[dict]) -> dict:
        suggested = self.suggestion
        if (
            type(suggested) is not dict
            or type(suggested.get("age_days")) is not int
            or suggested != {"name": "eligibility", "age_days": self.age_days}
            or type(self.age_days) is not int
            or not 0 <= self.age_days <= 100_000
        ):
            raise ModelError("Suggested check does not match this order")
        return {"tool": "eligibility", "args": {}}


@dataclass(frozen=True)
class ReturnCheck:
    """One order, one host-selected document, no printer capability."""

    age_days: int
    runner: Runner
    plugin: bytes | None = None
    trace: Trace | None = None

    def inspect(self, workspace: Workspace, messages: list[dict]) -> dict:
        return self.runner.run(
            "eligibility",
            {"age_days": self.age_days},
            documents={"returns.md": workspace.document("returns.md")},
        )

    def resolve(self, messages: list[dict], observation: dict) -> tuple[dict, dict]:
        days = observation["window_days"]
        eligible = observation["eligible"]
        if self.plugin is not None:
            from .wasm import evaluate

            phase = (
                self.trace.span("policy.wasm", age_days=self.age_days, window_days=days)
                if self.trace is not None
                else nullcontext()
            )
            with phase:
                if evaluate(self.plugin, self.age_days, days) is not eligible:
                    raise ValueError("The second policy check disagrees")
        reason = "within" if eligible else "outside"
        action = {
            "tool": "answer",
            "args": {
                "text": f"Day {self.age_days} is {reason} the {days}-day return window.",
                "citations": observation["citations"],
            },
        }
        return action, {"eligible": eligible, "window_days": days, "age_days": self.age_days}
