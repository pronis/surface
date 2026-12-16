"""The Talk limit: which models the owner's Talk may use (pronis D.207).

One value, `talk-ceiling.json`, which the cockpit writes here and context reads on every
request (context's `ceiling`, which restates `VALUES`). Surface holds the half context cannot
see: a subscription pick never crosses context, so the limit on it is enforced here, and so is
the dropped pick and the greyed row.

    none          no limit; also what a missing file means
    local         models on the owner's own computers only
    cloud         those, and OpenRouter models paid per token
    subscription  those, and the flat-rate plan, never a model paid per token

The limit covers models, not web search.
"""

from __future__ import annotations

import json
from pathlib import Path

from surface import statefile
from surface.pronis_env import env as read_env

NONE, LOCAL, CLOUD, SUBSCRIPTION = "none", "local", "cloud", "subscription"
VALUES = (NONE, LOCAL, CLOUD, SUBSCRIPTION)
#: Where a pick's answer is computed. `unknown` is a pick nothing here can place (a tier no
#: longer listed, a model not yet listed): whenever a limit is set it counts as outside.
OWN, FRIEND, METERED, PLAN, UNKNOWN = "own", "friend", "cloud", "subscription", "unknown"
_ALLOWED = {
    NONE: None,
    LOCAL: {OWN},
    CLOUD: {OWN, FRIEND, METERED},
    SUBSCRIPTION: {OWN, FRIEND, PLAN},
}
#: What each value reads as in the picker.
WORDS = {NONE: "No limit", LOCAL: "Own computers", CLOUD: "Paid cloud",
         SUBSCRIPTION: "Subscription"}
#: The picker's option `kind` to where it is computed; `shared` is a friend's, an own box's
#: row says `box`.
_BY_OPTION_KIND = {"local": OWN, "box": OWN, "shared": FRIEND, "cloud": METERED,
                   "subscription": PLAN, "best": OWN}


def settings_file() -> Path:
    return Path(read_env("PRONIS_TALK_CEILING_FILE")
                or Path.home() / ".config/pronis/talk-ceiling.json")


def read(path: Path | None = None) -> str:
    """The limit now. As context reads it: missing is no limit, a file that cannot be read or
    names no known value is `local`, so a broken file never lifts a limit the owner set."""
    try:
        raw = json.loads((path or settings_file()).read_text())
    except FileNotFoundError:
        return NONE
    except (OSError, ValueError):
        return LOCAL
    value = raw.get("ceiling") if isinstance(raw, dict) else None
    return value if value in VALUES else LOCAL


def write(value: object, path: Path | None = None) -> str:
    """Keep one of the four values atomically; the value kept."""
    if value not in VALUES:
        raise ValueError(f"the Talk limit is one of {', '.join(VALUES)}")
    path = path or settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    statefile.write_json(path, {"ceiling": value})
    return str(value)


def kind_of_option(option: dict) -> str:
    return _BY_OPTION_KIND.get(str(option.get("kind")), UNKNOWN)


def kind_of(pick: str, known: dict[str, str]) -> str:
    """Where a pick's answer is computed. `known` maps a picker row's id to its kind (the last
    menu built); `cloud:` and `box/` need no row, and a pick not in it is `unknown`."""
    if pick in ("", "local", "best"):
        return OWN
    if pick.startswith("cloud:"):
        return METERED
    if pick.startswith("box/"):
        return OWN
    # A `shared/` row not listed yet (a restart, before the menu opened) is a friend's until
    # context says it is one of the owner's boxes: no value but `local` tells the two apart.
    return known.get(pick, FRIEND if pick.startswith("shared/") or pick == "any-shared" else UNKNOWN)


def outside(value: str, kind: str) -> str:
    """Why a pick of this kind is outside the limit, or "" when it is inside."""
    allowed = _ALLOWED[value]
    if allowed is None or kind in allowed:
        return ""
    if kind == UNKNOWN:
        return f"Talk is limited to {WORDS[value].lower()} and this model cannot be placed"
    where = {FRIEND: "a friend's computer", METERED: "a cloud model paid per token",
             PLAN: "the subscription", OWN: "your computers"}[kind]
    return f"Talk is limited ({WORDS[value].lower()}); this one answers on {where}"
