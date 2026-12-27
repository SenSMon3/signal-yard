"""Explicit, thread-scoped intake. The router has no model or file tools."""

import re
import time
from collections.abc import Callable, Collection

from .store import InputRejected, Store


def _bounded(value: str, name: str, limit: int) -> None:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > limit
        or any(ord(c) < 32 and c not in "\n\t\r" for c in value)
        or any(0xD800 <= ord(c) <= 0xDFFF for c in value)
    ):
        raise InputRejected(f"Invalid {name} (expected 1–{limit} characters)")
    if name != "message" and (any(c.isspace() for c in value) or not value.isprintable()):
        raise InputRejected(f"Whitespace and control characters are not allowed in {name}")


class Router:
    def __init__(self, store: Store, *, clock: Callable[[], float] = time.time):
        self.store = store
        self.clock = clock

    def submit(self, kind: str, thread: str, text: str, *, actor: str, event_id: str) -> dict:
        _bounded(event_id, "event id", 240)
        _bounded(thread, "thread", 180)
        _bounded(actor, "actor", 80)
        if kind == "cancel":
            if text:
                raise InputRejected("Cancel does not take a message")
        else:
            _bounded(text, "message", 4096)
        return self.store.submit(event_id, thread, actor, text, kind=kind, now=self.clock())

    def confirm(self, thread: str, rev: int, *, actor: str, event_id: str) -> dict:
        """Called by an authenticated button handler. Chat and issue text cannot confirm."""
        _bounded(event_id, "event id", 240)
        _bounded(thread, "thread", 180)
        _bounded(actor, "actor", 80)
        return self.store.submit(
            event_id, thread, actor, "", kind="confirm", expected_rev=rev, now=self.clock()
        )

    def issue_comment(self, payload: dict, *, repo: str, allow: Collection[str]) -> dict | None:
        """Import a trusted issue_comment record. Ignore chatter and edited comments.

        This is an offline adapter. A network receiver must authenticate its own
        transport before passing records here. Payload fields alone prove no identity.
        """
        if not isinstance(payload, dict):
            raise InputRejected("Expected an issue_comment object")
        if payload.get("action") != "created":
            return None
        try:
            full_name = payload["repository"]["full_name"]
            number = payload["issue"]["number"]
            comment = payload["comment"]
            sender = payload["sender"]["login"]
            login = comment["user"]["login"]
            body = comment["body"]
            comment_id = comment["id"]
            is_user = comment["user"]["type"] == "User"
        except (KeyError, TypeError):
            raise InputRejected("Incomplete issue_comment record") from None
        if not is_user:
            return None
        if not all(isinstance(s, str) for s in (full_name, login, sender, body)):
            raise InputRejected("Invalid repository, actor or comment")
        if not all(type(i) is int and i > 0 for i in (number, comment_id)):
            raise InputRejected("Invalid issue or comment id")
        command = re.fullmatch(
            r"/yard[ \t]+(ask|reply|cancel)(?:[ \t\r\n]+(.*))?", body.strip(), flags=re.DOTALL
        )
        if not command:
            return None
        actor = login.casefold()
        if (
            full_name.casefold() != repo.casefold()
            or sender.casefold() != actor
            or isinstance(allow, str)
            or actor not in {name.casefold() for name in allow}
        ):
            raise InputRejected("Repository or author not allowed")
        kind, text = command.groups()
        full_name = full_name.casefold()
        return self.submit(
            "open" if kind == "ask" else kind,
            f"{full_name}#{number}",
            (text or "").strip(),
            actor=actor,
            event_id=f"github:{full_name}:{comment_id}",
        )
