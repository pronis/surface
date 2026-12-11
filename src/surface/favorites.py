"""Favourite people: their notifications still pop up while do not disturb is on.

Do not disturb (`dnd.py`) marks every notification quiet; `Gateway.emit` leaves a
Messages notice alone when `favorite` says its sender is one. It only lifts do not
disturb: a favourite writing in a group the owner has not set to All Messages stays
quiet, as it would with do not disturb off (`matrix_notify.quiet`).

Who they are is the owner's, never the repository's: `path()` on this box,
`{"matrix": {"<sender localpart>": "<who, for the owner to read>"}, "classes": ["work"]}`,
the localpart as `matrix_notify.localpart` gives it (`whatsapp_lid-…`, `signal_…`,
`slack_…`). `classes` names kinds of notice that get through whoever sent them;
`work` is the only one (`translate.is_work`: Slack, its app or its bridge). Either key
may be left out. It is read on every notice, so an edit needs no restart. No file
means no favourites.

The same file holds the owner's favourite places, `"places": ["~/Documents/vault", …]`:
the folders the terminal's directory row opens with in the composition root
(`terminals.serve._listing`).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from surface.pronis_env import env as read_env

logger = logging.getLogger(__name__)


def path() -> Path:
    """`PRONIS_FAVORITES_FILE`, else `~/.config/pronis/favorites.json`."""
    return Path(read_env("PRONIS_FAVORITES_FILE")
                or Path.home() / ".config/pronis/favorites.json")


# The kinds of notice `classes` may name, each the flag `translate` sets on its value.
CLASSES = ("work",)


def _load() -> dict:
    """The file's object; a file that cannot be read is logged as an error and gives
    none: every notice is then quiet under do not disturb, as it was before
    favourites existed, rather than the notice being lost to a raise."""
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as err:
        logger.error("favourites: %s unreadable (%s); nobody gets through", path(), err)
        return {}
    if not isinstance(data, dict):
        logger.error("favourites: %s must be an object", path())
        return {}
    return data


def read() -> frozenset[str]:
    """The favourites' localparts."""
    matrix = _load().get("matrix", {})
    if not isinstance(matrix, dict) or not all(isinstance(k, str) for k in matrix):
        logger.error("favourites: %s 'matrix' must map localparts to names", path())
        return frozenset()
    return frozenset(matrix)


def classes() -> frozenset[str]:
    """The kinds of notice that get through do not disturb (CLASSES)."""
    named = _load().get("classes", [])
    if not isinstance(named, list) or not all(c in CLASSES for c in named):
        logger.error("favourites: %s 'classes' must list some of %s", path(), CLASSES)
        return frozenset()
    return frozenset(named)


def favorite(sender: str) -> bool:
    """Whether a Messages notice's sender (a localpart) is a favourite's."""
    return bool(sender) and sender in read()


def passes(value: dict) -> bool:
    """Whether a notification's value is of a kind `classes` lets through."""
    return any(value.get(c) is True for c in classes())


def places() -> list[str]:
    """The favourite places, as written (`~` not expanded)."""
    places = _load().get("places", [])
    if not isinstance(places, list) or not all(isinstance(p, str) for p in places):
        logger.error("favourites: %s 'places' must be a list of paths", path())
        return []
    return places
