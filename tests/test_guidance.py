import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from signal_yard.guidance import CHOICE_TTL, select_active
from signal_yard.memory import Memory
from signal_yard.model import ModelError
from signal_yard.skills import SkillCatalog, SkillError

QUESTION = "File #41390 has 6 hours left. When does the link expire?"
ENDPOINT = "http://127.0.0.1:11434/v1/chat/completions"


class GuidanceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.now = 100
        self.db = Memory(self.root / "notes.sqlite", clock=lambda: self.now)
        self.catalog = SkillCatalog.bundled()
        self.choose = Mock(return_value="link-expiry")

    def run_choice(self, **options):
        args = {
            "question": QUESTION,
            "catalog": self.catalog,
            "memory": self.db,
            "scope": "alice",
            "model": "local-v1",
            "endpoint": ENDPOINT,
            "chooser": self.choose,
        }
        return select_active(**{**args, **options})

    def test_restart_reuses_only_the_choice_without_storing_the_prompt_or_instructions(self):
        first = self.run_choice()
        self.assertFalse(first.cached)
        self.choose.assert_called_once_with(
            QUESTION, self.catalog.list(), model="local-v1", endpoint=ENDPOINT, timeout=20
        )
        reopened = Memory(self.db.path, clock=lambda: self.now)
        second = self.run_choice(memory=reopened, catalog=SkillCatalog.bundled())
        self.assertEqual(second.skill, first.skill)
        self.assertTrue(second.cached)
        self.choose.assert_called_once()
        self.assertNotIn(QUESTION.encode(), self.db.path.read_bytes())
        self.assertNotIn(first.skill.instructions.encode(), self.db.path.read_bytes())
        with closing(sqlite3.connect(self.db.path)) as db:
            (row,) = db.execute("SELECT name, source, body, revision FROM yard_notes")
        for value in ("41390", "6 hours", "file_ttl", ENDPOINT, "local-v1"):
            self.assertNotIn(value, repr(row))

    def test_similar_questions_models_endpoints_and_scopes_miss_even_when_names_match(self):
        self.run_choice()
        for changed in (
            {"question": QUESTION.replace("6 hours", "5 hours")},
            {"question": QUESTION + " "},
            {"question": QUESTION.lower()},
            {"scope": "Alice"},
            {"model": "local-v2"},
            {"endpoint": ENDPOINT.replace("11434", "11435")},
            {"catalog": SkillCatalog.bundled(allowed={"link-expiry"})},
        ):
            with self.subTest(changed=changed):
                self.assertFalse(self.run_choice(**changed).cached)
                self.assertTrue(self.run_choice(**changed).cached)
        self.assertEqual(self.choose.call_count, 8)
        self.assertTrue(self.run_choice().cached)

    def test_expiry_is_not_extended_on_read(self):
        self.run_choice()
        self.now += CHOICE_TTL - 1
        self.assertTrue(self.run_choice().cached)
        self.now += 1
        self.assertFalse(self.run_choice().cached)
        self.assertEqual(self.choose.call_count, 2)

    def test_expiry_between_inspect_and_search_is_a_miss(self):
        self.run_choice()
        search = self.db.search

        def expire(*args, **kwargs):
            self.now += CHOICE_TTL
            return search(*args, **kwargs)

        with patch.object(self.db, "search", side_effect=expire):
            self.assertFalse(self.run_choice().cached)
        self.assertEqual(self.choose.call_count, 2)

    def test_abstention_empty_catalog_and_undeclared_name_are_never_cached(self):
        self.assertIsNone(self.run_choice(catalog=SkillCatalog.bundled(allowed=set())))
        self.choose.assert_not_called()
        self.choose.return_value = None
        self.assertIsNone(self.run_choice())
        self.choose.return_value = "../other"
        with self.assertRaisesRegex(SkillError, "^unknown$"):
            self.run_choice()
        with closing(sqlite3.connect(self.db.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM yard_notes").fetchone(), (0,))

    def test_default_chooser_uses_only_metadata_and_ignores_injected_cache(self):
        self.run_choice()
        with patch("signal_yard.selector.select_skill", return_value="retry-budget") as model:
            selected = self.run_choice(chooser=None)
            self.assertFalse(selected.cached)
            self.assertEqual(selected.skill.name, "retry-budget")
            self.assertTrue(self.run_choice(chooser=None).cached)
            model.assert_called_once_with(
                QUESTION, self.catalog.list(), endpoint=ENDPOINT, model="local-v1", timeout=20
            )
            with self.assertRaises(ModelError):
                self.run_choice(chooser=None, endpoint="https://example.invalid")
        self.assertEqual(self.run_choice().skill.name, "link-expiry")

    def test_changed_or_competing_instructions_require_a_fresh_catalog(self):
        packs = self.root / "skills"
        for name in ("link-expiry", "other"):
            path = packs / name / "SKILL.md"
            path.parent.mkdir(parents=True)
            path.write_bytes(
                f"---\nname: {name}\ndescription: Check the file.\n---\nLook.".encode()
            )
        self.catalog = SkillCatalog(packs)
        self.run_choice()
        for name in ("other", "link-expiry"):
            with self.subTest(name=name):
                path = packs / name / "SKILL.md"
                path.write_bytes(path.read_bytes().replace(b"Look.", b"Ask!!"))
                with self.assertRaisesRegex(SkillError, "^changed$"):
                    self.run_choice()
                self.catalog = SkillCatalog(packs)
                self.assertFalse(self.run_choice().cached)
        self.assertEqual(self.choose.call_count, 3)

    def test_a_tampered_note_cannot_redirect_activation(self):
        self.run_choice()
        for field, new_value in (
            ("source", "skill/retry-budget"),
            ("body", "skill forged"),
            ("body", "unrelated"),
            ("revision", "v2"),
        ):
            with self.subTest(field=field), closing(sqlite3.connect(self.db.path)) as db:
                original = db.execute(f"SELECT {field} FROM yard_notes").fetchone()[0]
                db.execute(f"UPDATE yard_notes SET {field}=?", (new_value,))
                db.commit()
                with self.assertRaisesRegex(SkillError, "^changed$"):
                    self.run_choice()
                db.execute(f"UPDATE yard_notes SET {field}=?", (original,))
                db.commit()
        self.choose.assert_called_once()

    def test_invalid_inputs_never_reach_a_chooser(self):
        for options in (
            {"question": ""},
            {"question": "x" * 4097},
            {"question": "broken\0data"},
            {"timeout": float("nan")},
            {"timeout": True},
            {"scope": " "},
        ):
            with self.subTest(options=options), self.assertRaises(SkillError):
                self.run_choice(**options)
        self.choose.assert_not_called()
