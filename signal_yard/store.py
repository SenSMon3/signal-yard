"""SQLite inbox, leased work and a local outbox for Signal Yard."""

import json
import math
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

_Now = float | Callable[[], float]


class InputRejected(ValueError):
    """A submission conflicts with its receipt, owner or thread state."""


def _positive_seconds(value: float) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value) and value > 0
    except OverflowError:
        return False


def validate_retry_policy(retry_window: float | None, max_retries: int) -> None:
    if retry_window is not None and not _positive_seconds(retry_window):
        raise ValueError("retry_window must be positive and finite")
    if type(max_retries) is not int or not 0 <= max_retries < 2**63:
        raise ValueError("max_retries must be a nonnegative SQLite integer")


class RetryLater(Exception):
    """A trusted read was throttled. Only the numeric delay crosses the boundary."""

    def __init__(self, delay: float):
        if not _positive_seconds(delay):
            raise ValueError("Expected a finite positive retry delay in seconds")
        self.delay = float(delay)
        super().__init__("Read temporarily unavailable")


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
    deadline: float | None = None
    retry_tool: str | None = None


# ready_at is the next eligible time for queued work, the deadline for running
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
CREATE TABLE IF NOT EXISTS retry_state (
    thread TEXT NOT NULL, rev INTEGER NOT NULL, deadline REAL, max_retries INTEGER NOT NULL,
    retries INTEGER NOT NULL DEFAULT 0, retry_at REAL, tool TEXT, phase TEXT, reason TEXT,
    PRIMARY KEY (thread, rev), CHECK (retries BETWEEN 0 AND max_retries)
);
CREATE TABLE IF NOT EXISTS worker_bindings (
    thread TEXT NOT NULL, rev INTEGER NOT NULL, binding_id TEXT NOT NULL,
    PRIMARY KEY (thread, rev)
);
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
        """SELECT t.*,r.deadline FROM threads t LEFT JOIN retry_state r USING(thread,rev)
           WHERE thread=? AND rev=? AND token=? AND worker=?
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


def _confirmations(db: sqlite3.Connection, tools: tuple[str, ...]) -> None:
    """All workers sharing an inbox must protect the same tools, including on takeover."""
    names = _encode(sorted(tools))
    row = db.execute("SELECT value FROM metadata WHERE key='confirmation_tools'").fetchone()
    if row is None:
        db.execute("INSERT INTO metadata VALUES ('confirmation_tools',?)", (names,))
    elif row["value"] != names:
        raise InputRejected("Confirmation requirements differ from this inbox")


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
    reason = details.get("reason") if state == "failed" else None
    db.execute(
        "UPDATE retry_state SET retry_at=NULL,reason=? WHERE thread=? AND rev=?",
        (reason if isinstance(reason, str) else None, thread, rev),
    )
    if isinstance(reason, str) and (
        reason in _FAILURES or reason in {"step_limit", "evidence_error", "model_error"}
    ):
        audit["reason"] = reason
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


_FAILURES = {
    "attempts_exhausted": "Worker attempt limit reached.",
    "deadline": "Request deadline reached or too short for the next retry.",
    "retry_limit": "Read retry limit reached.",
    "retry_disabled": "Read retries are disabled.",
}


def _fail(db: sqlite3.Connection, row: sqlite3.Row, now: float, reason: str) -> None:
    _deliver(db, row, "failed", _FAILURES[reason], now, {"reason": reason})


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

    def bind_workspace(self, root: str, *, confirmation_tools: tuple[str, ...] = ()) -> None:
        """Persist the caller's canonical workspace name once, without logging it."""
        if not isinstance(root, str) or not root:
            raise InputRejected("A workspace root is required")
        with self._transaction(write=True) as db:
            _confirmations(db, confirmation_tools)
            row = db.execute("SELECT value FROM metadata WHERE key='workspace'").fetchone()
            if row is None:
                db.execute("INSERT INTO metadata VALUES ('workspace',?)", (root,))
            elif row["value"] != root:
                raise InputRejected("This store belongs to a different workspace")

    def submit(
        self,
        event_id: str,
        thread: str,
        actor: str,
        text: str,
        *,
        kind: str,
        now: float,
        expected_rev: int | None = None,
    ) -> dict:
        if not all(isinstance(v, str) and v.strip() for v in (event_id, thread, actor)):
            raise InputRejected("Event id, thread and actor are required")
        if not math.isfinite(now):
            raise InputRejected("Invalid submission time")
        if kind == "confirm":
            if type(expected_rev) is not int or expected_rev < 1 or text != "":
                raise InputRejected("Confirm the exact revision shown to the owner")
            payload = _encode([thread, actor, text, kind, expected_rev])
        elif kind in ("open", "reply", "cancel") and expected_rev is None:
            payload = _encode([thread, actor, text, kind])
        else:
            raise InputRejected("Invalid submission kind")
        details = {}
        with self._transaction(write=True) as db:
            receipt = db.execute("SELECT * FROM receipts WHERE event_id=?", (event_id,)).fetchone()
            if receipt:
                if receipt["payload"] != payload:
                    raise InputRejected("Event id already used for a different submission")
                return {
                    "thread": thread,
                    "rev": receipt["rev"],
                    "state": receipt["state"],
                    "duplicate": True,
                }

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
                if row["state"] in ("queued", "running"):
                    reason = "cancelled" if kind == "cancel" else "superseded"
                    db.execute(
                        "UPDATE retry_state SET retry_at=NULL,reason=? WHERE thread=? AND rev=?",
                        (reason, thread, rev),
                    )
                if kind == "confirm":
                    # The question is immutable for (thread, rev). Read it under the
                    # same write lock that retires it, even across worker restarts.
                    if row["state"] != "waiting" or rev != expected_rev:
                        raise InputRejected("This confirmation is no longer current")
                    prompt = db.execute(
                        "SELECT details FROM messages WHERE thread=? AND rev=? AND role='assistant'",
                        (thread, rev),
                    ).fetchone()
                    request = json.loads(prompt["details"]).get("confirmation") if prompt else None
                    if not isinstance(request, dict) or not request.get("tool"):
                        raise InputRejected("This question needs a reply, not a confirmation")
                    details = {"confirmed": request, "requested_rev": rev}
                    text = "Confirmed."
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
                       VALUES (?,?,?,'user',?,?,?,?)""",
                    (thread, rev, token, text, state, now, _encode(details)),
                )
            db.execute("INSERT INTO receipts VALUES (?,?,?,?)", (event_id, payload, rev, state))
            _event(db, kind, thread, rev, token, now, actor=actor, event_id=event_id)
            return {"thread": thread, "rev": rev, "state": state, "duplicate": False}

    def claim(
        self,
        worker: str,
        *,
        now: _Now,
        ttl: float,
        max_attempts: int = 3,
        retry_window: float | None = None,
        max_retries: int = 2,
        only_thread: str | None = None,
    ) -> Lease | None:
        return self.claim_batch(
            worker,
            now=now,
            ttl=ttl,
            max_attempts=max_attempts,
            retry_window=retry_window,
            max_retries=max_retries,
            only_thread=only_thread,
        )[0]

    def claim_batch(
        self,
        worker: str,
        *,
        now: _Now,
        ttl: float,
        max_attempts: int = 3,
        confirmation_tools: tuple[str, ...] = (),
        retry_window: float | None = None,
        max_retries: int = 2,
        binding_id: str | None = None,
        only_thread: str | None = None,
    ) -> tuple[Lease | None, list[dict]]:
        """Claim one lease and report only the failures committed by this transaction."""
        if not worker.strip() or type(max_attempts) is not int or max_attempts < 1:
            raise ValueError("Worker and a positive attempt limit are required")
        validate_retry_policy(retry_window, max_retries)
        if only_thread is not None and (
            not isinstance(only_thread, str) or not only_thread.strip()
        ):
            raise ValueError("Expected a nonblank thread id")
        if binding_id is not None and (
            type(binding_id) is not str or not re.fullmatch("[0-9a-f]{64}", binding_id)
        ):
            raise ValueError("Expected a lowercase SHA-256 policy binding")
        failures = []
        with self._transaction(write=True) as db:
            _confirmations(db, confirmation_tools)
            now = _sample(now)
            until = _deadline(now, ttl)
            # A caller with an external lease may only claim, expire or fail
            # its own thread. Preserve the indexed queue scan for ordinary workers.
            scope = "" if only_thread is None else " AND t.thread=?"
            params = (now,) if only_thread is None else (now, only_thread)
            while True:
                # Break ties by the current revision's arrival, so a reply on an
                # old thread cannot jump ahead of another equally ready request.
                row = db.execute(
                    """SELECT t.*,b.binding_id FROM threads t JOIN messages m
                       ON m.thread=t.thread AND m.rev=t.rev AND m.role='user'
                       LEFT JOIN worker_bindings b ON b.thread=t.thread AND b.rev=t.rev
                       WHERE t.ready_at<=?"""
                    + scope
                    + " ORDER BY t.ready_at,m.id LIMIT 1",
                    params,
                ).fetchone()
                if row is None:
                    return None, failures
                # Check before loading the conversation, spending an attempt,
                # or writing even a timeout receipt on another policy's behalf.
                if row["binding_id"] is not None and row["binding_id"] != binding_id:
                    # Raising here would roll back earlier, authorized failures.
                    # The next policy would then still find our job at the head.
                    if failures:
                        return None, failures
                    raise InputRejected("Worker policy does not match this revision")
                thread, rev = row["thread"], row["rev"]
                policy = db.execute(
                    "SELECT * FROM retry_state WHERE thread=? AND rev=?", (thread, rev)
                ).fetchone()
                if policy and policy["deadline"] is not None and now >= policy["deadline"]:
                    reason = "deadline"
                elif row["attempt"] >= max_attempts:
                    reason = "attempts_exhausted"
                else:
                    break
                _fail(db, row, now, reason)
                failures.append(
                    {
                        "thread": thread,
                        "rev": rev,
                        "token": row["token"],
                        "state": "failed",
                        "steps": _step_count(db, thread, rev),
                    }
                )

            if row["binding_id"] is None and binding_id is not None:
                db.execute("INSERT INTO worker_bindings VALUES (?,?,?)", (thread, rev, binding_id))

            # The first claim pins this revision's budget, even if disabled.
            # A new worker can neither buy more time nor add retries.
            retry_tool = None
            if policy is None:
                deadline = _deadline(now, retry_window) if retry_window is not None else None
                db.execute(
                    "INSERT INTO retry_state(thread,rev,deadline,max_retries) VALUES (?,?,?,?)",
                    (thread, rev, deadline, max_retries if deadline is not None else 0),
                )
            else:
                deadline = policy["deadline"]
                if policy["phase"] == "inspect":
                    retry_tool = policy["tool"]
                db.execute(
                    "UPDATE retry_state SET retry_at=NULL WHERE thread=? AND rev=?", (thread, rev)
                )
            if deadline is not None:
                until = min(until, deadline)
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
            lease = Lease(
                thread,
                rev,
                token,
                worker,
                until,
                attempt,
                **_history(db, thread, rev),
                deadline=deadline,
                retry_tool=retry_tool,
            )
            return lease, failures

    def renew(self, lease: Lease, *, now: _Now, ttl: float) -> bool:
        with self._transaction(write=True) as db:
            now = _sample(now)
            until = _deadline(now, ttl)
            row = _current(db, lease, "renew", now)
            if row is None:
                return False
            if row["deadline"] is not None:
                until = min(until, row["deadline"])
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

    def defer(self, lease: Lease, *, now: _Now, delay: float, tool: str, phase: str) -> str:
        """Release a throttled lease or atomically record why another try is impossible."""
        if not _positive_seconds(delay) or phase not in ("decide", "inspect", "verify"):
            raise ValueError("Expected a retry delay and a read phase")
        if not isinstance(tool, str) or not tool.isascii() or not tool.isidentifier():
            raise ValueError("Expected a registered tool name")
        with self._transaction(write=True) as db:
            now = _sample(now)
            row = _current(db, lease, "defer", now)
            if row is None:
                return "stale"
            thread, rev = lease.thread, lease.rev
            policy = db.execute(
                "SELECT * FROM retry_state WHERE thread=? AND rev=?", (thread, rev)
            ).fetchone()
            deadline = row["deadline"]
            retry_at = now + float(delay)
            if deadline is None:
                reason = "retry_disabled"
            elif retry_at >= deadline or retry_at <= now:
                reason = "deadline"
            elif policy["retries"] >= policy["max_retries"]:
                reason = "retry_limit"
            else:
                # An intentional release is not a worker crash. Refund only this
                # lease's attempt. The next claim still increments the fence.
                db.execute(
                    """UPDATE threads SET state='queued',worker=NULL,ready_at=?,attempt=attempt-1
                       WHERE thread=?""",
                    (retry_at, thread),
                )
                db.execute(
                    """UPDATE retry_state SET retries=retries+1,retry_at=?,tool=?,phase=?
                       WHERE thread=? AND rev=?""",
                    (retry_at, tool, phase, thread, rev),
                )
                _event(
                    db,
                    "deferred",
                    thread,
                    rev,
                    lease.token,
                    now,
                    worker=lease.worker,
                    tool=tool,
                    phase=phase,
                    retry_at=retry_at,
                    deadline=deadline,
                    retries=policy["retries"] + 1,
                    max_retries=policy["max_retries"],
                )
                return "deferred"
            _fail(db, row, now, reason)
            return "failed"

    def expire(self, lease: Lease, *, now: _Now) -> bool:
        """Reap a deadline reached in-flight only if nobody else has won the race."""
        with self._transaction(write=True) as db:
            now = _sample(now)
            if not math.isfinite(now):
                raise ValueError("Time must be finite")
            row = db.execute(
                """SELECT t.* FROM threads t JOIN retry_state r USING(thread,rev)
                   WHERE thread=? AND rev=? AND token=? AND worker=? AND state='running'
                   AND ready_at<=deadline AND deadline<=?""",
                (lease.thread, lease.rev, lease.token, lease.worker, now),
            ).fetchone()
            if row is None:
                return False
            _fail(db, row, now, "deadline")
            return True

    def retry_status(self, thread: str, rev: int | None = None) -> dict | None:
        """Read one revision's durable budget and last deferral without advancing it."""
        with self._transaction() as db:
            row = db.execute(
                """SELECT * FROM retry_state WHERE thread=?
                   AND rev=COALESCE(?,(SELECT rev FROM threads WHERE thread=?))""",
                (thread, rev, thread),
            ).fetchone()
            return dict(row) if row else None

    def is_current(self, lease: Lease, *, now: _Now) -> bool:
        """Check just before a protected read. Do not extend the worker's lease."""
        with self._transaction(write=True) as db:
            return _current(db, lease, "confirmed_read", _sample(now)) is not None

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
                # checkpoint() reports malformed steps to existing callers as ValueError.
                raise ValueError("Checkpoint requires a tool, arguments and observation")  # noqa: TRY004
            n = _step_count(db, lease.thread, lease.rev) + 1
            db.execute(
                "INSERT INTO steps VALUES (?,?,?,?)", (lease.thread, lease.rev, n, _encode(step))
            )
            # A new checkpoint now determines how recovery should continue.
            db.execute(
                "UPDATE retry_state SET tool=NULL,phase=NULL WHERE thread=? AND rev=?",
                (lease.thread, lease.rev),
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
