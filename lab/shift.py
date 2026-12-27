"""Rebuild the 20 control-room paths with real SQLite and loopback HTTP."""

import argparse
import json
from pathlib import Path

from signal_yard.drill import A, B, run

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "docs" / "shift"
BUDGETS = (5, 8, 12, 20)
SCENES = {
    "resume": (429, "restart"),
    "cancel": (429, "cancel"),
    "late": (429, "late"),
    "busy": (503, "repeat"),
    "auth": (401, "restart"),
}


def check(row: dict, scene: str, budget: int):
    """Check outcomes separately from the worker. A failure notice isn't an answer."""
    status, event = SCENES[scene]
    waits = status != 401 and budget > 8
    calls = [status]
    if waits and scene in ("resume", "busy"):
        calls.append(200 if scene == "resume" else 503)
    state, reason = "failed", "deadline"
    if status == 401:
        reason = "model_error"
    elif waits:
        if event == "restart":
            state, reason = "done", None
        if event == "cancel":
            state, reason = "cancelled", None
        if event == "repeat" and budget > 16:
            reason = "retry_limit"
    answers = [B, A] if state == "done" else [B]
    expect = {
        "budget": budget,
        "deadline": budget,
        "after": 8,
        "status": status,
        "event": event,
        "first": "deferred" if waits else "failed",
        "wake": 8 if waits else None,
        "state": state,
        "reason": reason,
        "calls": calls,
        "answers": answers,
        "skill": "link-expiry",
    }
    for k, v in expect.items():
        if row[k] != v:
            raise ValueError(f"{scene}/{budget}: unexpected {k}: {row[k]!r}, expected {v!r}")
    quotes = row["local_citations"]
    if len(quotes) != 1 or (
        quotes[0]["path"] != "webhooks.py"
        or quotes[0]["line"] != 3
        or not quotes[0]["quote"].startswith("ATTEMPTS = 3 ")
    ):
        raise ValueError("B04 did not cite the expected three delivery attempts")
    events = row["events"]
    if [x[0] for x in events] != sorted(x[0] for x in events):
        raise ValueError("Non-monotonic event clock")
    claims = [(at, token) for at, ticket, kind, token in events if ticket == A and kind == "claim"]
    if claims != [(0, 1), (8, 2)][: len(calls)]:
        raise ValueError("Early or duplicate claim")
    if [ticket for _, ticket, kind, _ in events if kind == "done"] != answers:
        raise ValueError("Outbox order disagrees with the event log")
    if bool(row["answer"]) != (state == "done") or len(row["citations"]) != (
        3 if state == "done" else 0
    ):
        raise ValueError("Only verified answers may carry citations")


def build():
    cases = []
    for scene, (status, event) in SCENES.items():
        for budget in BUDGETS:
            row = run(budget, 8, status, event)
            check(row, scene, budget)
            cases.append({"scene": scene, **row})
    return {
        "format": "yard.shift/1",
        "clock": "controlled",
        "provider": "loopback-script",
        "cases": cases,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write", action="store_true", help="update the two checked-in replay files"
    )
    args = parser.parse_args()
    experiment = build()
    output = {
        "runs.json": (json.dumps(experiment, separators=(",", ":")) + "\n").encode("ascii"),
        "skills.json": (ROOT / "examples" / "skill-eval.json").read_bytes(),
    }
    for name, payload in output.items():
        path = WEB / name
        if args.write:
            WEB.mkdir(exist_ok=True)
            path.write_bytes(payload)
        elif json.loads(path.read_bytes()) != json.loads(payload):
            raise SystemExit(f"{name} differs from the experiment. Inspect before using --write.")
    print("20 schedules verified. B04 answered in every run. No duplicate replies.")


if __name__ == "__main__":
    main()
