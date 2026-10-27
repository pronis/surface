"""Favourite people: their notifications still pop up while do not disturb is on.

Do not disturb (`dnd.py`) marks every notification quiet; `Gateway.emit` leaves a
Messages notice alone when `favorite` says its sender is one. It only lifts do not
disturb: a favourite writing in a group the owner has not set to All Messages stays
quiet, as it would with do not disturb off (`matrix_notify.quiet`).

Who they are is the owner's, never the repository's: `path()` on this box,
`{"matrix": {"<sender localpart>": "<who, for the owner to read>"}}`, the localpart
as `matrix_notify.localpart` gives it (`whatsapp_lid-…`, `signal_…`, `slack_…`). It
is read on every notice, so an edit needs no restart. No file means no favourites.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)


def path() -> Path:
    """`HAI_FAVORITES_FILE`, else `~/.config/hai/favorites.json`."""
    return Path(os.environ.get("HAI_FAVORITES_FILE")
                or Path.home() / ".config/hai/favorites.json")


def read() -> frozenset[str]:
    """The favourites' localparts. A file that cannot be read is logged as an error and
    gives none: every notice is then quiet under do not disturb, as it was before
    favourites existed, rather than the notice being lost to a raise."""
    try:
        matrix = json.loads(path().read_text(encoding="utf-8"))["matrix"]
    except FileNotFoundError:
        return frozenset()
    except (OSError, ValueError, KeyError, TypeError) as err:
        logger.error("favourites: %s unreadable (%s); nobody gets through", path(), err)
        return frozenset()
    if not isinstance(matrix, dict) or not all(isinstance(k, str) for k in matrix):
        logger.error("favourites: %s 'matrix' must map localparts to names", path())
        return frozenset()
    return frozenset(matrix)


def favorite(sender: str) -> bool:
    """Whether a Messages notice's sender (a localpart) is a favourite's."""
    return bool(sender) and sender in read()
