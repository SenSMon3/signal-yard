"""Deliberately interrupt the local printer after it commits, before the ledger does."""

from pathlib import Path

from signal_yard.tracing import Trace


def deliver(folder: Path, order: dict, mode: str, trace: Trace) -> dict:
    from tool_receipts import Action, Ledger, execute
    from tool_receipts.model import Uncertain
    from tool_receipts.printer import LabelDesk

    if mode not in {"deny", "clean", "retry", "manual"} or order.get("eligible") is not True:
        raise ValueError("Expected an eligible order and a known delivery mode")
    action = Action("returns", "label-" + order["order"], "label", order)
    # Advance just the receipt clock. The two SQLite commits are real.
    tick = 0
    ledger_file, printer_file = folder / "receipts.sqlite", folder / "printer.sqlite"
    ledger = Ledger(ledger_file, now=lambda: tick)
    printer = LabelDesk(printer_file, keyed=mode != "manual")
    approve = mode != "deny"
    with trace.span("review.decide", approved=approve):
        ledger.propose(action, keyed=printer.keyed)
        entry = ledger.decide(action, approve=approve)

    if approve:
        with trace.span("receipt.send", retry=False):
            if mode == "clean":
                entry = execute(ledger, action, printer)
            else:
                ledger.claim(action, keyed=printer.keyed, lease_ms=100)
                printer.send(action, key=action.receiver_key if printer.keyed else None)
                # The printer has the label. Discard the response and both handles.
                tick = 101
                ledger = Ledger(ledger_file, now=lambda: tick)
                printer = LabelDesk(printer_file, keyed=mode != "manual")
        with trace.span("receipt.recover", manual=mode == "manual") as fields:
            try:
                entry = execute(ledger, action, printer)
            except Uncertain:
                if mode != "manual":
                    raise
                # A scripted reviewer verifies one exact order at the receiver.
                proof = printer.find_one(action)
                entry = ledger.reconcile(
                    action,
                    attempt=ledger.get(action).attempt,
                    result=proof,
                    evidence="Printer log for order " + order["order"],
                )
            # One final read must reuse the saved result without printing.
            if execute(ledger, action, printer) != entry:
                raise RuntimeError("Stored receipt changed after delivery")
            fields.update(requests=len(printer.requests()), labels=len(printer.labels()))
    return {
        "status": entry.status,
        "requests": len(printer.requests()),
        "labels": len(printer.labels()),
        "events": [row["kind"] for row in ledger.events(action)],
    }
