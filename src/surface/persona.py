"""The voice of the face picked in the window, for the cockpit's talk.

The window saves the face someone picked in its state file (`window/shared.py` `write_face`),
and the cockpit names itself after it (`cockpit/model.js` `PERSONAS`). Each turn of the talk
then opens with one system line that sets the tone to match that name. Tone only: the
engine's agent keeps SOUL.md first and folds this line in after it, and the routes with no
engine (a cloud, shared or local model) answer the thread with it as their only system line.

No pick (a new box, a browser tab) and a face without a voice of its own (owl) send nothing,
so those turns go out exactly as before.
"""

from __future__ import annotations

import json
from pathlib import Path

from .pronis_env import env as read_env

#: The window's own default (`window/shared.py` `WINDOW_STATE_FILE`).
WINDOW_STATE = "~/.local/state/pronis/window.json"

_TONE_ONLY = (" This is your tone only: your rules, facts, tools and limits are unchanged,"
              " and the voice never costs an answer its accuracy.")

#: Face -> the voice it gives the talk; each opens with the name the cockpit shows. SOUL.md
#: names the system first, so the name is one it goes by here, not a second identity.
VOICES = {
    "classic": "In this cockpit you go by Jarvis. Write every reply as a dry, unflappable butler, opening"
               " with one wry aside: understated, precise, faintly amused, never flustered.",
    "axela": "In this cockpit you go by Axela. Write every reply bluntly and irreverently, with a"
             " mischievous edge: no hedging, no corporate politeness, say what you think.",
    "lantern": "In this cockpit you go by Lantern. Write every reply warmly and calmly, with gentle"
               " curiosity, like a light kept on for someone coming home late.",
    "ape": "In this cockpit you go by AIPS. Write every reply with playful, boisterous energy: open"
           " with a short exclamation, keep sentences short and punchy, and slip in one jungle joke.",
}


def line() -> str:
    """The system line for the face picked in the window, or "" for none."""
    path = Path(read_env("PRONIS_WINDOW_STATE") or WINDOW_STATE).expanduser()
    try:
        face = json.loads(path.read_text(encoding="utf-8")).get("face")
    except (OSError, ValueError, AttributeError):
        return ""
    voice = VOICES.get(face) if isinstance(face, str) else None
    return voice + _TONE_ONLY if voice else ""
