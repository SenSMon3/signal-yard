# The return window changed this morning

[简体中文](memory.zh-CN.md) · [Memory](../signal_yard/memory.py) · [Tests](../tests/test_memory.py)

A parcel arrived 21 days ago. Yesterday's note says the customer has 30 days to return it. The handbook now says 14. Even a perfect search match for the old sentence should come back empty.

Run this from the repository root with Python 3.11 or later.

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from signal_yard.memory import Memory

with TemporaryDirectory() as folder:
    path = Path(folder) / "notes.sqlite"
    scope = "shop-1/account-42"
    notes = Memory(path)
    notes.remember(scope, "window", "Return labels are available for 30 days.",
                   source="returns.md", revision="r1")

    current = {"returns.md": "r2"}
    assert notes.inspect(scope, "window", revisions=current) == "stale"
    assert notes.search(scope, "30 days", revisions=current) == []

    # Read the new rule from the handbook before replacing the old note.
    updated = notes.remember(scope, "window", "Return labels are available for 14 days.",
                             source="returns.md", revision="r2", if_revision="r1", ttl=3600)
    assert updated
    hit, = Memory(path).search(scope, "return label", revisions=current)
    print(hit.key, hit.revision, hit.text)
    notes.forget(scope, "window")
```

### Who controls the lookup?

The host supplies the authenticated account scope and a fresh map of authorized sources to revisions. Keep these out of model-generated arguments. A revision can be a content hash. A date alone misses two edits on the same day. Check the source again before taking an action.

- `inspect` reads metadata only. The result is `missing`, `expired`, `stale` (including an omitted source) or `current`.
- `search` checks scope, version and expiry before reading text. It scores word matches and adjacent Han characters, then adds cosine similarity over character fragments. “Returns” can find “returning” and “退货期限” can find “退货须在14天内申请”. English and Chinese need their own wording. There's no translation or model call.
- A second database read drops notes deleted, replaced or expired during ranking. Ties favor newer writes. The default limit is five. Each hit carries `key`, `text`, `source` and `revision`.
- Reusing a key replaces the note. With `if_revision`, a late worker gets `False` if the previous note expired, disappeared or changed source or revision. The host decides which revision to trust.

### Local storage

A scope holds the latest 128 keys. Each note has up to 4,096 UTF-8 bytes. Queries and identifiers have 512 bytes each. Use a stable clock. The optional TTL is in seconds and starts after the writer gets the lock. The next successful write to that scope removes expired rows.

Keep the SQLite file private and outside the indexed repository. Anyone who can read the file can see the notes. `forget` deletes one key and returns whether it existed. It cannot retract a result already handed to the caller or erase copies in logs or backups.
