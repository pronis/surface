"""The owner's Matrix presence, for the @jarvis watcher's live check (docs/plans/jarvis-mentions.md).

Prints presence and activity only: no message, room or token. Run before and an hour after
turning the watcher on: `PYTHONPATH=src .venv/bin/python scripts/jarvis_presence_check.py`.
An open Cinny keeps the owner online by itself, so compare with Cinny closed.
"""
from urllib.parse import quote

import httpx

from hai_surface.matrix_notify import PREFIX, _read

tok = _read("matrix-owner-token"); base = "http://127.0.0.1:18707"
h = {"Authorization": f"Bearer {tok}"}
me = httpx.get(f"{base}{PREFIX}v3/account/whoami", headers=h).json()["user_id"]
p = httpx.get(f"{base}{PREFIX}v3/presence/{quote(me)}/status", headers=h).json()
print("presence:", p.get("presence"), "last_active_ago_s:", (p.get("last_active_ago") or 0)//1000, "currently_active:", p.get("currently_active"))
