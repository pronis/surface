"""hai-os's `dream.toml` and `jobs.toml`, read with the local overlay on top.

`dream.toml` is tracked: its gates, schedule and agent prompt ship with the
code, and its `dial` is the default a fresh box starts on. What the owner sets
from the cockpit (the dial, a level's caps, the dream knobs) is his, so it is
written to `dream.local.toml` beside it: gitignored, carried between his boxes
by Syncthing. Every reader merges the two, the local file winning key by key;
every cockpit write goes to the local file only (D.59).

`jobs.toml` takes the same shape (D.95), with one difference: its overlay,
`jobs.local.toml`, is per machine and Syncthing does not carry it.

`background/trust.py`'s `load_dream` is the same merge for hai-os's own
readers, restated rather than imported for the reason `dial.py` gives.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from hai_surface import statefile


class DreamFileError(ValueError):
    """A key the local file could not take in place."""


def local_of(dream_toml: str | Path) -> Path:
    path = Path(dream_toml).expanduser()
    return path.with_name(path.stem + ".local.toml")


def merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = value
    return out


def load(dream_toml: str | Path) -> dict:
    """The tracked file with the local one merged over it.

    The tracked file's OSError / TOMLDecodeError propagate: each caller already
    decides what an unreadable `dream.toml` means. An absent local file is the
    normal state of a box nobody has turned a knob on.
    """
    path = Path(dream_toml).expanduser()
    base = tomllib.loads(path.read_text(encoding="utf-8"))
    try:
        local = tomllib.loads(local_of(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return base
    return merge(base, local)


def write(dream_toml: str | Path, table: str, key: str, value: object) -> None:
    """Set (or with None, remove) one key of the local overlay."""
    write_many(dream_toml, [(table, key, value)])


def write_many(dream_toml: str | Path, edits: list[tuple[str, str, object]]) -> None:
    """Apply `(table, key, value)` edits to the local overlay in one atomic write.

    Removing a key the overlay lacks changes nothing, and a missing `[table]`
    header is appended. Every edit lands or none does: a reader never sees half
    of a reordering.
    """
    target = local_of(dream_toml)
    # The lock spans the read: two writers each reading the old text would
    # otherwise each write back only their own edit.
    with statefile.locked(target):
        try:
            before = target.read_text(encoding="utf-8")
        except FileNotFoundError:
            before = ""
        text = before
        for table, key, value in edits:
            if not re.search(rf"^\[{re.escape(table)}\][ \t]*$", text, re.MULTILINE):
                if value is None:
                    continue
                text = (text.rstrip("\n") + "\n\n" if text.strip() else "") + f"[{table}]\n"
            text = set_key(text, table, key, value)
        if text != before:
            statefile.write_text(target, text)


def drop_table(dream_toml: str | Path, table: str) -> None:
    """Remove `[table]` and every `[table.<sub>]` from the local overlay, in one
    atomic write: a job added on this box is gone whole, its `env` with it."""
    target = local_of(dream_toml)
    with statefile.locked(target):
        try:
            before = target.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        own = re.compile(rf"^\[{re.escape(table)}(?:\.[^\]]+)?\][ \t]*$")
        kept, dropping = [], False
        for line in before.splitlines(keepends=True):
            if line.startswith("["):
                dropping = bool(own.match(line.rstrip("\n")))
            if not dropping:
                kept.append(line)
        text = re.sub(r"\n{3,}", "\n\n", "".join(kept))
        node = tomllib.loads(text)
        for part in table.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        if node is not None:
            raise DreamFileError(f"[{table}] could not be removed in place")
        if text != before:
            statefile.write_text(target, text)


def set_key(text: str, table: str, key: str, value: object) -> str:
    """Set (or with None, remove) one `key = value` line inside `[table]`.

    Only that line changes; a key the table lacks is written straight under
    its header. The result is parsed back and compared, so a file whose shape
    this cannot edit safely — a value spread over several lines — is refused
    rather than written half-changed.
    """
    header = re.search(rf"^\[{re.escape(table)}\][ \t]*$", text, re.MULTILINE)
    if header is None:
        raise DreamFileError(f"no [{table}] table to edit")
    start = header.end() + 1
    following = re.compile(r"^\[", re.MULTILINE).search(text, start)
    end = following.start() if following else len(text)
    body = text[start:end]
    line = re.compile(rf"^{re.escape(key)}[ \t]*=.*(?:\n|$)", re.MULTILINE)
    rendered = "" if value is None else f"{key} = {_toml(value)}\n"
    if line.search(body):
        body = line.sub(lambda _: rendered, body, count=1)
    elif value is not None:
        body = rendered + body
    edited = text[:start] + body + text[end:]

    try:
        node = tomllib.loads(edited)
        for part in table.split("."):
            node = node[part]
    except (tomllib.TOMLDecodeError, KeyError) as exc:
        raise DreamFileError(f"[{table}] {key} could not be edited in place: {exc}") from exc
    if node.get(key) != value:
        raise DreamFileError(f"[{table}] {key} could not be edited in place")
    return edited


def _toml(value: object) -> str:
    # Every value reaching here passed its caller's validation: a bool, a
    # number, a dial name, an interval string, a list of gate names or a
    # printable folder path. JSON's spelling of each is TOML's, its escapes too,
    # except an escaped surrogate pair, which TOML refuses: non-ASCII stays as it is.
    return json.dumps(value, ensure_ascii=False)
