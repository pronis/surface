"""The one way this package reads and writes a small state file.

A write goes to a temp file beside the target, unique per writer, then
`os.replace`: a reader sees the old file or the new one, never half, and two
writers never share a temp name. A read of a file that is missing gives the
caller's default; a file that is there but cannot be parsed raises, because
reading it as empty and saving over it would erase what it held.
"""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_json(path: Path, value: Any, **dumps: Any) -> None:
    write_text(path, json.dumps(value, **dumps))


def read_json(path: Path, default: Any = None) -> Any:
    """The parsed file, or `default` when it does not exist; corrupt raises ValueError."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON: {exc}") from exc


@contextmanager
def locked(path: Path) -> Generator[None]:
    """Hold an exclusive lock on `<path>.lock` around a read-modify-write of `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def demo() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "sub" / "state.json"
        assert read_json(target, {}) == {}
        with locked(target):
            write_json(target, {"a": "é"}, ensure_ascii=False)
        assert read_json(target) == {"a": "é"}
        assert sorted(p.name for p in target.parent.iterdir()) == ["state.json", "state.json.lock"]
        target.write_text("{half", encoding="utf-8")
        try:
            read_json(target, {})
        except ValueError:
            pass
        else:
            raise AssertionError("a corrupt file must raise, never read as the default")


if __name__ == "__main__":
    demo()
    print("statefile: ok")
