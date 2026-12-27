"""Bounded text tools for a small, curated directory.

Treat the tree as trusted and stable while a call is in progress. Name and
content filters catch common mistakes, but cannot reliably identify secrets.
"""

from __future__ import annotations

import os
import re
import stat
from itertools import islice
from pathlib import Path

from .bounds import inspect_rule

MAX_ENTRIES = 1024
MAX_FILES = 128
MAX_FILE_BYTES = 128 * 1024
MAX_DEPTH = 8
MAX_PATH_CHARS = 240
MAX_LINES = 80
MAX_LINE_CHARS = 500
MAX_MATCHES = 20
MAX_QUERY = 200
MAX_QUOTE = MAX_LINE_CHARS

_TEXT_TYPES = frozenset(
    [
        "c",
        "cc",
        "cpp",
        "cs",
        "css",
        "csv",
        "go",
        "h",
        "hpp",
        "html",
        "ini",
        "java",
        "js",
        "json",
        "jsx",
        "kt",
        "lua",
        "md",
        "mdx",
        "mjs",
        "php",
        "ps1",
        "py",
        "pyi",
        "rb",
        "rs",
        "rst",
        "scala",
        "sh",
        "sql",
        "swift",
        "toml",
        "ts",
        "tsx",
        "txt",
        "vue",
        "xml",
        "yaml",
        "yml",
    ]
)
_TEXT_NAMES = {"dockerfile", "license", "makefile", "notice", "readme"}
_DEVICE = re.compile(r"(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(?: *\.|$)")
_PRIVATE = re.compile(
    r"secret|credential|password|passwd|(?:private|api|access)[_-]?key|"
    r"(?:^|[._-])(?:env|tokens?|keys?|auth|netrc|pem|pfx|p12|id_rsa|id_ed25519)(?:[._-]|$)"
)
_SENSITIVE_TEXT = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|"
    r"\b(?:gh[pousr]_|github_pat_|sk-)[A-Za-z0-9_-]{16,}|"
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|"
    r"(?i:\bBearer[ \t]+[A-Za-z0-9._~-]{16,})|"
    r"""(?i:secret[_-]?access[_-]?key["']?[ \t]*[:=][ \t]*\S)|"""
    r"""://[^\s:/?#@"']*:[^\s/?#@"']+@|"""
    r"""(?i:(?:password|passwd|secret|api[_-]?key|token)["']?[ \t]*[:=][ \t]*["'][^"'\r\n])|"""
    r"(?m:^[ \t]*[A-Z_]*(?:PASSWORD|PASSWD|SECRET|API[_-]?KEY|TOKEN)[ \t]*=[ \t]*\S)"
)
_SENSITIVE_SETTING = re.compile(
    r"(?im)^[ \t]*[\w-]*(?:password|passwd|secret|api[_-]?key|token)[ \t]*[:=][ \t]*\S"
)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]")


class ToolError(ValueError):
    """A request or document falls outside the text tools' scope."""


def _safe_path(path: str) -> bool:
    if not isinstance(path, str) or not 0 < len(path) <= MAX_PATH_CHARS:
        return False
    if not path.isprintable() or any(c in path for c in '\\:*?"<>|~'):
        return False
    parts = path.casefold().split("/")
    return len(parts) <= MAX_DEPTH and all(
        part
        and not part.startswith(".")
        and part == part.strip()
        and not part.endswith(".")
        and not _PRIVATE.search(part)
        and not _DEVICE.match(part)
        for part in parts
    )


def _text_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1].casefold()
    _, dot, suffix = name.rpartition(".")
    return name in _TEXT_NAMES or (dot == "." and suffix in _TEXT_TYPES)


def _visible(info: os.stat_result) -> bool:
    flags = (
        stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM | stat.FILE_ATTRIBUTE_REPARSE_POINT
    )
    return not (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & flags)


def bounded_text(value: object, limit: int) -> bool:
    """Allow Unicode, tabs and line endings, excluding terminal controls and surrogates."""
    return (
        isinstance(value, str)
        and len(value) <= limit
        and bool(value.strip())
        and not _CONTROL.search(value)
    )


def _single_line(value: str, limit: int) -> bool:
    return bounded_text(value, limit) and "\r" not in value and "\n" not in value


def _excerpt(line: str, query: str) -> str | None:
    """Keep the original spelling and include matches beyond the first window."""
    folded = line.casefold()
    pos = folded.find(query)
    if pos == -1:
        return None
    if len(line) <= MAX_LINE_CHARS:
        return line
    end = pos + len(query)
    if len(line) != len(folded):
        # One source character can expand to several folded characters, e.g. ß.
        consumed = 0
        for number, char in enumerate(line, 1):
            consumed += len(char.casefold())
            if consumed >= end:
                end = number
                break
    offset = max(0, end - MAX_LINE_CHARS)
    return line[offset : offset + MAX_LINE_CHARS]


def validate_tool(tool: str, args: dict) -> None:
    """Validate arguments at the read boundary, including user-selected file paths."""
    if not isinstance(args, dict):
        raise ToolError("args must be a JSON object")
    if tool == "deadline":
        if args and (
            args.keys() != {"path"}
            or not _safe_path(args["path"])
            or not args["path"].endswith(".py")
        ):
            raise ToolError("deadline expects an optional relative Python file path")
    elif tool == "list":
        if args:
            raise ToolError("list takes empty args")
    elif tool == "search":
        if args.keys() != {"query"} or not _single_line(args["query"], MAX_QUERY):
            raise ToolError(
                f"search requires a nonblank, single-line query up to {MAX_QUERY} chars"
            )
    elif tool == "read":
        if args.keys() != {"path", "start", "end"} or not _safe_path(args["path"]):
            raise ToolError("read requires a visible relative path, start and end")
        start, end = args["start"], args["end"]
        if not (
            type(start) is int
            and type(end) is int
            and 1 <= start <= end
            and end - start < MAX_LINES
        ):
            raise ToolError(f"read requires 1-based integers spanning 1 to {MAX_LINES} lines")
    else:
        raise ToolError("unknown workspace tool")


def validate_citation(citation: dict) -> None:
    if not isinstance(citation, dict) or citation.keys() != {"path", "line", "quote"}:
        raise ToolError("each citation requires path, line and quote")
    if not _safe_path(citation["path"]):
        raise ToolError("citation requires a visible relative path")
    if type(citation["line"]) is not int or citation["line"] < 1:
        raise ToolError("citation line must be a positive integer")
    if not _single_line(citation["quote"], MAX_QUOTE):
        raise ToolError(f"citation requires a nonblank, single-line quote up to {MAX_QUOTE} chars")


class Workspace:
    def __init__(self, root: str | Path):
        if not isinstance(root, (str, Path)) or not str(root).strip() or "\0" in str(root):
            raise ToolError("workspace needs an explicit directory")
        try:
            directory = Path(root)
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or not _visible(info):
                raise ToolError("workspace must be a regular directory")
            self.root = directory.resolve(strict=True)
        except (OSError, RuntimeError):
            raise ToolError("workspace directory unavailable") from None

    def _read(self, path: str) -> list[str]:
        # Both callers validate the relative path first. Check every component
        # again on disk, including when rechecking a citation after a tool call.
        if not _text_file(path):
            raise ToolError("unsupported text file type")
        try:
            entry = self.root
            for part in ("", *path.split("/")):
                entry /= part
                info = entry.lstat()
                if not _visible(info):
                    raise ToolError("hidden paths and links are unavailable")
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ToolError("expected a regular text file without hard links")
            if info.st_size > MAX_FILE_BYTES:
                raise ToolError("document exceeds the file size limit")
            with entry.open("rb") as stream:
                if not os.path.samestat(info, os.fstat(stream.fileno())):
                    raise ToolError("file changed during the read")
                data = stream.read(MAX_FILE_BYTES + 1)
            if len(data) > MAX_FILE_BYTES:
                raise ToolError("document exceeds the file size limit")
            text = data.decode("utf-8-sig")
        except (OSError, UnicodeError):
            raise ToolError("unable to read a UTF-8 document at that path") from None
        config = entry.suffix.casefold() in {".ini", ".txt", ".toml", ".yaml", ".yml"}
        if (
            _CONTROL.search(text)
            or _SENSITIVE_TEXT.search(text)
            or (config and _SENSITIVE_SETTING.search(text))
        ):
            raise ToolError("binary or potentially sensitive content")
        # Match text-mode file iteration. Unicode separators can occur inside a
        # JSON string without starting a new physical line in the source file.
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        return text.removesuffix("\n").split("\n") if text else []

    def document(self, path: str) -> str:
        """Read one complete allowlisted file. Never feed truncated search results to a tool."""
        validate_tool("read", {"path": path, "start": 1, "end": 1})
        return "\n".join(self._read(path))

    def _candidates(self) -> tuple[list[str], bool]:
        """Charge entries before filtering and bound each directory listing."""
        remaining = MAX_ENTRIES
        candidates = []
        truncated = False

        def walk(folder: Path, prefix: str) -> None:
            nonlocal remaining, truncated
            if not remaining or len(candidates) >= MAX_FILES:
                truncated = True
                return
            try:
                if not _visible(folder.lstat()):
                    return
                with os.scandir(folder) as entries:
                    names = [entry.name for entry in islice(entries, remaining + 1)]
            except OSError:
                truncated = True
                return
            if len(names) > remaining:
                truncated = True
                names.pop()
            remaining -= len(names)
            for name in sorted(names):
                path = prefix + name
                if not _safe_path(path):
                    continue
                try:
                    info = (folder / name).lstat()
                except OSError:
                    truncated = True
                    continue
                if not _visible(info):
                    continue
                if stat.S_ISDIR(info.st_mode):
                    if path.count("/") + 1 >= MAX_DEPTH:
                        truncated = True
                    else:
                        walk(folder / name, path + "/")
                elif stat.S_ISREG(info.st_mode) and _text_file(path):
                    if len(candidates) >= MAX_FILES:
                        truncated = True
                        return
                    candidates.append(path)

        walk(self.root, "")
        return candidates, truncated

    def run(self, tool: str, args: dict) -> dict:
        validate_tool(tool, args)
        if tool == "deadline":
            return self._deadline(args.get("path"))
        if tool == "read":
            path, start, end = args["path"], args["start"], args["end"]
            lines = self._read(path)
            if start > len(lines):
                raise ToolError("start is past the end of the document")
            selected = lines[start - 1 : end]
            return {
                "path": path,
                "lines": [
                    {"line": number, "text": line[:MAX_LINE_CHARS]}
                    for number, line in enumerate(selected, start)
                ],
                "truncated": any(len(line) > MAX_LINE_CHARS for line in selected),
            }

        candidates, truncated = self._candidates()
        paths, matches = [], []
        query = args["query"].casefold() if tool == "search" else None
        for path in candidates:
            try:
                lines = self._read(path)
            except ToolError:
                continue
            if query is None:
                paths.append(path)
                continue
            for number, line in enumerate(lines, 1):
                snippet = _excerpt(line, query)
                if snippet is None:
                    continue
                if len(matches) == MAX_MATCHES:
                    return {"matches": matches, "truncated": True}
                truncated |= len(line) > MAX_LINE_CHARS
                matches.append({"path": path, "line": number, "text": snippet})
        if query is None:
            return {"paths": paths, "truncated": truncated}
        return {"matches": matches, "truncated": truncated}

    def _deadline(self, path: str | None) -> dict:
        paths, truncated = ([path], False) if path else self._candidates()
        if truncated:
            return {"reason": "incomplete_scan"}
        matches = {}
        for candidate in paths:
            if not candidate.endswith(".py"):
                continue
            try:
                source = self._read(candidate)
            except ToolError:
                # A missing policy file can change which rule wins. Ask for a path.
                return {"reason": "incomplete_scan"}
            rule = inspect_rule(candidate, source)
            if rule:
                matches[candidate] = rule
                if len(matches) == 3:
                    break
        if len(matches) > 1:
            return {"reason": "multiple_rules", "paths": list(matches)}
        return next(iter(matches.values()), {"reason": "no_rule"})

    def verify(self, citation: dict) -> dict:
        """Verify a literal quote against the current, unabridged line."""
        validate_citation(citation)
        path, number, quote = citation["path"], citation["line"], citation["quote"]
        lines = self._read(path)
        if number > len(lines) or quote not in lines[number - 1]:
            raise ToolError("citation does not match this document and line")
        return {"path": path, "line": number, "quote": quote}
