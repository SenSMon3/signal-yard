"""Read selected, versioned SKILL.md instructions from one reviewed local directory."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path

from .workspace import _SENSITIVE_SETTING, _SENSITIVE_TEXT, _visible, bounded_text

MAX_SKILLS = 32
MAX_SKILL_BYTES = 32 * 1024
_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_DEVICE = re.compile(r"con|prn|aux|nul|com[0-9]|lpt[0-9]")


class SkillError(ValueError):
    """A short error code, safe to log without file names or contents."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class SkillInfo:
    name: str
    description: str
    revision: str
    size: int


@dataclass(frozen=True, slots=True)
class ActiveSkill:
    name: str
    revision: str
    instructions: str = field(repr=False)


@contextmanager
def _directory(path: Path, parent_fd: int | None = None):
    """Anchor POSIX lookups to open directories. Windows needs stable, host-owned paths."""
    try:
        if os.name == "nt":
            for directory in (*reversed(path.parents), path):
                info = directory.lstat()
                if not stat.S_ISDIR(info.st_mode) or (
                    info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                ):
                    raise SkillError("unsafe")
            if not _visible(info):
                raise SkillError("unsafe")
            yield None
            if not os.path.samestat(info, path.lstat()):
                raise SkillError("changed")
        else:
            with ExitStack() as stack:
                for part in path.parts if parent_fd is None else (path.name,):
                    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                    parent_fd = os.open(part, flags, dir_fd=parent_fd)
                    stack.callback(os.close, parent_fd)
                yield parent_fd
    except OSError:
        raise SkillError("unsafe") from None


def _entries(path: Path, fd: int | None, limit: int) -> list[str]:
    with os.scandir(path if fd is None else fd) as stream:
        return sorted(entry.name for entry in islice(stream, limit + 1))


def _read(path: Path, parent_fd: int | None) -> bytes:
    with _directory(path, parent_fd) as fd:
        if _entries(path, fd, 1) != ["SKILL.md"]:
            raise SkillError("unsafe")
        file = path / "SKILL.md" if fd is None else "SKILL.md"
        before = os.lstat(file, dir_fd=fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or not _visible(before):
            raise SkillError("unsafe")
        if before.st_size > MAX_SKILL_BYTES:
            raise SkillError("limit")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
        if fd is not None:
            flags |= os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(file, flags, dir_fd=fd), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not os.path.samestat(before, opened) or opened.st_nlink != 1:
                raise SkillError("changed")
            data = stream.read(MAX_SKILL_BYTES + 1)
            after = os.fstat(stream.fileno())
        if len(data) > MAX_SKILL_BYTES:
            raise SkillError("limit")
        if len(data) != before.st_size or after.st_size != len(data) or after.st_nlink != 1:
            raise SkillError("changed")
        return data


def _scalar(raw: str) -> str:
    """Accept two single-line string fields without constructing arbitrary YAML values."""
    value = raw.strip(" ")
    if not value or not value.isprintable():
        raise SkillError("invalid")
    if re.fullmatch(r"""(?:'[^']+'|"[^"\\]+")""", value):
        return value[1:-1].strip(" ")
    if (
        not value[0].isalnum()
        or ": " in value
        or value.endswith(":")
        or " #" in value
        or value.lower() in {"yes", "no", "on", "off", "true", "false", "null"}
    ):
        raise SkillError("invalid")
    return value


def _parse(data: bytes, name: str) -> tuple[str, str]:
    try:
        text = data.decode("utf-8").replace("\r\n", "\n")
    except UnicodeError:
        raise SkillError("invalid") from None
    if not bounded_text(text, MAX_SKILL_BYTES) or "\r" in text:
        raise SkillError("invalid")
    if _SENSITIVE_TEXT.search(text) or _SENSITIVE_SETTING.search(text):
        raise SkillError("unsafe")

    lines = text.split("\n", 4)
    if len(lines) != 5 or lines[0] != "---" or lines[3] != "---":
        raise SkillError("invalid")
    fields = {}
    for line in lines[1:3]:
        key, sep, value = line.partition(": ")
        if not sep or key not in {"name", "description"} or key in fields:
            raise SkillError("invalid")
        fields[key] = _scalar(value)
    description, body = fields["description"], lines[4].strip()
    if fields["name"] != name or not 1 <= len(description) <= 1024 or not body:
        raise SkillError("invalid")
    return description, body


class SkillCatalog:
    """Snapshot metadata without retaining instructions. Re-read only the selected skill."""

    def __init__(self, trusted_root: str | Path, *, allowed: set[str] | None = None):
        if not isinstance(trusted_root, (str, Path)) or not str(trusted_root).strip():
            raise SkillError("invalid")
        root = Path(trusted_root)
        if "\x00" in str(root) or ".." in root.parts or root.anchor.startswith(("\\\\", "//")):
            raise SkillError("unsafe")
        self._root = root.absolute()
        self._items: dict[str, SkillInfo] = {}
        if allowed is not None and not isinstance(allowed, (set, frozenset)):
            raise SkillError("invalid")
        self._allowed = None if allowed is None else frozenset(allowed)
        with _directory(self._root) as fd:
            names = _entries(self._root, fd, MAX_SKILLS)
            if len(names) > MAX_SKILLS:
                raise SkillError("limit")
            if self._allowed is not None and not self._allowed.issubset(names):
                raise SkillError("unknown")
            for name in names:
                if self._allowed is not None and name not in self._allowed:
                    continue
                if len(name) > 64 or not _NAME.fullmatch(name) or _DEVICE.fullmatch(name):
                    raise SkillError("invalid")
                data = _read(self._root / name, fd)
                description, _ = _parse(data, name)
                revision = hashlib.sha256(data).hexdigest()
                self._items[name] = SkillInfo(name, description, revision, len(data))

    @classmethod
    def bundled(cls, *, allowed: set[str] | None = None) -> SkillCatalog:
        return cls(Path(__file__).with_name("skillpacks"), allowed=allowed)

    def list(self) -> tuple[SkillInfo, ...]:
        return tuple(self._items.values())

    def verify(self) -> None:
        """Detect a change to any visible candidate before reusing a routing decision."""
        if SkillCatalog(self._root, allowed=self._allowed).list() != self.list():
            raise SkillError("changed")

    def activate(self, name: str, *, revision: str | None = None) -> ActiveSkill:
        """Resolve a catalog name, never a path supplied by a caller or a model."""
        if type(name) is not str or name not in self._items:
            raise SkillError("unknown")
        info = self._items[name]
        if revision is not None and revision != info.revision:
            raise SkillError("changed")
        with _directory(self._root) as fd:
            data = _read(self._root / info.name, fd)
        if len(data) != info.size or hashlib.sha256(data).hexdigest() != info.revision:
            raise SkillError("changed")
        _, instructions = _parse(data, info.name)
        return ActiveSkill(info.name, info.revision, instructions)
