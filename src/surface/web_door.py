"""The guest assistant in a browser (D.209): the Sharing panel's "Open in a browser" row.

`~/.config/pronis/web.json` (`PRONIS_WEB_FILE`) is `{"on", "domain", "google_client_id"}` and the
Google client's secret is the file `web/google-client-secret` beside it, mode 600 in a 700 dir;
Google's downloaded `web/google-client.json`, which web.sh also reads, stands in for both.
`machine/install/web.sh` (the setup card's "Run setup") reads both and is the only thing that
installs or starts anything: this module writes the two files and reads what setup left
(`web.env`, the two user units), so a save never changes a running box by itself. The domain
and client id patterns are web.sh's, character for character.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import os
import re
import time
import zlib
from pathlib import Path

from surface import statefile
from surface.pronis_env import env as read_env

DEFAULT_FILE = "~/.config/pronis/web.json"
UNITS = ("pronis-web.service", "pronis-web-auth.service")
DOMAIN = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")
CLIENT_ID = re.compile(r"[A-Za-z0-9._-]+\.apps\.googleusercontent\.com")
#: Caddy's refusal reasons (machine/install/web/Caddyfile), the only ones shown by name.
REFUSED_REASONS = ("country", "blocklist", "rate")
#: A Google client secret is one printable token; this only keeps a pasted line break or
#: space out of the file oauth2-proxy reads, and a whole page out of the config dir.
_SECRET = re.compile(r"[\x21-\x7e]{1,512}")


def path() -> Path:
    # Read when called, so a test aims it with PRONIS_WEB_FILE.
    return Path(read_env("PRONIS_WEB_FILE", DEFAULT_FILE)).expanduser()


def secret_path() -> Path:
    return path().parent / "web" / "google-client-secret"


def env_path() -> Path:
    return path().parent / "web.env"


def read() -> dict:
    """web.json as it is, `{}` when there is none; one that is there and broken raises, since
    saving over it would drop what it held (web.sh reads the same file as off)."""
    try:
        raw = statefile.read_json(path(), {})
    except ValueError as exc:
        raise ValueError(f"{path().name} is not valid JSON; fix or delete it ({exc})") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"{path().name} is not a settings object; fix or delete it")
    return raw


def _valid(value, pattern: re.Pattern) -> str:
    return value if isinstance(value, str) and pattern.fullmatch(value) else ""


def secret_saved() -> bool:
    try:
        return secret_path().stat().st_size > 0
    except OSError:
        return False


def client_file() -> tuple[str, bool, str | None]:
    """The client id, whether a secret is there, and what is wrong, in Google's downloaded
    `google-client.json`, read as web.sh reads it: a file there that it cannot use keeps the
    site off whatever web.json holds, so it is a gap of its own."""
    file = secret_path().parent / "google-client.json"
    try:
        data = json.loads(file.read_text("utf-8"))
    except OSError:
        if not os.path.exists(file):  # as web.sh's `[ -e ]`: a folder it may not read hides the file
            return "", False, None
        data = None
    except ValueError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("web") or data.get("installed"), dict):
        return "", False, f"a {file.name} that is the JSON Google lets you download"
    if not isinstance(data.get("web"), dict):
        return "", False, (f"a Web application client: {file.name} is a Desktop client,"
                           " which cannot be used")
    client, secret = data["web"].get("client_id"), data["web"].get("client_secret")
    if not (_valid(client, CLIENT_ID) and isinstance(secret, str) and secret.strip()):
        return "", False, f"a {file.name} with a usable client_id and client_secret"
    return client, True, None


def effective(state: dict, saved: bool) -> tuple[str, bool]:
    """The client id and secret setup will use: web.json's first, the downloaded file's after."""
    client, file_secret, _ = client_file()
    return state["google_client_id"] or client, saved or file_secret


def normalized(raw: dict) -> dict:
    """What web.sh would read from `raw`: a value it would not take reads as empty."""
    return {"on": raw.get("on") is True, "domain": _valid(raw.get("domain"), DOMAIN),
            "google_client_id": _valid(raw.get("google_client_id"), CLIENT_ID)}


def missing(state: dict, saved: bool) -> list[str]:
    client, saved = effective(state, saved)
    problem = client_file()[2]
    return [name for name, have in (("a domain", state["domain"]),
                                    ("a Google client ID", client),
                                    ("the Google client secret", saved)) if not have] \
        + ([problem] if problem else [])


def _applied() -> dict[str, str] | None:
    """The `KEY=value` lines setup wrote to web.env; None when setup has not applied it."""
    try:
        lines = env_path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    return dict(line.split("=", 1) for line in lines if "=" in line)


def change(message: dict) -> None:
    """Apply `on`, `domain`, `google_client_id` and `google_client_secret` from `message`; a
    key not sent stays. Everything is checked before anything is written, so a refusal leaves
    both files as they were."""
    with statefile.locked(path()):
        _change(message)


def _change(message: dict) -> None:
    # Read under the lock, so two saves at once never drop each other's keys.
    out = dict(read())
    if "on" in message:
        if not isinstance(message["on"], bool):
            raise ValueError("on is true or false")
        out["on"] = message["on"]
    if "domain" in message:
        domain = str(message["domain"] or "").strip().lower()
        if domain and not DOMAIN.fullmatch(domain):
            raise ValueError("the domain is a hostname such as assistant.example.org: "
                             "lowercase letters, digits and dashes, at least one dot")
        out["domain"] = domain
    if "google_client_id" in message:
        client = str(message["google_client_id"] or "").strip()
        if client and not CLIENT_ID.fullmatch(client):
            raise ValueError("the Google client ID ends in .apps.googleusercontent.com")
        out["google_client_id"] = client
    secret = message.get("google_client_secret")
    if secret is not None and secret != "":
        if not isinstance(secret, str) or not _SECRET.fullmatch(secret.strip()):
            raise ValueError("the Google client secret is one word with no spaces or line breaks")
        secret = secret.strip()
    else:
        secret = None
    if out.get("on") is True:
        gaps = missing(normalized(out), secret is not None or secret_saved())
        if gaps:
            raise ValueError(f"turning it on needs {', '.join(gaps)}")
    if secret is not None:
        folder = secret_path().parent
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
        # mkstemp creates the temp file 0600, so the secret is never readable by others.
        statefile.write_text(secret_path(), secret)
    statefile.write_json(path(), out, indent=2)


def refused_log() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    return Path(base).expanduser() / "pronis" / "web" / "refused.log"


#: Each file's count, kept while its size and time stay the same: a roll never changes again,
#: so a busy day's 60 MB of rolls is parsed once, and only the live log is read again.
_COUNTED: dict[tuple, dict[str, int]] = {}


def _count(file: Path, start: float, end: float) -> dict[str, int]:
    """The refusals in `file` whose time falls in [start, end), per reason; a cut-off or broken
    line costs only itself. Raises OSError, EOFError or zlib.error when the file cannot be read."""
    info = file.stat()
    key = (str(file), info.st_mtime_ns, info.st_size, start)
    if key in _COUNTED:
        return _COUNTED[key]
    out = dict.fromkeys(REFUSED_REASONS, 0)
    opener = gzip.open if file.suffix == ".gz" else open
    with opener(file, "rt", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                entry = json.loads(line)
                ts, reason = entry["ts"], entry.get("reason")
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                continue
            if isinstance(ts, bool) or not isinstance(ts, int | float) or not start <= ts < end:
                continue
            if reason in REFUSED_REASONS:
                out[reason] += 1
    if len(_COUNTED) > 64:
        _COUNTED.clear()
    _COUNTED[key] = out
    return out


def refused_today(now: float | None = None) -> dict | None:
    """How many requests Caddy turned away today (local day), per reason and in all, from its
    `refused.log` and the rolled files next to it that were written today. Only numbers leave:
    never an address, a path or an email. None while the site is off; `{"unavailable": True}`
    when the log cannot be read. A rolled file that vanishes or is broken costs only itself."""
    try:
        if not normalized(read())["on"]:
            return None
    except ValueError:
        return None
    now = time.time() if now is None else now
    tm = time.localtime(now)
    start = time.mktime((tm.tm_year, tm.tm_mon, tm.tm_mday, 0, 0, 0, 0, 0, -1))
    end = time.mktime((tm.tm_year, tm.tm_mon, tm.tm_mday + 1, 0, 0, 0, 0, 0, -1))
    current = refused_log()
    try:
        counts = [_count(current, start, end)]
    except (OSError, EOFError, zlib.error):
        return {"unavailable": True}
    rolled = current.parent.glob("refused-*")
    for file in sorted(rolled):
        # while Caddy compresses a roll, its plain copy and the .gz both exist: count the .gz
        if file.suffix != ".gz" and file.with_name(file.name + ".gz").exists():
            continue
        try:
            if file.stat().st_mtime < start:
                continue
            counts.append(_count(file, start, end))
        except (OSError, EOFError, zlib.error):  # pruned between the listing and the read, or broken
            continue
    out = {"total": 0, **dict.fromkeys(REFUSED_REASONS, 0)}
    for counted in counts:
        for reason, n in counted.items():
            out[reason] += n
            out["total"] += n
    return out


async def _active() -> bool:
    """Both units are active; a systemctl that is missing, slow or failing counts as no."""
    try:
        process = await asyncio.create_subprocess_exec(
            "systemctl", "--user", "is-active", *UNITS,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    except OSError:
        return False
    try:
        out, _ = await asyncio.wait_for(process.communicate(), timeout=3)
    except TimeoutError:
        process.kill()
        await process.wait()
        return False
    return out.split() == [b"active"] * len(UNITS)


async def view() -> dict:
    """The row's state. `status`: `off`; `incomplete` (switched on, something missing: setup
    leaves it off); `pending` (what is saved differs from what setup applied); `on`;
    `stopped` (applied, but a unit is not active). The secret is never part of it."""
    try:
        raw = await asyncio.to_thread(read)
        state = normalized(raw)
    except ValueError as exc:
        return {"status": "error", "error": str(exc), "on": False, "domain": "",
                "google_client_id": "", "secret_saved": False, "missing": [], "refused": None}
    saved = await asyncio.to_thread(secret_saved)
    gaps = missing(state, saved)
    applied = await asyncio.to_thread(_applied)
    if not state["on"]:
        status = "off" if applied is None else "pending"
    elif gaps:
        status = "incomplete"
    elif applied is None or applied.get("WEB_DOMAIN") != state["domain"] \
            or applied.get("WEB_GOOGLE_CLIENT_ID") != effective(state, saved)[0]:
        status = "pending"
    else:
        status = "on" if await _active() else "stopped"
    # The countries web.sh would apply: an absent or malformed list filters nothing.
    cc = raw.get("countries")
    countries = cc if isinstance(cc, list) and cc and all(
        isinstance(x, str) and re.fullmatch("[A-Z]{2}", x) for x in cc) else []
    return {"status": status, **state, "countries": countries, "secret_saved": saved, "missing": gaps,
            "refused": await asyncio.to_thread(refused_today)}
