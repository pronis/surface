"""Read message flags out of a Thunderbird `.msf` folder summary (Mork).

The offline mbox carries an `X-Mozilla-Status` header that Thunderbird writes
when it downloads a message and leaves stale after that: on the owner's box
every message in it read as read. The summary beside it is what Thunderbird
rewrites when a message is opened, so the read state is taken from there.

Mork is a text format of three parts this reader needs: dictionaries
`<(80=message-id)(4E6=abc@host)>` naming columns and atoms, rows
`[-5A:^80(^83^4E6)(^88=80)]` whose cells point at both, and tables `{...}`
that group rows under a scope. A row written again later replaces its cells
(a `-` before its id clears it first), so the last write wins. Transaction
markers `@$${..{@` are skipped, aborts included. Only what `flags()` needs
is parsed; anything else is passed over.
"""

from __future__ import annotations

from pathlib import Path

MSGS_SCOPE = "ns:msg:db:row:scope:msgs:all"
_END = set(" \t\r\n([{<>]})")
#: Inside a cell a column or atom id also ends at the next `^` or `=`.
_CELL_END = _END | {"^", "="}


def _value(text: str, i: int) -> tuple[str, int]:
    """A cell's value from `i` up to its closing `)`, unescaped; and the index after it."""
    out = []
    n = len(text)
    while i < n:
        c = text[i]
        if c == ")":
            return "".join(out), i + 1
        if c == "\\" and i + 1 < n:
            nxt = text[i + 1]
            if nxt in "\r\n":  # a line continuation
                i += 2
                if nxt == "\r" and text.startswith("\n", i):
                    i += 1
                continue
            out.append(nxt)
            i += 2
            continue
        if c == "$" and i + 2 < n:
            try:
                out.append(chr(int(text[i + 1:i + 3], 16)))
                i += 3
                continue
            except ValueError:
                pass
        out.append(c)
        i += 1
    return "".join(out), n


def _skip_comment(text: str, i: int) -> int:
    end = text.find("\n", i)
    return len(text) if end < 0 else end


def _dict(text: str, i: int, cols: dict, atoms: dict) -> int:
    """`<...>` from just after the `<`: its cells into `cols` when it carries
    the `(a=c)` meta, into `atoms` otherwise."""
    target, n = atoms, len(text)
    while i < n:
        c = text[i]
        if c == ">":
            return i + 1
        if c == "<":  # the dictionary's meta, e.g. <(a=c)>
            end = text.find(">", i)
            if end < 0:  # truncated mid-dictionary
                return n
            if "a=c" in text[i:end]:
                target = cols
            i = end + 1
        elif c == "/" and text.startswith("//", i):
            i = _skip_comment(text, i)
        elif c == "(":
            eq = text.find("=", i)
            if eq < 0:
                return n
            key = text[i + 1:eq].strip().upper()
            value, i = _value(text, eq + 1)
            target[key] = value
        else:
            i += 1
    return n


def _token(text: str, i: int, end: set[str] = _END) -> tuple[str, int]:
    start = i
    while i < len(text) and text[i] not in end:
        i += 1
    return text[start:i], i


def _scope(raw: str, cols: dict) -> str:
    return cols.get(raw[1:].upper(), raw) if raw.startswith("^") else raw


def _row(text: str, i: int, cols: dict, atoms: dict, rows: dict, table_scope: str) -> int:
    """`[...]` from just after the `[`: its cells merged into `rows`."""
    head, i = _token(text, i)
    cut = head.startswith("-")
    rid, _, scope = head.lstrip("-").partition(":")
    key = (_scope(scope, cols) if scope else table_scope, rid.upper())
    cells = {} if cut else rows.get(key, {})
    n = len(text)
    while i < n:
        c = text[i]
        if c == "]":
            break
        if c == "(":
            j = i + 1
            if text.startswith("^", j):
                col, j = _token(text, j + 1, _CELL_END)
                name = cols.get(col.upper(), col)
            else:
                eq = text.find("=", j)
                if eq < 0:  # truncated mid-cell
                    return n
                name, j = text[j:eq], eq
            if text.startswith("^", j):  # the value is an atom
                ref, j = _token(text, j + 1, _CELL_END)
                cells[name] = atoms.get(ref.upper(), "")
                close = text.find(")", j)
                if close < 0:
                    return n
                i = close + 1
            else:
                cells[name], i = _value(text, j + 1)
        elif c == "{":  # a row's meta
            close = text.find("}", i)
            if close < 0:
                return n
            i = close + 1
        else:
            i += 1
    rows[key] = cells
    return i + 1


def flags(path: Path) -> dict[str, int]:
    """Message-ID (without its angle brackets) to its Thunderbird flags."""
    text = path.read_bytes().decode("latin-1")
    cols: dict[str, str] = {}
    atoms: dict[str, str] = {}
    rows: dict[tuple[str, str], dict[str, str]] = {}
    scopes = [""]
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "/" and text.startswith("//", i):
            i = _skip_comment(text, i)
        elif c == "@" and text.startswith("@$$", i):
            end = text.find("@", i + 3)
            i = n if end < 0 else end + 1
        elif c == "<":
            i = _dict(text, i + 1, cols, atoms)
        elif c == "[":
            i = _row(text, i + 1, cols, atoms, rows, scopes[-1])
        elif c == "{":
            head, i = _token(text, i + 1)
            _, _, scope = head.partition(":")
            scopes.append(_scope(scope, cols) if scope else scopes[-1])
        elif c == "}":
            if len(scopes) > 1:
                scopes.pop()
            i += 1
        elif c == "(":  # a cell outside a row: a table's meta
            _, i = _value(text, i + 1)
        else:
            i += 1
    out = {}
    for (scope, _), cells in rows.items():
        if scope == MSGS_SCOPE and cells.get("message-id") and cells.get("flags"):
            try:
                out[cells["message-id"]] = int(cells["flags"], 16)
            except ValueError:
                continue
    return out
