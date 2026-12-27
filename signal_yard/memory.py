"""Bounded local notes for a trusted host. Only current sources may enter retrieval."""

import math
import re
import sqlite3
import time
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

MAX_NOTES = 128
_SCHEMA = """
CREATE TABLE IF NOT EXISTS yard_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL,
    name TEXT NOT NULL,
    body TEXT NOT NULL,
    source TEXT NOT NULL,
    revision TEXT NOT NULL,
    expires REAL,
    UNIQUE(scope, name)
)
"""
_WORD = re.compile(r"[^\W_]+")
_HAN = re.compile(r"([\u3400-\u9fff\U00020000-\U0002fa1f]+)")


@dataclass(frozen=True)
class Hit:
    key: str
    text: str = field(repr=False)
    source: str
    revision: str


def _string(value: str, size: int = 512) -> None:
    if type(value) is str and len(value) <= size and value.strip() and "\0" not in value:
        try:
            if len(value.encode("utf-8")) <= size:
                return
        except UnicodeEncodeError:
            pass
    raise ValueError(f"Expected nonempty UTF-8 text up to {size} bytes without NUL")


def _sources(revisions: dict[str, str]) -> dict[str, str]:
    if not isinstance(revisions, dict):
        # Callers handle malformed revision maps and their entries as one validation error.
        raise ValueError("Supply a dictionary of current source revisions")  # noqa: TRY004
    versions = dict(revisions)
    for source, revision in versions.items():
        _string(source)
        _string(revision)
    return versions


def _seconds(value: float) -> float:
    if type(value) in (float, int):
        try:
            if math.isfinite(value):
                return float(value)
        except OverflowError:
            pass
    raise ValueError("Expected finite seconds")


def _features(text: str) -> tuple[set[str], set[str]]:
    """Whole words and Han pairs, plus a sparse vector of character n-grams."""
    words, grams = set(), set()
    for word in _WORD.findall(unicodedata.normalize("NFKC", text).casefold()):
        for part in _HAN.split(word):
            if not part:
                continue
            if _HAN.fullmatch(part):
                grams.update(part)
                words.update(part[i : i + 2] for i in range(len(part) - 1))
            else:
                words.add(part)
                if part.isalpha():
                    grams.update(part[i : i + 3] for i in range(len(part) - 2))
    return words, grams


def _score(query: tuple[set[str], set[str]], text: str) -> float:
    words, grams = _features(text)
    wanted, fragments = query
    # Don't admit unrelated Chinese phrases just because one character overlaps.
    common = len(words & wanted)
    shared = len(grams & fragments)
    if not common and shared < min(2, len(fragments)):
        return 0.0
    exact = common / max(1, len(wanted))
    cosine = shared / math.sqrt(max(1, len(grams) * len(fragments)))
    return 2 * exact + cosine


class Memory:
    """Use a private file and one trusted scope per owner. Times are Unix seconds."""

    def __init__(self, path: str | Path, *, clock: Callable[[], float] = time.time):
        if str(path) in ("", ":memory:"):
            raise ValueError("Memory requires a database file")
        self.path = Path(path).absolute()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        with self._connection(write=True) as db:
            db.execute(_SCHEMA)

    @contextmanager
    def _connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path, timeout=10, isolation_level=None)) as db, db:
            if write:
                db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def remember(
        self,
        scope: str,
        key: str,
        text: str,
        *,
        source: str,
        revision: str,
        ttl: float | None = None,
        if_revision: str | None = None,
    ) -> bool:
        """Replace a note. An optional condition requires a live note of the same source."""
        for value in (scope, key, source, revision):
            _string(value)
        _string(text, 4096)
        if if_revision is not None:
            _string(if_revision)
        with self._connection(write=True) as db:
            # A wait for another writer must not consume the new note's lifetime.
            now = _seconds(self.clock())
            expires = None if ttl is None else _seconds(now + _seconds(ttl))
            if expires is not None and expires <= now:
                raise ValueError("TTL must give a future expiry")
            if if_revision is not None:
                current = db.execute(
                    """SELECT 1 FROM yard_notes
                       WHERE scope=? AND name=? AND source=? AND revision=?
                       AND (expires IS NULL OR expires>?)""",
                    (scope, key, source, if_revision, now),
                ).fetchone()
                if current is None:
                    return False
            db.execute("DELETE FROM yard_notes WHERE scope=? AND expires<=?", (scope, now))
            db.execute(
                """INSERT OR REPLACE INTO yard_notes(scope,name,body,source,revision,expires)
                   VALUES(?,?,?,?,?,?)""",
                (scope, key, text, source, revision, expires),
            )
            db.execute(
                """DELETE FROM yard_notes WHERE id IN (
                   SELECT id FROM yard_notes WHERE scope=? ORDER BY id DESC LIMIT -1 OFFSET ?
                )""",
                (scope, MAX_NOTES),
            )
            return True

    def inspect(self, scope: str, key: str, *, revisions: dict[str, str]) -> str:
        """Check a key without loading its text."""
        _string(scope)
        _string(key)
        versions = _sources(revisions)
        with self._connection() as db:
            row = db.execute(
                "SELECT source,revision,expires FROM yard_notes WHERE scope=? AND name=?",
                (scope, key),
            ).fetchone()
            if row is None:
                return "missing"
            source, revision, expires = row
            if expires is not None and expires <= _seconds(self.clock()):
                return "expired"
            return "current" if versions.get(source) == revision else "stale"

    def _eligible(self, db: sqlite3.Connection, scope: str, versions: dict[str, str]) -> set[int]:
        rows = db.execute(
            "SELECT id,source,revision,expires FROM yard_notes WHERE scope=?", (scope,)
        ).fetchall()
        now = _seconds(self.clock())
        return {
            i
            for i, source, revision, expires in rows
            if versions.get(source) == revision and (expires is None or expires > now)
        }

    def search(
        self, scope: str, query: str, *, revisions: dict[str, str], limit: int = 5
    ) -> list[Hit]:
        """Rank current notes. Recheck winners after scoring, newest first on ties."""
        _string(scope)
        _string(query)
        versions = _sources(revisions)
        if type(limit) is not int or not 1 <= limit <= MAX_NOTES:
            raise ValueError(f"Expected a limit between 1 and {MAX_NOTES}")
        terms = _features(query)
        if not versions or not any(terms):
            return []
        with self._connection() as db:
            ids = self._eligible(db, scope, versions)
            if not ids:
                return []
            # Read text only for permitted sources on this snapshot.
            marks = ",".join("?" for _ in ids)
            candidates = db.execute(
                f"""SELECT id,name,body,source,revision FROM yard_notes
                    WHERE scope=? AND id IN ({marks}) ORDER BY id DESC""",
                (scope, *ids),
            ).fetchall()

        ranked = [(_score(terms, row[2]), row) for row in candidates]
        ranked.sort(key=lambda pair: pair[0], reverse=True)
        # A deletion, replacement or timeout can land while ranking. AUTOINCREMENT
        # prevents a forgotten row's ID from being handed to a new note.
        with self._connection() as db:
            live = self._eligible(db, scope, versions)
        return [Hit(*row[1:]) for score, row in ranked if score > 0 and row[0] in live][:limit]

    def forget(self, scope: str, key: str) -> bool:
        """Remove just this owner's key. Return whether a row was deleted."""
        _string(scope)
        _string(key)
        with self._connection(write=True) as db:
            result = db.execute("DELETE FROM yard_notes WHERE scope=? AND name=?", (scope, key))
            return result.rowcount == 1
