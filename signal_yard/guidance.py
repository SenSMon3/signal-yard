"""Remember which skill to try. Never persist the question or the instructions."""

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass

from . import selector
from .memory import Memory
from .model import MAX_TEXT
from .skills import ActiveSkill, SkillCatalog, SkillError
from .workspace import bounded_text

CHOICE_TTL = 900


@dataclass(frozen=True, slots=True)
class Selection:
    skill: ActiveSkill
    cached: bool


def _digest(*parts: object) -> str:
    encoded = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def select_active(
    question: str,
    catalog: SkillCatalog,
    *,
    endpoint: str,
    model: str,
    memory: Memory,
    scope: str,
    timeout: float = 20,
    chooser: Callable[..., str | None] | None = None,
) -> Selection | None:
    """Select one reviewed skill. An injected chooser has a separate cache namespace."""
    if (
        not bounded_text(question, MAX_TEXT)
        or not bounded_text(scope, 512)
        or not bounded_text(endpoint, 512)
        or not bounded_text(model, 128)
        or type(timeout) not in (int, float)
        or not 0 < timeout <= 3600
    ):
        raise SkillError("invalid")
    if chooser is None:
        selector.validate_target(endpoint, model, timeout=timeout)
    items = catalog.list()
    if not items:
        return None
    # Even a change to a competing skill can alter the model's choice.
    manifest = [(item.name, item.revision) for item in items]
    key = "choice/" + _digest(scope, question, endpoint, model, chooser is None, manifest)
    sources = {"skill/" + item.name: item for item in items}
    versions = {source: _digest(key, source, item.revision) for source, item in sources.items()}

    state = memory.inspect(scope, key, revisions=versions)
    if state == "stale":
        raise SkillError("changed")
    if state == "current":
        # Memory ranks notes. A high score is never enough to authorize a hit.
        hits = memory.search(scope, "skill", revisions=versions, limit=2)
        if len(hits) == 1:
            hit = hits[0]
            item = sources.get(hit.source)
            if (
                item is not None
                and hit.key == key
                and hit.revision == versions[hit.source]
                and hit.text == "skill " + item.revision
            ):
                catalog.verify()
                return Selection(catalog.activate(item.name, revision=item.revision), cached=True)
        # An expiry or concurrent forget can occur between the two reads.
        if memory.inspect(scope, key, revisions=versions) not in {"expired", "missing"}:
            raise SkillError("changed")

    choose = selector.select_skill if chooser is None else chooser
    name = choose(question, items, endpoint=endpoint, model=model, timeout=timeout)
    if name is None:
        return None
    skill = catalog.activate(name)
    source = "skill/" + skill.name
    memory.remember(
        scope,
        key,
        "skill " + skill.revision,
        source=source,
        revision=versions[source],
        ttl=CHOICE_TTL,
    )
    return Selection(skill, cached=False)
