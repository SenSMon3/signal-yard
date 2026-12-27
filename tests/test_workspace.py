"""Exercise the same visibility rules through discovery, reads and citations."""

import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from signal_yard import workspace
from signal_yard.workspace import ToolError, Workspace


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.parent = Path(temp.name)
        self.root = self.parent / "project"
        self.root.mkdir()
        self.tools = Workspace(self.root)

    def write(self, path, content):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        return file

    def read(self, path, start=1, end=10):
        return self.tools.run("read", {"path": path, "start": start, "end": end})

    def search(self, query):
        return self.tools.run("search", {"query": query})

    def test_literal_search_and_inclusive_lines(self):
        path = "docs/指南.md"
        self.write(path, "\ufeffIntro\r\n  Café.*(1) 测试\r\nCafé---1\r\n")
        self.write("README", "Introduction")
        self.assertEqual(
            self.tools.run("list", {}), {"paths": ["README", path], "truncated": False}
        )
        hit = {"path": path, "line": 2, "text": "  Café.*(1) 测试"}
        self.assertEqual(self.search("CAFÉ.*(1)"), {"matches": [hit], "truncated": False})
        self.assertEqual(self.search("测试")["matches"], [hit])
        self.assertEqual(
            self.read(path, 2, 30),
            {
                "path": path,
                "lines": [{"line": 2, "text": hit["text"]}, {"line": 3, "text": "Café---1"}],
                "truncated": False,
            },
        )
        self.assertEqual(self.read(path, 1, 1)["lines"], [{"line": 1, "text": "Intro"}])
        with self.assertRaises(ToolError):
            self.read(path, 4)

    def test_citations_are_literal_and_rechecked(self):
        file = self.write("readme.md", "First line\n  Exact text\n")
        cite = {"path": "readme.md", "line": 2, "quote": "  Exact"}
        self.assertEqual(self.tools.verify(cite), cite)
        for invalid in [
            None,
            {},
            {**cite, "hidden": True},
            {**cite, "line": True},
            {**cite, "line": 3},
            {**cite, "line": 0},
            {**cite, "quote": "exact"},
            {**cite, "quote": " "},
            {**cite, "quote": "line\n  Exact"},
            {**cite, "quote": "x" * 501},
        ]:
            with self.subTest(citation=invalid), self.assertRaises(ToolError):
                self.tools.verify(invalid)
        file.write_text("First line\nRevised text", encoding="utf-8")
        with self.assertRaises(ToolError):
            self.tools.verify(cite)

    def test_citations_count_physical_lines_and_preserve_unicode_separators(self):
        path = "labels.json"
        source = '{\r\n  "label": "A\u2028B\u2029C",\r  "count": 1\n}\n'
        self.write(path, source)
        lines = self.read(path)["lines"]
        self.assertEqual(len(lines), 4)
        self.assertEqual(self.search("count")["matches"][0]["line"], 3)
        self.tools.verify({"path": path, "line": 2, "quote": "A\u2028B\u2029C"})
        with self.assertRaises(ToolError):
            self.tools.verify({"path": path, "line": 3, "quote": "B"})

    def assert_inaccessible(self, path):
        with self.assertRaises(ToolError):
            self.read(path)
        with self.assertRaises(ToolError):
            self.tools.verify({"path": path, "line": 1, "quote": "sample"})

    def test_no_aliases_or_path_traversal(self):
        (self.parent / "outside.txt").write_text("sample", encoding="utf-8")
        self.write("docs/a.txt", "sample")
        for path in [
            "",
            None,
            "../outside.txt",
            "./docs/a.txt",
            "docs/../docs/a.txt",
            "docs//a.txt",
            str(self.root / "docs/a.txt"),
            "/docs/a.txt",
            r"docs\a.txt",
            r"C:\secret.txt",
            r"\\share\file.txt",
            "docs/a.txt:data",
            "docs/a.txt.",
            "docs/a.txt ",
            "docs/a.txt\0",
            "NUL.txt",
            "LPT1.txt",
            "CON .txt",
            "TEMP~1.TXT",
            "missing.py",
        ]:
            with self.subTest(path=path):
                self.assert_inaccessible(path)

    def test_invalid_root_never_defaults_to_working_directory(self):
        for root in ("", None, "bad\0root", self.root / "missing", self.write("file.md", "text")):
            with self.subTest(root=root), self.assertRaises(ToolError):
                Workspace(root)

    def test_discovery_and_direct_access_exclude_sensitive_and_nontext_files(self):
        files = {
            ".env": "sample",
            ".git/history.txt": "sample",
            "private-key.txt": "sample",
            "credentials.json": "sample",
            "Secrets/notes.md": "sample",
            "data.key.txt": "sample",
            "config.json": '{"token":"sample"}',
            "config.txt": "API_KEY=sample",
            "example.yaml": "password: sample",
            "disguised.md": "sample\n-----BEGIN OPENSSH PRIVATE KEY-----",
            "binary.txt": b"sample\x00",
            "invalid.txt": b"sample\xff",
            "terminal.txt": b"sample\x1b[31m",
            "icon.png": "sample",
            "archive.zip": "sample",
            "oversize.py": b"sample" + b"x" * workspace.MAX_FILE_BYTES,
        }
        for name, data in files.items():
            self.write(name, data)
            with self.subTest(path=name):
                self.assert_inaccessible(name)
        self.assertEqual(self.tools.run("list", {})["paths"], [])
        self.assertEqual(self.search("sample")["matches"], [])

    def test_link_and_hidden_attributes_on_any_platform(self):
        # Exercise Windows reparse-point flags even on non-Windows CI.
        folder = self.write("folder/a.md", "sample").parent.resolve()
        lstat = Path.lstat
        for mode, flags in [
            (stat.S_IFLNK, 0),
            (stat.S_IFDIR, stat.FILE_ATTRIBUTE_HIDDEN),
            (stat.S_IFDIR, stat.FILE_ATTRIBUTE_REPARSE_POINT),
            (stat.S_IFDIR, stat.FILE_ATTRIBUTE_SYSTEM),
        ]:

            def observed(path, *, mode=mode, flags=flags):
                if path == folder:
                    return SimpleNamespace(st_mode=mode, st_file_attributes=flags)
                return lstat(path)

            with self.subTest(flags=flags), patch.object(Path, "lstat", observed):
                self.assert_inaccessible("folder/a.md")
                self.assertEqual(self.tools.run("list", {})["paths"], [])
                self.assertEqual(self.search("sample")["matches"], [])

    def test_cloud_key_assignments_and_urls_with_passwords_are_excluded(self):
        cases = {
            "a.yaml": "aws_secret_access_key: sample",
            "b.json": '{"SecretAccessKey":"sample"}',
            "c.ini": "AWS_SECRET_ACCESS_KEY = sample",
            "d.toml": 'DATABASE_URL = "postgresql://app:sample@db.invalid/app"',
            "e.py": 'url = "redis://:sample@db.invalid"',
        }
        for path, value in cases.items():
            with self.subTest(path=path):
                self.write(path, value)
                self.assert_inaccessible(path)
        self.write(
            "safe.md", "Set AWS_SECRET_ACCESS_KEY externally.\npostgres://db.invalid:5432/db"
        )
        self.assertEqual(self.tools.run("list", {})["paths"], ["safe.md"])
        self.assertEqual(self.search("sample")["matches"], [])

    def test_reject_links_to_files_and_directories(self):
        other = self.parent / "outside"
        other.mkdir()
        target = other / "sample.txt"
        target.write_text("sample", encoding="utf-8")
        try:
            (self.root / "file.txt").symlink_to(target)
            (self.root / "folder").symlink_to(other, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation unavailable")
        with self.assertRaises(ToolError):
            Workspace(self.root / "folder")
        self.assert_inaccessible("file.txt")
        self.assert_inaccessible("folder/sample.txt")
        self.assertEqual(self.tools.run("list", {})["paths"], [])
        self.assertEqual(self.search("sample")["matches"], [])

    def test_reject_hard_links(self):
        other = self.parent / "target.txt"
        other.write_text("sample", encoding="utf-8")
        try:
            os.link(other, self.root / "alias.txt")
        except OSError:
            self.skipTest("hard link creation unavailable")
        self.assert_inaccessible("alias.txt")
        self.assertEqual(self.search("sample")["matches"], [])

    def test_tool_argument_grammar(self):
        self.write("a.txt", "hello\n" * 90)
        for start, end in [(False, 1), (1, True), (1.0, 2), (0, 1), (2, 1), (1, 81)]:
            with self.subTest(start=start, end=end), self.assertRaises(ToolError):
                self.read("a.txt", start, end)
        for tool, args in [
            ("list", {"path": "a.txt"}),
            ("search", None),
            ("search", {}),
            ("search", {"query": "\t "}),
            ("search", {"query": "bad\nquery"}),
            ("search", {"query": "a" * 201}),
            ("read", {"path": "a.txt"}),
            ("write", {"path": "a.txt"}),
            ("shell", {}),
            ([], {}),
        ]:
            with self.subTest(tool=tool, args=args), self.assertRaises(ToolError):
                self.tools.run(tool, args)
        self.assertEqual(len(self.read("a.txt", 1, 80)["lines"]), 80)

    def test_truncate_results_without_fabricating_quotes(self):
        line = "x" * 800 + "Target"
        self.write("a.md", line + "\nTarget\n" * workspace.MAX_MATCHES)
        read = self.read("a.md", 1, 1)
        self.assertTrue(read["truncated"])
        self.assertEqual(len(read["lines"][0]["text"]), workspace.MAX_LINE_CHARS)
        result = self.search("target")
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["matches"]), workspace.MAX_MATCHES)
        snippet = result["matches"][0]["text"]
        self.assertIn("Target", snippet)
        self.assertIn(snippet, line)
        self.assertLessEqual(len(snippet), workspace.MAX_LINE_CHARS)
        self.tools.verify({"path": "a.md", "line": 1, "quote": snippet})

    def test_work_limits_apply_even_when_nothing_matches(self):
        for name in ("x.md", "y.md", "z.md"):
            self.write(name, "contents")
        for limit in ("MAX_FILES", "MAX_ENTRIES"):
            with self.subTest(limit=limit), patch.object(workspace, limit, 2):
                self.assertTrue(self.search("absent")["truncated"])
                self.assertEqual(len(self.tools.run("list", {})["paths"]), 2)
        path = "dir/" * workspace.MAX_DEPTH + "note.md"
        self.write(path, "sample")
        self.assert_inaccessible(path)
        self.assertEqual(self.search("sample"), {"matches": [], "truncated": True})

    def test_unicode_casefold_expansion_does_not_shift_the_excerpt(self):
        line = "ß" * 1000 + "Straße " + "x" * 800
        self.write("notes.md", line)
        snippet = self.search("STRASSE")["matches"][0]["text"]
        self.assertIn("Straße", snippet)
        self.assertIn(snippet, line)
