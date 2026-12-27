import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import patch

from signal_yard import memory
from signal_yard.memory import MAX_NOTES, Hit, Memory

OLD = {"returns.md": "v1"}
CURRENT = {"returns.md": "v2"}


class MemoryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "notes.sqlite"
        self.now = 100.0
        self.notes = Memory(self.path, clock=lambda: self.now)

    def put(self, key, text="return label", *, owner="alice", revision="v2", **options):
        return self.notes.remember(
            owner, key, text, source="returns.md", revision=revision, **options
        )

    def state(self, key="window", revisions=CURRENT):
        return self.notes.inspect("alice", key, revisions=revisions)

    def search(self, query="return label", *, owner="alice", revisions=CURRENT, **options):
        return self.notes.search(owner, query, revisions=revisions, **options)

    def test_same_day_policy_change_and_restart(self):
        self.put("window", "Return within 30 days", revision="v1")
        self.assertEqual(self.state(revisions=OLD), "current")
        self.assertEqual(self.state(), "stale")
        self.assertEqual(self.state(revisions={}), "stale")
        self.assertEqual(self.search("30", revisions={}), [])
        self.assertEqual(self.search("30"), [])
        self.assertTrue(self.put("window", "Return within 14 days", if_revision="v1"))
        self.assertFalse(self.put("window", "delayed refresh", if_revision="v1"))
        self.assertEqual(self.search("30", revisions=OLD), [])
        reopened = Memory(self.path)
        hits = reopened.search("alice", "return", revisions=CURRENT)
        self.assertEqual(hits, [Hit("window", "Return within 14 days", "returns.md", "v2")])
        self.assertNotIn("14 days", repr(hits))

    def test_unlisted_stale_and_expired_bodies_never_loaded(self):
        self.put("window", "private", revision="v1")
        self.put("expired", ttl=1)
        self.put("elsewhere", owner="bob")
        self.now += 1
        connect = sqlite3.connect

        def guarded(*args, **kwargs):
            db = connect(*args, **kwargs)

            def check(action, table, field, *_):
                if action == sqlite3.SQLITE_READ and table == "yard_notes" and field == "body":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            db.set_authorizer(check)
            return db

        with patch.object(memory.sqlite3, "connect", guarded):
            self.assertEqual(self.state(), "stale")
            self.assertEqual(self.state("expired"), "expired")
            self.assertEqual(self.search("private"), [])
            self.assertEqual(self.search(revisions={"another.md": "v1"}), [])
            with self.assertRaises(sqlite3.DatabaseError):
                self.search("private", revisions=OLD)

    def test_exact_owner_filter_before_ranking_and_deletion(self):
        self.put("window", "return label for alice")
        for owner in ("ALICE", "ａｌｉｃｅ", "O'Neil", "bob"):
            self.put("window", "return label", owner=owner)
            self.assertEqual(self.search(owner=owner)[0].text, "return label")
        self.assertEqual(self.search(limit=1)[0].text, "return label for alice")
        self.assertTrue(self.notes.forget("alice", "window"))
        self.assertFalse(self.notes.forget("alice", "window"))
        self.assertEqual(self.search(), [])
        self.assertEqual(self.state(), "missing")
        self.assertEqual(self.search(owner="bob")[0].text, "return label")

    def test_expiry_boundary_and_collection(self):
        self.put("window", ttl=0.5)
        self.put("free")
        self.now += 0.499
        self.assertEqual(self.state(), "current")
        self.now = 100.5
        self.assertEqual(self.state(), "expired")
        self.assertEqual([hit.key for hit in self.search()], ["free"])
        self.put("one", owner="bob")
        self.assertEqual(self.state(), "expired")
        self.assertFalse(self.put("window", if_revision="v2"))
        self.assertEqual(self.state(), "expired")
        self.put("another")
        self.assertEqual(self.state(), "missing")

    def test_compare_requires_same_source(self):
        self.put("window")
        self.assertFalse(
            self.notes.remember(
                "alice", "window", "new", source="other.md", revision="v3", if_revision="v2"
            )
        )
        self.assertEqual(self.state(), "current")

    def test_chinese_and_english_partial_words(self):
        self.put("policy", "退货须在14天内申请。请保留面单。")
        self.put("tracking", "发货后可以在订单页跟踪物流。")
        self.put("parcel", "Returning a parcel")
        self.assertEqual([hit.key for hit in self.search("退货期限")], ["policy"])
        self.assertEqual([hit.key for hit in self.search("ＰＡＲＣＥＬ")], ["parcel"])
        self.assertEqual([hit.key for hit in self.search("returns")], ["parcel"])
        self.assertEqual([hit.key for hit in self.search("面")], ["policy"])
        self.assertEqual(self.search("４"), [])
        self.assertEqual(self.search("?..."), [])

    def test_exact_words_and_ties(self):
        self.put("one")
        self.put("two")
        self.put("three", "label returns")
        self.assertEqual([hit.key for hit in self.search(limit=2)], ["two", "one"])
        self.put("one")
        self.assertEqual([hit.key for hit in self.search()], ["one", "two", "three"])

    def test_keep_most_recent_writes_only_in_this_scope(self):
        self.put("first", owner="bob")
        for i in range(MAX_NOTES):
            self.put(str(i))
        self.put("0")
        self.put("overflow")
        self.assertEqual(self.state("0"), "current")
        self.assertEqual(self.state("1"), "missing")
        self.assertEqual(len(self.search(limit=MAX_NOTES)), MAX_NOTES)
        self.assertEqual(self.search(owner="bob")[0].key, "first")

    def test_invalid_ttl_cannot_replace_note(self):
        self.put("window", "return label v2")
        for ttl in (0, 1e-25, -1, False, "1", 10**400, float("inf"), float("nan")):
            with self.subTest(ttl=ttl), self.assertRaises(ValueError):
                self.put("window", "bad update", ttl=ttl)
        self.assertEqual(self.search()[0].text, "return label v2")
        self.now = float("nan")
        with self.assertRaises(ValueError):
            self.search()

    def test_invalid_inputs_have_bounded_errors(self):
        for value in ("", " ", "x\0", "\ud800", False, None, "a" * 513):
            with self.subTest(value=value):
                for call in (
                    lambda value=value: self.put(value),
                    lambda value=value: self.put("k", owner=value),
                    lambda value=value: self.search(value),
                    lambda value=value: self.search(revisions={"returns.md": value}),
                    lambda value=value: self.notes.forget(value, "k"),
                ):
                    with self.assertRaises(ValueError):
                        call()
        with self.assertRaises(ValueError) as error:
            self.put("window", "private" + "退" * 1366)
        self.assertNotIn("private", str(error.exception))
        for limit in (False, 0, 1.0, MAX_NOTES + 1):
            with self.assertRaises(ValueError):
                self.search(limit=limit)
        with self.assertRaises(ValueError):
            self.search(revisions=None)
        with self.assertRaises(ValueError):
            Memory(":memory:")

    def test_only_one_worker_can_refresh_same_revision(self):
        self.put("window", revision="v1")
        ready = Barrier(6, timeout=5)

        def refresh(index):
            ready.wait()
            return self.put("window", f"return label {index}", if_revision="v1")

        with ThreadPoolExecutor(6) as pool:
            refreshed = list(pool.map(refresh, range(6)))
        self.assertEqual(sum(refreshed), 1)
        self.assertEqual(self.search()[0].text, f"return label {refreshed.index(True)}")

    def test_ttl_starts_after_sqlite_writer_wait(self):
        opening = Event()
        connect = sqlite3.connect

        def noticed(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.set_trace_callback(lambda sql: opening.set() if sql == "BEGIN IMMEDIATE" else None)
            return db

        with ThreadPoolExecutor(1) as pool, closing(connect(self.path)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            with patch.object(memory.sqlite3, "connect", noticed):
                result = pool.submit(self.put, "window", ttl=1)
                self.assertTrue(opening.wait(5))
                self.now += 2
                writer.commit()
                self.assertTrue(result.result(5))
        self.assertEqual(self.state(), "current")
        self.now += 1
        self.assertEqual(self.state(), "expired")

    def test_dropped_and_expired_notes_never_confuse_a_reused_key(self):
        self.put("keep", "return label elsewhere")
        self.put("soon", ttl=1)
        self.put("last", "return label old")
        started, resume = Event(), Event()
        score = memory._score

        def pause(terms, text):
            started.set()
            if not resume.wait(5):
                raise TimeoutError("scorer blocked")
            return score(terms, text)

        with ThreadPoolExecutor(1) as pool, patch.object(memory, "_score", pause):
            result = pool.submit(self.search, limit=1)
            try:
                self.assertTrue(started.wait(5))
                self.assertTrue(self.notes.forget("alice", "last"))
                self.put("last", "return label new")
                self.now += 1
            finally:
                resume.set()
            self.assertEqual([row.key for row in result.result(5)], ["keep"])
        self.assertEqual(self.search()[0].text, "return label new")
