"""Reproducible interleavings with the real Store and local policy, on a virtual clock."""

from pathlib import Path
from tempfile import TemporaryDirectory

from .router import Router
from .runtime import Harness, Session
from .store import Store

SCENARIOS = ("redirect", "recovery", "clarify")
FIXTURE = Path(__file__).with_name("fixture")
THREADS = {"A": "paperkite/app#42", "B": "paperkite/app#57"}


class _Run:
    def __init__(self, path: Path):
        self.path = path
        self.t = 0
        self.frames: list[dict] = []
        self.reconnect()

    def clock(self) -> float:
        return float(self.t)

    def reconnect(self) -> None:
        self.store = Store(self.path)
        self.router = Router(self.store, clock=self.clock)
        self.harness = Harness(self.store, FIXTURE, clock=self.clock, ttl=12)

    def record(self, *, expired: bool = False) -> None:
        snapshots = {k: self.store.snapshot(v) for k, v in THREADS.items()}
        if expired:
            # A deadline passing writes no event. Draw this marker at the actual
            # stored deadline; the later claim is the durable recovery record.
            current = snapshots["A"]
            if current is None or current["until"] != self.clock():
                raise RuntimeError("Expected worker A's recorded deadline")
            event = {
                "kind": "expired",
                "seq": None,
                "thread": THREADS["A"],
                "at": current["until"],
                "rev": current["rev"],
                "token": current["token"],
                "details": {"worker": current["worker"]},
            }
        else:
            event = self.store.events()[-1]
        lane = next(k for k, thread in THREADS.items() if thread == event["thread"])
        lanes = {}
        for name, snapshot in snapshots.items():
            row = snapshot or {}
            lanes[name] = {
                "state": row.get("state", "idle"),
                "rev": row.get("rev", 0),
                "token": row.get("token", 0),
                "worker": row.get("worker") or "",
                "steps": len(row.get("steps", [])),
            }
        snap = snapshots[lane]
        evidence = None
        if event["kind"] == "checkpoint":
            step = snap["steps"][-1]
            data = step["observation"]
            if step["tool"] == "search":
                hit = data["matches"][0]
                evidence = {"path": hit["path"], "line": hit["line"], "quote": hit["text"]}
            elif step["tool"] == "read":
                hit = data["lines"][0]
                evidence = {"path": data["path"], "line": hit["line"], "quote": hit["text"]}
        if event["kind"] == "done":
            evidence = snap["messages"][-1]["details"]["citations"][0]
        self.frames.append(
            {
                "lane": lane,
                "event": event,
                "lanes": lanes,
                "evidence": evidence,
                "deliveries": self.store.outbox(),
            }
        )
        self.t += 1

    def send(self, lane: str, text: str, kind: str = "open") -> None:
        self.router.submit(
            kind,
            THREADS[lane],
            text,
            actor="ada" if lane == "A" else "ben",
            event_id=f"{lane}-{kind}",
        )
        self.record()

    def claim(self, worker: str, lane: str) -> Session:
        session = self.harness.claim(worker)
        if not session or session.lease.thread != THREADS[lane]:
            raise RuntimeError(f"Unexpected claim for {lane}")
        self.record()
        return session

    def step(self, session: Session, expected: str = "checkpoint") -> None:
        state = session.step()
        if state != expected:
            raise RuntimeError(f"Expected {expected}, got {state}")
        self.record()

    def play(self, scenario: str) -> dict:
        self.send("A", "How long?" if scenario == "clarify" else "When do `export files` expire?")
        first = self.claim("w1", "A")
        self.step(first, "waiting" if scenario == "clarify" else "checkpoint")
        self.send("B", "How many attempts do `webhooks` get?")
        second = self.claim("w2", "B")
        self.step(second)
        if scenario == "redirect":
            self.step(first)
            first.prepare()  # The old answer is ready, but not committed.
            self.send("A", "I meant `share links`, not files.", "reply")
        self.step(second)
        self.step(second, "done")
        if scenario == "clarify":
            self.send("A", "Look up `share links`.", "reply")
        if scenario == "recovery":
            # Drop the worker and every harness object. Resume only from SQLite.
            del first, second
            self.reconnect()
            self.t = self.store.snapshot(THREADS["A"])["until"]
            self.record(expired=True)
        last = self.claim("w3", "A")
        if scenario != "recovery":
            self.step(last)
        self.step(last)
        self.step(last, "done")
        if scenario == "redirect":
            if first.commit() != "stale":
                raise RuntimeError("Old answer reached the outbox")
            self.record()
        return {
            "id": scenario,
            "frames": self.frames,
            "events": self.store.events(),
            "outbox": self.store.outbox(),
        }


def replay(scenario: str) -> dict:
    if scenario not in SCENARIOS:
        raise ValueError("Unknown scenario")
    with TemporaryDirectory(prefix="signal-yard-") as tmp:
        return _Run(Path(tmp) / "demo.sqlite").play(scenario)
