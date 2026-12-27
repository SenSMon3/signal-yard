import hashlib
import os
import tempfile
import unittest
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from signal_yard import skills
from signal_yard.fixture.exports import FILE_TTL, LINK_TTL
from signal_yard.skills import MAX_SKILL_BYTES, MAX_SKILLS, SkillCatalog, SkillError


def document(name="review", description="Review an invoice.", body="Check the total."):
    return f"---\nname: {name}\ndescription: {description}\n---\n\n{body}\n".encode()


class SkillsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "packs"
        self.file = self.put("review")

    def put(self, name, data=None):
        path = self.root / name / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(document(name) if data is None else data)
        return path

    def test_bundled_instructions_match_the_expiry_fixture_and_retry_rules(self):
        catalog = SkillCatalog.bundled()
        self.assertEqual([s.name for s in catalog.list()], ["link-expiry", "retry-budget"])
        link = catalog.activate("link-expiry").instructions
        self.assertIn(f"{FILE_TTL.days} days", link)
        self.assertIn(f"{LINK_TTL // timedelta(hours=1)} hours", link)
        self.assertIn("min(file_remaining, link_ttl)", link)
        retry = catalog.activate("retry-budget").instructions
        for part in ("401", "429", "503", "Retry-After", "strictly before", "human"):
            self.assertIn(part, retry)

    def test_discovery_retains_only_metadata_and_activation_opens_one_file(self):
        self.put("other", document("other", body="Keep this separate."))
        catalog = SkillCatalog(self.root)
        other, item = catalog.list()
        self.assertEqual(other.name, "other")
        self.assertEqual(
            asdict(item),
            {
                "name": "review",
                "description": "Review an invoice.",
                "revision": hashlib.sha256(document()).hexdigest(),
                "size": len(document()),
            },
        )
        self.assertNotIn("Check the total.", repr(vars(catalog)))
        with patch.object(skills, "_read", wraps=skills._read) as read:
            active = catalog.activate("review", revision=item.revision)
            self.assertEqual(read.call_count, 1)
        self.assertEqual(active.instructions, "Check the total.")
        self.assertNotIn(active.instructions, repr(active))

    def test_allowlist_filters_before_reading_and_is_frozen(self):
        self.put("other", b"not a skill")
        allowed = {"review"}
        catalog = SkillCatalog(self.root, allowed=allowed)
        allowed.add("other")
        catalog.verify()
        self.assertEqual([i.name for i in catalog.list()], ["review"])
        with self.assertRaisesRegex(SkillError, "unknown"):
            catalog.activate("other")
        with self.assertRaisesRegex(SkillError, "unknown"):
            SkillCatalog(self.root, allowed={"typo"})
        self.assertEqual(SkillCatalog(self.root, allowed=set()).list(), ())

    def test_selector_cannot_supply_paths_and_misses_do_no_io(self):
        catalog = SkillCatalog(self.root)
        with patch.object(skills, "_read") as read:
            for name in ["../review", r"..\review", "", "REVIEW", str(self.file), None, []]:
                with self.subTest(name=name), self.assertRaisesRegex(SkillError, "unknown"):
                    catalog.activate(name)
            with self.assertRaisesRegex(SkillError, "changed"):
                catalog.activate("review", revision="incorrect")
            read.assert_not_called()

    def test_same_size_same_timestamp_edit_never_reaches_the_caller(self):
        catalog = SkillCatalog(self.root)
        info = self.file.stat()
        self.file.write_bytes(document().replace(b"total", b"price"))
        os.utime(self.file, ns=(info.st_atime_ns, info.st_mtime_ns))
        with self.assertRaisesRegex(SkillError, "^changed$"):
            catalog.activate("review")
        self.assertEqual(
            SkillCatalog(self.root).activate("review").instructions, "Check the price."
        )

    def test_scripts_and_nested_resources_are_refused_even_after_discovery(self):
        catalog = SkillCatalog(self.root)
        (self.file.parent / "scripts").mkdir()
        with self.assertRaisesRegex(SkillError, "^unsafe$"):
            catalog.activate("review")
        with self.assertRaisesRegex(SkillError, "^unsafe$"):
            SkillCatalog(self.root)

    def test_markdown_is_returned_as_inert_text(self):
        marker = self.root.parent / "marker"
        body = f"[details](../other/SKILL.md)\n\n~~~python\nopen({str(marker)!r}, 'w')\n~~~"
        self.file.write_bytes(document(body=body))
        self.assertEqual(SkillCatalog(self.root).activate("review").instructions, body)
        self.assertFalse(marker.exists())

    def test_malformed_or_sensitive_input_never_appears_in_errors(self):
        for data in (
            document("mismatch"),
            document(description=""),
            document(description="A" * 1025),
            document(description="!tag value"),
            document(description="Use this: now"),
            document(description="*shared"),
            document(description="|"),
            document(description="null"),
            document(description='"broken'),
            document(description="First\nsecond"),
            document(body=" "),
            document(body="Token: example-password"),
            document().replace(b"description", b"name"),
            document().replace(b"description", b"allowed-tools"),
            document().replace(b"name:", b"allowed-tools: Shell\nname:"),
            document() + b"\0",
            document() + b"\xff",
        ):
            with self.subTest(data=data):
                self.file.write_bytes(data)
                with self.assertRaisesRegex(SkillError, "^(invalid|unsafe)$"):
                    SkillCatalog(self.root)

    def test_quoted_colon_chinese_and_crlf_keep_raw_byte_revision(self):
        text = document(description='"Invoice: 付款 #42"', body="核对总额。").replace(
            b"\n", b"\r\n"
        )
        self.file.write_bytes(text)
        catalog = SkillCatalog(self.root)
        (item,) = catalog.list()
        self.assertEqual(item.description, "Invoice: 付款 #42")
        self.assertEqual(item.revision, hashlib.sha256(text).hexdigest())
        self.assertEqual(catalog.activate("review").instructions, "核对总额。")

    def test_canonical_names_and_exact_filename(self):
        for name in ("UPPER", "-before", "after-", "two--dashes", ".hidden", "x" * 65):
            with self.subTest(name=name):
                path = self.put(name)
                with self.assertRaisesRegex(SkillError, "^invalid$"):
                    SkillCatalog(self.root)
                path.unlink()
                path.parent.rmdir()
        self.file.rename(self.file.with_name("skill.md"))
        with self.assertRaisesRegex(SkillError, "^unsafe$"):
            SkillCatalog(self.root)

    def test_byte_and_count_limits_apply_before_disclosure(self):
        self.file.write_bytes(document().ljust(MAX_SKILL_BYTES, b"x"))
        catalog = SkillCatalog(self.root)
        self.assertEqual(len(catalog.list()), 1)
        self.file.write_bytes(document().ljust(MAX_SKILL_BYTES + 1, b"x"))
        with self.assertRaisesRegex(SkillError, "^limit$"):
            catalog.activate("review")
        with self.assertRaisesRegex(SkillError, "^limit$"):
            SkillCatalog(self.root)
        self.file.write_bytes(document())
        for i in range(MAX_SKILLS):
            self.put(f"case-{i}")
        with patch.object(skills, "_read") as read, self.assertRaisesRegex(SkillError, "^limit$"):
            SkillCatalog(self.root)
        read.assert_not_called()

    def test_root_must_be_explicit(self):
        for path in ("", None, " ", "a\x00b", self.root / "..", self.file, self.root / "missing"):
            with self.subTest(path=path), self.assertRaises(SkillError):
                SkillCatalog(path)

    def test_hardlink_added_after_discovery_is_rejected(self):
        catalog = SkillCatalog(self.root)
        try:
            (self.root.parent / "copy").hardlink_to(self.file)
        except OSError:
            self.skipTest("This host does not permit hard links")
        with self.assertRaisesRegex(SkillError, "^unsafe$"):
            catalog.activate("review")

    def test_file_directory_and_ancestor_symlinks(self):
        catalog = SkillCatalog(self.root)
        target = self.file.rename(self.root.parent / "outside")
        try:
            self.file.symlink_to(target)
        except OSError:
            self.skipTest("This host does not permit symlinks")
        with self.assertRaisesRegex(SkillError, "^unsafe$"):
            catalog.activate("review")
        self.file.unlink()
        target.rename(self.file)
        other = self.file.parent.rename(self.root.parent / "external")
        self.file.parent.symlink_to(other, target_is_directory=True)
        with self.assertRaisesRegex(SkillError, "^unsafe$"):
            catalog.activate("review")
        self.file.parent.unlink()
        other.rename(self.file.parent)
        alias = self.root.parent / "alias"
        alias.symlink_to(self.root.parent, target_is_directory=True)
        with self.assertRaisesRegex(SkillError, "^unsafe$"):
            SkillCatalog(alias / self.root.name)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "Requires POSIX FIFOs")
    def test_non_regular_file_does_not_block(self):
        self.file.unlink()
        os.mkfifo(self.file)
        with self.assertRaisesRegex(SkillError, "^unsafe$"):
            SkillCatalog(self.root)
