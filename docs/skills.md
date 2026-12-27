# The server says to wait eight seconds. We have eight left.

[简体中文](skills.zh-CN.md) · [Selector experiment](skill-eval.md)

There’s no time for another attempt. Even a safe request would start at
the deadline. The [retry skill](../signal_yard/skillpacks/retry-budget/SKILL.md)
walks through the other checks, including a print job that may already have
succeeded. The [link skill](../signal_yard/skillpacks/link-expiry/SKILL.md)
uses a different clock. A new share link cannot outlive its export.

## Pick one by name

This runs offline. Give a selector the names and descriptions. Only pass
the selected instructions on to the agent.

```python
from signal_yard.skills import SkillCatalog

catalog = SkillCatalog.bundled()
for item in catalog.list():
    print(item.name, item.description)

reviewed = next(s for s in catalog.list() if s.name == "retry-budget")
skill = catalog.activate(reviewed.name, revision=reviewed.revision)
print(skill.instructions)
```

Discovery reads each allowed file once, checks its format and hashes the raw
bytes. The catalog keeps only the name, description, SHA-256 and byte count.
Activation rereads one file and checks both size and hash, even when the
caller omits `revision`. Edits with an unchanged timestamp still count.

## Ask for a recommendation

With Qwen2.5 0.5B already running on your own loopback server, run this command twice.
Use a separate scope and private database for each account and workspace.

```sh
python -m signal_yard route "The model gateway returned 429 with Retry-After: 8. Can this request finish in 12 seconds?" --scope support/alice --memory .yard/choices.sqlite --endpoint http://127.0.0.1:11434/v1/chat/completions --model qwen2.5:0.5b
```

A match returns a name, revision and `cached` flag. An abstention returns
`{"skill":null}` and exits with status 1. Inspect the candidate with
`python -m signal_yard skills retry-budget`. Check that the revision still
matches before [starting a worker](gateway.md#connect-a-worker).
The name in this example is a suggestion to review, never a guarantee.

## Reuse a selection across sessions

With a local [Chat Completions server](skill-eval.md#use-the-selector-on-its-own),
run this twice against the same private database. A successful second lookup
prints `True` without contacting the model again.

```python
from signal_yard.guidance import select_active
from signal_yard.memory import Memory
from signal_yard.skills import SkillCatalog

choice = select_active(
    "The gateway returned 429 with Retry-After: 8. Can we retry in 12 seconds?",
    SkillCatalog.bundled(),
    endpoint="http://127.0.0.1:11434/v1/chat/completions",
    model="qwen2.5:0.5b",
    memory=Memory(".yard/choices.sqlite"),
    scope="support/alice",
)
if choice is not None:
    print(choice.skill.name, choice.cached)
```

The host assigns the scope. The [local store](memory.md) remembers a choice
for 15 minutes. A change to the account, exact question, endpoint, model
name or any visible skill invalidates the match. Give new model weights a
new name. Cache hits recheck the catalog on disk and activate the skill again.
A mismatched record raises `SkillError`. An abstention or failed model call
returns `None` and leaves no choice behind.

The database holds the scope, skill identifiers and digests. Keep it private.
A digest can be guessed from a familiar question. The local model sees the
question on a miss. Use a service you control. A cached choice can be wrong,
as the [24-question run](skill-eval.md) shows. The host still checks evidence
and controls every action.

## Bring one reviewed directory

`SkillCatalog("/srv/agent/skills", allowed={"receipt-check"})` reads just
`receipt-check/SKILL.md` under that root. An empty set exposes nothing.
Omit `allowed` to include every entry.

```markdown
---
name: receipt-check
description: Check a print receipt before offering a second copy.
---

Ask for the existing receipt ID. If the printer status is unknown, ask
the operator to check the tray.
```

This loader implements a small [Agent Skills](https://agentskills.io/specification)
subset. Use a stable, local directory with at most 32 entries. Each enabled
folder must contain exactly one UTF-8 `SKILL.md` of at most 32 KiB. The two
single-line fields above are required. Match the folder name with 1–64
lowercase ASCII letters, digits or single internal hyphens. Use 1–1024
printable characters for the description. Quote a value containing `: `
or ` #` with simple quotes, without escapes.

Scripts, extra resources, filesystem links and tool permissions are rejected.
Markdown stays text. Nothing follows links, runs commands or grants access.
Review descriptions as carefully as bodies. The file checks catch common
mistakes and assume trusted installation paths, especially on Windows.
After an intentional edit, review the new file and rebuild the catalog.
