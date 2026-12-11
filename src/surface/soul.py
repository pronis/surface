"""The constitution, read and written by the page that lives under it.

`SOUL.md` is the top of every prompt this box builds (`~/.openjarvis/config.toml`
points `[memory_files] soul_path` at the repo copy, so a change is a diff on
`main` and never an untracked edit nobody can review). Clicking the face in the
cockpit opens it here.

Two things this module owns that a plain file write would not:

  - **The rulebook stays mirrored.** One section of the constitution is the
    owner's own rulebook, and he also reads it on his phone as a vault note.
    Saving writes the rules into the note under its own frontmatter, so
    Obsidian and the prompt can never quietly disagree about the rules the box
    runs under. A read reports the drift an Obsidian edit leaves behind rather
    than hiding it, and a save never mirrors over that edit.
  - **A save that the prompt would truncate is refused.** `[system_prompt]
    soul_max_chars` is 12000 with `head_tail` truncation: past that the engine
    cuts the middle out of the constitution silently, which is the one failure
    mode nothing downstream can see.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from surface.pronis_env import env as read_env

from . import notes

HOME = Path.home()

DEFAULT_SOUL_MD = "~/.local/share/pronis/root/machine/alignment/proposals/SOUL.md"
#: The heading whose body is the owner's rulebook, and the vault note it mirrors.
RULEBOOK_HEADING = "## The owner's rulebook"
RULEBOOK_NOTE = "Work/Plans/HAI OS/Hai OS RULEBOOK.md"
#: The tag the vault note carries for his own search; it is his filing, not a
#: rule, so it never rides into the prompt and is put back on every mirror.
NOTE_TAG = "#important"
#: The composer beside the constitution (`machine/alignment/compose.py`), which
#: splits it per reader and kind of work into the engine's `personas/` directories (D.84).
#: Run as a process, not imported: it lives in another repo, and it is stdlib
#: only, so any interpreter on this box can run it.
COMPOSE_PY = "compose.py"
COMPOSE_TIMEOUT_S = 20.0

#: `[system_prompt] soul_max_chars` in `~/.openjarvis/config.toml`. Restated
#: rather than parsed: this sidecar does not read the engine's config, the same
#: reason `dial.py` restates `trust.py`'s dial names.
MAX_CHARS = 12000


class SoulError(ValueError):
    """The constitution could not be read, or the text offered is not one."""


def path() -> Path:
    return Path(read_env("PRONIS_SOUL_MD") or DEFAULT_SOUL_MD).expanduser()


def _section(text: str, heading: str) -> str:
    """The body under one `##` heading, verbatim, up to the next heading of the
    same or shallower level. Raises rather than returning "" for a missing
    heading: a renamed section must break loudly here, the way `seed.py` does,
    not mirror an empty rulebook over the note on the next save.
    """
    lines = text.splitlines()
    level = len(heading) - len(heading.lstrip("#"))
    try:
        start = lines.index(heading) + 1
    except ValueError:
        raise SoulError(f"no {heading!r} section") from None
    body: list[str] = []
    for line in lines[start:]:
        if line.startswith("#") and len(line) - len(line.lstrip("#")) <= level:
            break
        body.append(line)
    return "\n".join(body).strip("\n")


def rules(text: str) -> str:
    """The rulebook's rules alone — the section without the prose frame that
    explains where it is mirrored. Every line up to the first blank line after
    the frame is the frame; what follows is his words."""
    body = _section(text, RULEBOOK_HEADING)
    parts = body.split("\n\n")
    return parts[-1].strip("\n") if len(parts) > 1 else body


def _frontmatter(text: str) -> tuple[str, str]:
    """A note split into its YAML frontmatter, closing fence included, and the rest."""
    if text.startswith("---\n"):
        end = text.find("\n---\n", 3)
        if end != -1:
            return text[:end + 5], text[end + 5:]
    return "", text


def note_rules() -> str:
    """The same rules as the vault note holds them, frontmatter and tag stripped."""
    try:
        text = _frontmatter(notes.read(RULEBOOK_NOTE)["text"])[1]
    except LookupError:
        return ""
    return "\n".join(
        line for line in text.splitlines()
        if line.strip() and line.strip() != NOTE_TAG
    ).strip("\n")


def read() -> dict:
    """The whole constitution, plus whether the vault's copy of the rulebook
    has drifted from it."""
    target = path()
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise SoulError(f"can't read {target}: {exc}") from exc
    return {
        "path": str(target),
        "title": "SOUL.md",
        "text": text,
        "chars": len(text),
        "max_chars": MAX_CHARS,
        # Words, not line breaks: the other box's SOUL.md may still be hard-wrapped.
        "drift": rules(text).split() != note_rules().split(),
    }


def write(text: object) -> dict:
    """Save the constitution and mirror its rulebook into the vault note."""
    if not isinstance(text, str) or not text.strip():
        raise SoulError("an empty constitution is not a save")
    if len(text) > MAX_CHARS:
        raise SoulError(
            f"{len(text)} chars is over the prompt's {MAX_CHARS} — the middle "
            "would be truncated out of every turn"
        )
    body = rules(text)  # raises before anything is written if the heading is gone
    if not body:
        raise SoulError(f"{RULEBOOK_HEADING} is empty")
    check(text)
    target = path()
    try:
        before = rules(target.read_text(encoding="utf-8"))
    except (OSError, SoulError):
        before = None
    # A note that already differed holds an Obsidian edit SOUL.md never had:
    # mirroring would delete it, so the note is left for the owner to reconcile.
    note = note_rules().split()
    drifted = bool(note) and (before is None or before.split() != note)
    tmp = target.with_suffix(".md.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(target)
    if drifted:
        mirror = ("" if body.split() == note
                  else "vault rulebook not overwritten: it has edits SOUL.md lacks")
    else:
        mirror = "rulebook mirrored to the vault" if _mirror(body) else ""
    result = read()
    result["mirror"] = mirror
    result["personas"] = compose()
    return result


def _composer() -> Path:
    """`machine/alignment/compose.py`, found from the constitution beside it
    rather than from a second configured path that could name another tree."""
    return path().parent.parent / COMPOSE_PY


def _run_composer(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - a fixed script beside the constitution
        [sys.executable, str(_composer()), *args],
        input=stdin, capture_output=True, text=True,
        timeout=COMPOSE_TIMEOUT_S, check=False,
    )


def check(text: str) -> None:
    """Refuse a constitution that cannot be composed, before it reaches disk.

    A section still carrying D.30's `**Audience:**` line, or a heading naming two
    readers, would otherwise save fine and leave every persona directory stale
    at the previous edit — two disagreeing constitutions, with nothing inside a
    turn able to see it.
    """
    if not _composer().is_file():
        return  # a checkout without the composer saves exactly as it did before
    try:
        done = _run_composer("--check", stdin=text)
    except (OSError, subprocess.SubprocessError) as exc:
        raise SoulError(f"could not check the constitution: {exc}") from exc
    if done.returncode != 0:
        raise SoulError(done.stderr.strip() or "the constitution does not compose")


def compose() -> str:
    """Rewrite the per-audience personas, and say what happened.

    Reported rather than raised: the constitution is already saved and correct
    at this point, so a composer that fails here is a stale-personas warning for
    the owner to see, not a reason to claim the save did not happen.
    """
    if not _composer().is_file():
        return "composer not found — personas not rewritten"
    try:
        done = _run_composer()
    except (OSError, subprocess.SubprocessError) as exc:
        return f"personas not rewritten: {exc}"
    if done.returncode != 0:
        return f"personas not rewritten: {done.stderr.strip()}"
    return " · ".join(line.strip() for line in done.stdout.splitlines() if line.strip())


def _mirror(body: str) -> bool:
    """The rulebook, as the vault note, under the note's own frontmatter.
    Written only when it differs, so a save that did not touch the rules does
    not restamp a synced file's mtime. True when it wrote."""
    target = (notes.root() / RULEBOOK_NOTE).resolve()
    if not target.is_relative_to(notes.root().resolve()):
        raise SoulError("the rulebook note is not in the vault")
    current = target.read_text(encoding="utf-8") if target.is_file() else ""
    wanted = f"{_frontmatter(current)[0]}{body}\n\n{NOTE_TAG}\n"
    if current == wanted:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".md.tmp")
    tmp.write_text(wanted, encoding="utf-8")
    tmp.replace(target)
    return True


__all__ = [
    "MAX_CHARS", "RULEBOOK_HEADING", "RULEBOOK_NOTE",
    "SoulError", "check", "compose", "read", "rules", "write",
]
