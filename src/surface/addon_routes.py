"""The two HTTP routes that carry an enabled addon's panels to the cockpit page.

- `GET /addons/panels.json`: `[{addon, id, category, title?, html, js, css, place?}]`, each file as a
  `/addons/<addon>/<basename>` URL (null when a panel has none). Token-gated like the
  server's `data/`: it names what is installed on this box.
- `GET /addons/<addon>/<basename>`: the file (or the addon's card picture, enabled or not), only when it is one of the html/js/css
  files an enabled addon's contributions list for a panel. The match is an exact
  lookup in that list, so `..`, an encoded `..`, a sibling file and a disabled
  addon's file all miss. Public like the rest of the cockpit's static files: a
  `<script src>` cannot send a token header.

Pure functions over the composition's `addons.py` output (`addon_seam`), stdlib only, so the
cockpit's static server (`machine/boot/cockpit_server.py`, which owns the Host and
token checks) can load this file by path and call `respond`. Contributions are read at
request time (a few seconds cached), never at import.
"""

from __future__ import annotations

import json
import urllib.parse
from pathlib import Path

try:
    from surface import addon_seam
except ImportError:  # loaded by path, beside addon_seam.py
    import importlib.util
    import sys
    _spec = importlib.util.spec_from_file_location(
        "addon_seam", Path(__file__).with_name("addon_seam.py"))
    addon_seam = importlib.util.module_from_spec(_spec)
    sys.modules.setdefault("addon_seam", addon_seam)
    _spec.loader.exec_module(addon_seam)

PREFIX = "/addons/"
REGISTRY = PREFIX + "panels.json"
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8"}
KINDS = ("html", "js", "css")
#: A card picture is the one file served for an addon that is off: the Marketplace lists those too.
IMAGE_TYPES = {".png": "image/png", ".webp": "image/webp", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}


def _files(root: str | Path) -> dict[tuple[str, str], str]:
    """`(addon, basename) -> absolute path` for every declared panel file of an enabled addon."""
    out: dict[tuple[str, str], str] = {}
    for panel in addon_seam.contributions(root).get("panels", []):
        for kind in KINDS:
            file = panel.get(kind)
            if not file:
                continue
            key = (panel["addon"], Path(file).name)
            if out.setdefault(key, file) != file:
                raise addon_seam.AddonSeamError(
                    f"addon '{key[0]}' declares two different files named {key[1]}")
    return out


def panels(root: str | Path) -> list[dict]:
    """The enabled panels with URLs, in the order `addons.py` lists them."""
    _files(root)  # a name clash is refused here too, so a URL never points at the wrong file
    return [{"addon": p["addon"], "id": p["id"], "category": p["category"],
             **({"title": p["title"]} if p.get("title") else {}),
             **{k: f"{PREFIX}{p['addon']}/{Path(p[k]).name}" if p.get(k) else None for k in KINDS},
             **({"place": p["place"]} if p.get("place") else {})}
            for p in addon_seam.contributions(root).get("panels", [])]


def asset(root: str | Path, addon: str, name: str) -> tuple[Path, str] | None:
    """The file and its content type, or None for anything not declared by an enabled addon."""
    file = _files(root).get((addon, name))
    kind = TYPES.get(Path(name).suffix)
    if file and kind:
        return Path(file), kind
    picture = addon_seam.images(root).get(addon)
    kind = IMAGE_TYPES.get(Path(name).suffix.lower())
    return (Path(picture), kind) if picture and kind and Path(picture).name == name else None


def respond(root: str | Path, url_path: str, token_ok: bool) -> tuple[int, str, bytes] | None:
    """`(status, content type, body)` for a `/addons/...` request, None when the path is not ours."""
    path = urllib.parse.unquote(urllib.parse.urlsplit(url_path).path)
    if not path.startswith(PREFIX):
        return None
    try:
        if path == REGISTRY:
            if not token_ok:
                return 401, "application/json", b'{"error": "token required"}'
            return 200, "application/json", json.dumps(panels(root)).encode()
        parts = path[len(PREFIX):].split("/")
        found = asset(root, *parts) if len(parts) == 2 else None
        if found is None:
            return 404, "text/plain", b"not found"
        return 200, found[1], found[0].read_bytes()
    except addon_seam.AddonSeamError as exc:
        return 503, "application/json", json.dumps({"error": str(exc)}).encode()
    except OSError:
        return 404, "text/plain", b"not found"
