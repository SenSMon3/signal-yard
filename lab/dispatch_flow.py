"""One fixture order, a changing return policy and two separate SQLite ledgers."""

from pathlib import Path
from tempfile import TemporaryDirectory

from signal_yard.memory import Memory
from signal_yard.returns import CheckPolicy, ReturnCheck
from signal_yard.router import Router
from signal_yard.runner import Runner, RunnerError
from signal_yard.runtime import Harness
from signal_yard.store import Store
from signal_yard.tracing import Trace

from .dispatch_receipt import deliver

PATH = "returns.md"
SHOP = "north"
KEY = "return-window"


def _document(days: int) -> str:
    return f"# Returns\n\nReturns accepted within {days} days of delivery.\n"


def _publish(library, root: Path, days: int):
    from source_window.cite import cite
    from source_window.store import search
    from source_window.text import Source

    body = _document(days)
    (root / PATH).write_bytes(body.encode("utf8"))
    revision = library.publish([Source(PATH, body)])
    hit = search(library, "returns", rev=revision, limit=1)[0]
    return cite(library, hit, 3, 3)


def _probe(runner, trace):
    # Even a correctly shaped tool call from a model can't bypass approval.
    with trace.span("worker.denied"):
        try:
            runner.run("print", {}, documents={})
        except RunnerError as exc:
            if exc.code == "denied":
                return exc.code
            raise
    raise RuntimeError("The evidence worker shouldn't have a printer")


def _run(root, folder, library, days, change, mode, suggestion, trace, plugin):
    from source_window.cite import inspect

    old = _publish(library, root, 30)
    notes = folder / "notes.sqlite"
    Memory(notes).remember(SHOP, KEY, old.quote, source=PATH, revision=old.revision, ttl=3600)
    # Reopen the store as a new request would.
    memory = Memory(notes)
    active = _publish(library, root, 14) if change == "before" else old
    with trace.span("memory.recall") as fields:
        versions = {PATH: active.revision}
        recalled = memory.inspect(SHOP, KEY, revisions=versions)
        hits = memory.search(SHOP, "returns", revisions=versions)
        if [h.text for h in hits] != ([active.quote] if recalled == "current" else []):
            raise RuntimeError("Memory returned an unverified quote")
        fields.update(stale=recalled == "stale", hits=len(hits))

    runner = Runner(allowed={"eligibility"}, timeout=4)
    denied = _probe(runner, trace)
    store = Store(folder / "threads.sqlite")
    question = f"Can I get a return label? My parcel arrived {days} days ago."
    order_id = "R-184" if days == 12 else "R-205"
    Router(store).submit("open", order_id, question, actor="buyer", event_id=order_id + "-in")
    tool = ReturnCheck(days, runner, plugin, trace)
    harness = Harness(
        store,
        root,
        policy=CheckPolicy(days, suggestion),
        evidence_tools={"eligibility": tool},
        trace=trace,
    )
    with trace.span("agent.claim"):
        session = harness.claim("desk")
    if session is None or session.step() != "checkpoint":
        raise RuntimeError("The proposed tool failed validation")

    if change == "during":
        # Change the source AFTER reading, but BEFORE committing the first answer.
        active = _publish(library, root, 14)
    result = session.run()
    out = store.outbox()
    if result.state != "done" or len(out) != 1:
        raise RuntimeError("Expected a single checked reply")
    details = out[0]["details"]
    evidence = details["eligibility"]
    with trace.span("source.check") as fields:
        citation = details["citations"]
        if citation != [{"path": PATH, "line": 3, "quote": active.quote}]:
            raise RuntimeError("The reply cited the wrong handbook")
        old_check = inspect(library, old).status
        if inspect(library, active).status != "unchanged":
            raise RuntimeError("Approval needs a fresh source")
        fields.update(changed=old_check == "changed", **evidence)

    with trace.span("memory.save"):
        if not memory.remember(
            SHOP,
            KEY,
            active.quote,
            source=PATH,
            revision=active.revision,
            ttl=3600,
            if_revision=old.revision,
        ):
            raise RuntimeError("A newer memory won the race")
        if memory.inspect(SHOP, KEY, revisions={PATH: active.revision}) != "current":
            raise RuntimeError("The next query cannot reuse the new rule")

    if evidence["age_days"] != days:
        raise RuntimeError("Order mismatch")
    if evidence["eligible"]:
        if (
            library.resolve() != active.revision
            or harness.workspace.document(PATH) != _document(evidence["window_days"]).rstrip()
        ):
            raise RuntimeError("The reviewed document changed")
        order = {"order": order_id, "revision": active.revision, **evidence}
        receipt = deliver(folder, order, mode, trace)
    else:
        receipt = {"status": "outside", "requests": 0, "labels": 0, "events": []}
    return {
        "order": order_id,
        "days": days,
        "change": change,
        "mode": mode if evidence["eligible"] else "outside",
        "memory": recalled,
        "hits": len(hits),
        "source": old_check,
        "revision": active.revision,
        "quote": active.quote,
        "window": evidence["window_days"],
        "eligible": evidence["eligible"],
        "worker_print": denied,
        "steps": [s["tool"] for s in session.steps],
        "receipt": receipt,
    }


def run_case(days, change, mode, suggestion, trace: Trace, *, plugin: bytes | None = None) -> dict:
    from source_window.store import Store as Library

    if type(days) is not int or days not in (12, 21) or change not in {"before", "during", "never"}:
        raise ValueError("Use a fixture order and a known change point")
    with TemporaryDirectory(prefix="yard-order-") as tmp:
        folder = Path(tmp)
        root = folder / "handbook"
        root.mkdir()
        with Library(folder / "library.sqlite") as library:
            return _run(root, folder, library, days, change, mode, suggestion, trace, plugin)
