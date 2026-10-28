"""Open one kind of memory where the owner can look at it, from the Memory panel.

The panel lists the box's memory tiers off hai-os's snapshot (`observe.py
memory()`), each with the `store` it lives in. A click asks for one tier by
name and this opens it on the desktop: in Obsidian when a registered vault
holds it (the memoryfield, through the `memoryfield` vault that
`hai-memoryfield/vault.py` links together), otherwise the folder holding it in
the file manager — a JSONL or SQLite store is nothing Obsidian can show.

The page names a tier, never a path: the path comes from the snapshot the
panel was drawn from, so nothing the page sends can point the desktop at an
arbitrary file. The window refuses `file:` links for the same reason.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from urllib.parse import quote

from hai_surface.terminal import _desktop_env

HOME = Path.home()


def snapshot_path() -> Path:
    """Where `observe.py` writes the snapshot, from the variable it reads."""
    return Path(os.environ.get("HAI_SNAPSHOT") or HOME / ".local/state/hai/snapshot.json")


def obsidian_list() -> Path:
    config = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config")
    return config / "obsidian" / "obsidian.json"


def store(tier: str) -> Path:
    """The tier's store as the snapshot names it, or LookupError."""
    tiers = json.loads(snapshot_path().read_text(encoding="utf-8"))["memory"]["tiers"]
    found = next((t["store"] for t in tiers if t.get("tier") == tier), None)
    # "unset" is how the snapshot says an unwired tier has no store at all.
    if not found or not Path(found).is_absolute() or not Path(found).exists():
        raise LookupError(f"no store on this box for {tier!r}")
    return Path(found)


def vault_for(path: Path) -> str | None:
    """The name of a registered Obsidian vault that holds `path`, or links into it."""
    try:
        vaults = json.loads(obsidian_list().read_text(encoding="utf-8")).get("vaults") or {}
    except (OSError, ValueError):
        return None
    target = path.resolve()
    for entry in vaults.values():
        root = Path(entry.get("path") or "")
        if not root.is_dir():
            continue
        if target.is_relative_to(root.resolve()):
            return root.name
        # The memoryfield vault is a folder of symlinks into the stores.
        try:
            if any(c.is_symlink() and c.resolve().is_relative_to(target) for c in root.iterdir()):
                return root.name
        except OSError:
            continue
    return None


def uri(tier: str) -> str:
    """What opening `tier` hands the desktop: a vault, or the store's folder."""
    path = store(tier)
    # Only a folder of pages goes to Obsidian: a vault around a database file
    # would open on notes that have nothing to do with it.
    vault = vault_for(path) if path.is_dir() else None
    if vault:
        return f"obsidian://open?vault={quote(vault)}"
    return (path if path.is_dir() else path.parent).as_uri()


def _own_scope() -> list[str]:
    """A prefix that starts the opened app in a systemd scope of its own: under
    `hai-surface.service` it would die with every restart of the unit."""
    if run := shutil.which("systemd-run"):
        return [run, "--user", "--scope", "--quiet", "--collect", "--"]
    return []


def open_tier(tier: str) -> dict:
    """Open `tier` on the desktop; the answer names what was opened."""
    target = uri(tier)
    env = {**os.environ, **_desktop_env()}
    # Fire and forget: a desktop with no handler leaves xdg-open waiting, and the
    # gateway thread that called this must not wait with it.
    try:
        subprocess.Popen([*_own_scope(), "xdg-open", target], env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError as exc:
        raise RuntimeError(f"xdg-open {target}: {exc}") from exc
    return {"tier": tier, "opened": target}
