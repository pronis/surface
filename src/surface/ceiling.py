"""The Talk limit: which models the owner's Talk may use (pronis D.207).

One value, `talk-ceiling.json`, which the cockpit writes here and context reads on every
request (context's `ceiling`, which restates `VALUES`). Surface holds the half context cannot
see: a subscription pick never crosses context, so the limit on it is enforced here, and so is
the dropped pick and the greyed row.

    none          no limit; also what a missing file means
    local         no cloud: the owner's own computers, and friends' where privacy mode lets them
    cloud         those, and OpenRouter models paid per token
    subscription  those, and the flat-rate plan, never a model paid per token

Whether a friend's computer may answer is the owner's privacy setting, which context keeps at
every value, so it is never this limit's to refuse. The limit covers models, not web search.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from surface import statefile
from surface.pronis_env import env as read_env

logger = logging.getLogger(__name__)

NONE, LOCAL, CLOUD, SUBSCRIPTION = "none", "local", "cloud", "subscription"
VALUES = (NONE, LOCAL, CLOUD, SUBSCRIPTION)
#: Where a pick's answer is computed. `unknown` is a pick nothing here can place (a tier no
#: longer listed, a model not yet listed): whenever a limit is set it counts as outside.
#: `computer` is the owner's or a friend's.
COMPUTER, METERED, PLAN, UNKNOWN = "computer", "cloud", "subscription", "unknown"
_ALLOWED = {
    NONE: None,
    LOCAL: {COMPUTER},
    CLOUD: {COMPUTER, METERED},
    SUBSCRIPTION: {COMPUTER, PLAN},
}
#: What each value reads as in the picker.
WORDS = {NONE: "No limit", LOCAL: "No cloud", CLOUD: "Paid cloud",
         SUBSCRIPTION: "Subscription"}
#: The picker's option `kind` to where it is computed.
_BY_OPTION_KIND = {"local": COMPUTER, "box": COMPUTER, "shared": COMPUTER, "cloud": METERED,
                   "subscription": PLAN, "best": COMPUTER}


def settings_file() -> Path:
    return Path(read_env("PRONIS_TALK_CEILING_FILE")
                or Path.home() / ".config/pronis/talk-ceiling.json")


def state(path: Path | None = None) -> tuple[str, str]:
    """The limit now, and why its file is damaged ("" when it is not). As context reads it:
    missing is no limit, a file that cannot be read or names no known value is `local`, so a
    broken file never lifts a limit the owner set; the picker says so and lets him write it
    again."""
    path = path or settings_file()
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        return NONE, ""
    except (OSError, ValueError) as exc:
        logger.warning("the Talk limit file %s cannot be read (%s); treating it as local", path, exc)
        return LOCAL, "cannot be read"
    value = raw.get("ceiling") if isinstance(raw, dict) else None
    if value in VALUES:
        return value, ""
    logger.warning("the Talk limit file %s holds %r; treating it as local", path, value)
    return LOCAL, "holds no known value"


def read(path: Path | None = None) -> str:
    return state(path)[0]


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
    menu built), which a tier needs; a pick nothing places is `unknown`."""
    if pick in ("", "local", "best", "any-shared") or pick.startswith(("box/", "shared/")):
        return COMPUTER
    if pick.startswith("cloud:"):
        return METERED
    return known.get(pick, UNKNOWN)


def outside(value: str, kind: str) -> str:
    """Why a pick of this kind is outside the limit, or "" when it is inside."""
    allowed = _ALLOWED[value]
    if allowed is None or kind in allowed:
        return ""
    if kind == UNKNOWN:
        return f"Talk is limited ({WORDS[value].lower()}) and this model cannot be placed"
    where = {METERED: "a cloud model paid per token", PLAN: "the subscription"}[kind]
    return f"Talk is limited ({WORDS[value].lower()}); this one answers on {where}"
