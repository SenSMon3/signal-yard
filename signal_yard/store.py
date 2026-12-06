"""SQLite inbox, leased work and a local outbox for Signal Yard."""

import json
import math
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

_Now = float | Callable[[], float]


class InputRejected(ValueError):
    """A submission conflicts with its receipt, owner or thread state."""


@dataclass(frozen=True)
class Lease:
    thread: str
    rev: int
    token: int
    worker: str
    until: float
    attempt: int
    messages: list[dict]
    steps: list[dict]


# ready_at is the enqueue time for queued work, the deadline for running
# work, and NULL for everything else. Both ways into the queue share an index.
_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS threads (
    thread TEXT PRIMARY KEY, owner TEXT NOT NULL, rev INTEGER NOT NULL,
    state TEXT NOT NULL, token INTEGER NOT NULL DEFAULT 0,
    attempt INTEGER NOT NULL DEFAULT 0, worker TEXT, ready_at REAL,
    CHECK ((state = 'running') = (worker IS NOT NULL)),
    CHECK ((state IN ('queued','running')) = (ready_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS ready ON threads(ready_at) WHERE ready_at IS NOT NULL;
CREATE TABLE IF NOT EXISTS receipts (
    event_id TEXT PRIMARY KEY, payload TEXT NOT NULL, rev INTEGER NOT NULL, state TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY, thread TEXT NOT NULL, rev INTEGER NOT NULL, token INTEGER NOT NULL,
    role TEXT NOT NULL, text TEXT NOT NULL, state TEXT NOT NULL, at REAL NOT NULL,
    details TEXT NOT NULL, UNIQUE (thread, rev, role)
);
CREATE TABLE IF NOT EXISTS steps (
    thread TEXT NOT NULL, rev INTEGER NOT NULL, n INTEGER NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY (thread, rev, n)
);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, thread TEXT NOT NULL, rev INTEGER NOT NULL,
    token INTEGER NOT NULL, at REAL NOT NULL, details TEXT NOT NULL
);
COMMIT;
"""
_SUMMARY = """
    SELECT thread, owner, rev, state, token, attempt, worker,
           CASE WHEN state = 'running' THEN ready_at END AS until
    FROM threads
"""


def _encode(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _decode(rows: sqlite3.Cursor) -> list[dict]:
    return [dict(row, details=json.loads(row["details"])) for row in rows]


def _sample(now: _Now) -> float:
    # Sample once after BEGIN IMMEDIATE. Waiting for another writer can outlast a lease.
    return now() if callable(now) else now


def _deadline(now: float, ttl: float) -> float:
    until = now + ttl
    if not math.isfinite(now) or not math.isfinite(until) or until <= now:
        raise ValueError("Lease must have a finite, future deadline")
    return until


def _event(
    db: sqlite3.Connection, kind: str, thread: str, rev: int, token: int, now: float, **details
) -> None:
    db.execute(
        "INSERT INTO events(kind,thread,rev,token,at,details) VALUES (?,?,?,?,?,?)",
        (kind, thread, rev, token, now, _encode(details)),
    )


def _history(db: sqlite3.Connection, thread: str, rev: int) -> dict:
    messages = _decode(
        db.execute(
            "SELECT role,text,rev,state,at,details FROM messages WHERE thread=? ORDER BY id",
            (thread,),
        )
    )
    steps = db.execute("SELECT data FROM steps WHERE thread=? AND rev=? ORDER BY n", (thread, rev))
    return {"messages": messages, "steps": [json.loads(row["data"]) for row in steps]}


def _step_count(db: sqlite3.Connection, thread: str, rev: int) -> int:
    # Checkpoints are append-only and numbered from one. Read the final index
    # entry without fetching or decoding any observation payloads.
    return db.execute(
        "SELECT COALESCE(MAX(n),0) FROM steps WHERE thread=? AND rev=?", (thread, rev)
    ).fetchone()[0]


def _current(
    db: sqlite3.Connection, lease: Lease, operation: str, now: float
) -> sqlite3.Row | None:
    # The database owns the deadline. A successful renewal leaves the original
    # immutable lease usable, and a takeover fences it even for the same worker.
    if not math.isfinite(now):
        raise ValueError("Time must be finite")
    row = db.execute(
        """SELECT * FROM threads WHERE thread=? AND rev=? AND token=? AND worker=?
           AND state='running' AND ready_at > ?""",
        (lease.thread, lease.rev, lease.token, lease.worker, now),
    ).fetchone()
    if row is None:
        _event(
            db,
            "stale",
            lease.thread,
            lease.rev,
            lease.token,
            now,
            worker=lease.worker,
            operation=operation,
        )
    return row


def _deliver(
    db: sqlite3.Connection,
    row: sqlite3.Row,
    state: str,
    text: str,
    now: float,
    details: dict,
    **audit,
) -> None:
    thread, rev, token = row["thread"], row["rev"], row["token"]
    db.execute(
        "UPDATE threads SET state=?,worker=NULL,ready_at=NULL WHERE thread=?", (state, thread)
    )
    # Each assistant message *is* an outbox entry. The unique constraint also
    # enforces at most one delivery per revision if another write path is added.
    message = db.execute(
        """INSERT INTO messages(thread,rev,token,role,text,state,at,details)
           VALUES (?,?,?,'assistant',?,?,?,?)""",
        (thread, rev, token, text, state, now, _encode(details)),
    )
    _event(
        db,
        state,
        thread,
        rev,
        token,
        now,
        worker=row["worker"],
        outbox_id=message.lastrowid,
        **audit,
    )


class Store:
    """Open a fresh connection per call. All supplied times use one clock in seconds.

    Pass a clock callable as `now` for lease operations so lock waits count toward
    expiry. Numeric timestamps remain fixed for deterministic replay.
    """

    def __init__(self, path: str | Path) -> None:
        if str(path) in ("", ":memory:"):
            raise ValueError("Store requires a database file")
        self.path = Path(path).absolute()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        return db

    @contextmanager
    def _transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        # Acquire SQLite's writer lock before reading any state used to decide a
        # write. Readers also hold a snapshot across the history and state queries.
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def bind_workspace(self, root: str) -> None:
        """Persist the caller's canonical workspace name once, without logging it."""
        if not isinstance(root, str) or not root:
            raise InputRejected("A workspace root is required")
        with self._transaction(write=True) as db:
            row = db.execute("SELECT value FROM metadata WHERE key='workspace'").fetchone()
            if row is None:
                db.execute("INSERT INTO metadata VALUES ('workspace',?)", (root,))
            elif row["value"] != root:
                raise InputRejected("This store belongs to a different workspace")

    def submit(
        self, event_id: str, thread: str, actor: str, text: str, *, kind: str, now: float
    ) -> dict:
        if not all(isinstance(v, str) and v.strip() for v in (event_id, thread, actor)):
            raise InputRejected("Event id, thread and actor are required")
        if kind not in ("open", "reply", "cancel") or not math.isfinite(now):
            raise InputRejected("Invalid submission kind or time")
        payload = _encode([thread, actor, text, kind])
        with self._transaction(write=True) as db:
            receipt = db.execute("SELECT * FROM receipts WHERE event_id=?", (event_id,)).fetchone()
            if receipt:
                if receipt["payload"] != payload:
                    raise InputRejected("Event id already used for a different submission")
                return dict(
                    thread=thread, rev=receipt["rev"], state=receipt["state"], duplicate=True
                )

            row = db.execute("SELECT * FROM threads WHERE thread=?", (thread,)).fetchone()
            if row is None:
                if kind != "open":
                    raise InputRejected("Open the thread first")
                rev, token, state = 1, 0, "queued"
                db.execute(
                    "INSERT INTO threads(thread,owner,rev,state,ready_at) VALUES (?,?,?,?,?)",
                    (thread, actor, rev, state, now),
                )
            else:
                if row["owner"] != actor:
                    raise InputRejected("Only the thread owner can submit here")
                if kind == "open" or row["state"] == "cancelled":
                    raise InputRejected("Invalid transition for this thread")
                rev, token = row["rev"], row["token"]
                if kind == "cancel":
                    state = "cancelled"
                    db.execute(
                        "UPDATE threads SET state=?,worker=NULL,ready_at=NULL WHERE thread=?",
                        (state, thread),
                    )
                else:
                    rev, state = rev + 1, "queued"
                    db.execute(
                        """UPDATE threads SET rev=?,state=?,attempt=0,worker=NULL,ready_at=?
                           WHERE thread=?""",
                        (rev, state, now, thread),
                    )

            if kind != "cancel":
                db.execute(
                    """INSERT INTO messages(thread,rev,token,role,text,state,at,details)
                       VALUES (?,?,?,'user',?,?,?,'{}')""",
                    (thread, rev, token, text, state, now),
                )
            db.execute("INSERT INTO receipts VALUES (?,?,?,?)", (event_id, payload, rev, state))
            _event(db, kind, thread, rev, token, now, actor=actor, event_id=event_id)
            return dict(thread=thread, rev=rev, state=state, duplicate=False)

    def claim(self, worker: str, *, now: _Now, ttl: float, max_attempts: int = 3) -> Lease | None:
        return self.claim_batch(worker, now=now, ttl=ttl, max_attempts=max_attempts)[0]

    def claim_batch(
        self, worker: str, *, now: _Now, ttl: float, max_attempts: int = 3
    ) -> tuple[Lease | None, list[dict]]:
        """Claim one lease and report only the failures committed by this transaction."""
        if not worker.strip() or type(max_attempts) is not int or max_attempts < 1:
            raise ValueError("Worker and a positive attempt limit are required")
        failures = []
        with self._transaction(write=True) as db:
            now = _sample(now)
            until = _deadline(now, ttl)
            while True:
                # Break ties by the current revision's arrival, so a reply on an
                # old thread cannot jump ahead of another equally ready request.
                row = db.execute(
                    """SELECT t.* FROM threads t JOIN messages m
                       ON m.thread=t.thread AND m.rev=t.rev AND m.role='user'
                       WHERE t.ready_at<=? ORDER BY t.ready_at,m.id LIMIT 1""",
                    (now,),
                ).fetchone()
                if row is None:
                    return None, failures
                thread, rev = row["thread"], row["rev"]
                if row["attempt"] < max_attempts:
                    break
                _deliver(
                    db,
                    row,
                    "failed",
                    "Worker attempt limit reached.",
                    now,
                    {"reason": "attempts_exhausted"},
                    reason="attempts_exhausted",
                )
                failures.append(
                    dict(
                        thread=thread,
                        rev=rev,
                        token=row["token"],
                        state="failed",
                        steps=_step_count(db, thread, rev),
                    )
                )

            token, attempt = row["token"] + 1, row["attempt"] + 1
            db.execute(
                """UPDATE threads SET state='running',token=?,worker=?,ready_at=?,attempt=?
                   WHERE thread=?""",
                (token, worker, until, attempt, thread),
            )
            _event(
                db,
                "claim",
                thread,
                rev,
                token,
                now,
                worker=worker,
                attempt=attempt,
                until=until,
                recovered=row["state"] == "running",
            )
            lease = Lease(thread, rev, token, worker, until, attempt, **_history(db, thread, rev))
            return lease, failures

    def renew(self, lease: Lease, *, now: _Now, ttl: float) -> bool:
        with self._transaction(write=True) as db:
            now = _sample(now)
            until = _deadline(now, ttl)
            if _current(db, lease, "renew", now) is None:
                return False
            db.execute("UPDATE threads SET ready_at=? WHERE thread=?", (until, lease.thread))
            _event(
                db,
                "renew",
                lease.thread,
                lease.rev,
                lease.token,
                now,
                worker=lease.worker,
                until=until,
            )
            return True

    def checkpoint(self, lease: Lease, step: dict, *, now: _Now) -> bool:
        with self._transaction(write=True) as db:
            now = _sample(now)
            if _current(db, lease, "checkpoint", now) is None:
                return False
            if not (
                isinstance(step, dict)
                and isinstance(step.get("tool"), str)
                and isinstance(step.get("args"), dict)
                and isinstance(step.get("observation"), dict)
            ):
                raise ValueError("Checkpoint requires a tool, arguments and observation")
            n = _step_count(db, lease.thread, lease.rev) + 1
            db.execute(
                "INSERT INTO steps VALUES (?,?,?,?)", (lease.thread, lease.rev, n, _encode(step))
            )
            _event(
                db,
                "checkpoint",
                lease.thread,
                lease.rev,
                lease.token,
                now,
                worker=lease.worker,
                tool=step["tool"],
                step=n,
            )
            return True

    def finish(
        self, lease: Lease, state: str, text: str, *, now: _Now, details: dict | None = None
    ) -> bool:
        if state not in ("done", "waiting", "failed"):
            raise ValueError("Invalid completion state")
        with self._transaction(write=True) as db:
            now = _sample(now)
            row = _current(db, lease, "finish", now)
            if row is None:
                return False
            _deliver(db, row, state, text, now, details if details is not None else {})
            return True

    def snapshot(self, thread: str) -> dict | None:
        with self._transaction() as db:
            row = db.execute(_SUMMARY + " WHERE thread=?", (thread,)).fetchone()
            if row is None:
                return None
            return dict(row, **_history(db, thread, row["rev"]))

    def threads(self) -> list[dict]:
        with self._transaction() as db:
            return [dict(row) for row in db.execute(_SUMMARY + " ORDER BY rowid")]

    def outbox(self) -> list[dict]:
        with self._transaction() as db:
            return _decode(
                db.execute(
                    """SELECT id,thread,rev,token,state,text,at,details
                       FROM messages WHERE role='assistant' ORDER BY id"""
                )
            )

    def events(self) -> list[dict]:
        with self._transaction() as db:
            return _decode(db.execute("SELECT * FROM events ORDER BY seq"))
