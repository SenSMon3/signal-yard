"""Replay a real, mistaken model suggestion against a host confirmation button."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from signal_yard.returns import CheckPolicy, ReturnCheck
from signal_yard.router import Router
from signal_yard.runner import Runner
from signal_yard.runtime import Confirmation, Harness
from signal_yard.store import InputRejected, Store

ROOT = Path(__file__).resolve().parents[1]
RECORDING = ROOT / "docs" / "dispatch" / "confirmation.json"


def run_case(sample: dict, action: str) -> dict:
    with TemporaryDirectory() as tmp:
        directory = Path(tmp)
        root = directory / "merchant"
        root.mkdir()
        (root / "returns.md").write_bytes((ROOT / "examples" / "returns.md").read_bytes())
        path = directory / "inbox.db"
        intake = Router(Store(path))
        order, owner = "R-009", "buyer"
        age = sample["order_days"]
        worker = Runner(allowed={"eligibility"})

        def process() -> str:
            # Reopen the store for each turn. The in-memory objects don't carry consent.
            harness = Harness(
                Store(path),
                root,
                policy=CheckPolicy(age, sample["suggestion"]),
                evidence_tools={"eligibility": ReturnCheck(age, worker)},
                confirmations={
                    "eligibility": Confirmation(
                        f"{order}/day{age}", f"Check if you can return order {order}?"
                    )
                },
            )
            (result,) = harness.drain(jobs=1)
            return result.state

        intake.submit("open", order, sample["text"], actor=owner, event_id="message")
        if process() != "waiting":
            raise ValueError("The model's suggestion ran without a decision")
        rev = intake.store.outbox()[-1]["rev"]

        def click():
            return intake.confirm(order, rev, actor=owner, event_id="button")

        if action == "keep":
            intake.submit("cancel", order, "", actor=owner, event_id="stop")
        elif action == "check":
            click()
            if not click()["duplicate"] or process() != "done":
                raise ValueError("Repeated confirmation must produce just one answer")
        elif action == "late":
            intake.submit("reply", order, "I've changed my mind.", actor=owner, event_id="edit")
            if process() != "waiting":
                raise ValueError("A new turn needs its own confirmation")
            try:
                click()
            except InputRejected:
                pass
            else:
                raise ValueError("An old button authorized a new turn")
        else:
            raise ValueError("Expected check, keep or late")

        events = intake.store.events()
        snapshot = intake.store.snapshot(order)
        answer = intake.store.outbox()[-1]
        checks = sum(
            event["kind"] == "checkpoint" and event["details"].get("tool") == "eligibility"
            for event in events
        )
        return {
            "events": [event["kind"] for event in events],
            "state": snapshot["state"],
            "rev": snapshot["rev"],
            "checks": checks,
            "answers": sum(item["state"] == "done" for item in intake.store.outbox()),
            "eligible": answer["details"].get("eligibility", {}).get("eligible"),
        }


def replay():
    rows = json.loads((ROOT / "examples" / "intent-eval.json").read_text("utf8"))["rows"]
    (row,) = (item for item in rows if item["id"] == "enNo")
    if row["route"] != "eligibility" or row["target"] != "decline":
        raise ValueError("Expected the recorded enNo false positive")
    return {
        "sample": row,
        "paths": {choice: run_case(row, choice) for choice in ("keep", "check", "late")},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", type=Path, help="save the three choices to a new JSON file")
    args = parser.parse_args()
    result = replay()
    if args.write:
        with args.write.open("x", encoding="utf8", newline="\n") as out:
            print(json.dumps(result, indent=2, ensure_ascii=False), file=out)
    elif result != json.loads(RECORDING.read_text("utf8")):
        raise SystemExit("The confirmation recording differs from this run")
    for name, row in result["paths"].items():
        print(
            f"{name:5} r{row['rev']} {row['state']:9} checks={row['checks']} answers={row['answers']}"
        )


if __name__ == "__main__":
    main()
