"""Interrupt a real writer between its outbox insert and transaction commit."""

import multiprocessing
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from signal_yard.store import Store

STEP = {"tool": "list", "args": {}, "observation": {"files": ["notes.md"]}}


def _interrupted_worker(path: Path) -> None:
    store = Store(path)
    lease = store.claim("runner", now=0, ttl=5)
    if lease is None or not store.checkpoint(lease, STEP, now=1):
        raise RuntimeError("Worker could not save its checkpoint")

    # The completion event is the last write before commit. Exit without
    # unwinding Python context managers or closing the connection cleanly.
    with patch("signal_yard.store._event", side_effect=lambda *a, **kw: os._exit(73)):
        store.finish(lease, "done", "Uncommitted answer", now=2)


class StoreCrashTests(unittest.TestCase):
    def test_interrupted_delivery_rolls_back_but_checkpoint_survives(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "yard.db"
            Store(path).submit("start", "A", "alice", "Question", kind="open", now=0)
            worker = multiprocessing.get_context("spawn").Process(
                target=_interrupted_worker, args=(path,)
            )
            worker.start()
            try:
                worker.join(timeout=30)
                self.assertEqual(worker.exitcode, 73)
            finally:
                if worker.is_alive():
                    worker.terminate()
                    worker.join()
                worker.close()

            reopened = Store(path)
            self.assertEqual(reopened.outbox(), [])
            self.assertEqual(
                [e["kind"] for e in reopened.events()], ["open", "claim", "checkpoint"]
            )
            self.assertIsNone(reopened.claim("replacement", now=4, ttl=5))
            recovered = reopened.claim("replacement", now=5, ttl=5)
            self.assertEqual((recovered.token, recovered.attempt), (2, 2))
            self.assertEqual(recovered.steps, [STEP])
            self.assertTrue(reopened.finish(recovered, "done", "Recovered answer", now=6))
            self.assertEqual([entry["text"] for entry in reopened.outbox()], ["Recovered answer"])
