"""The Sharing panel's "Open in a browser" row (web_door.py): what it writes for web.sh, what
it refuses, and what status it reads back. Every domain, client id and secret is made up and
every path is a temp one (conftest points PRONIS_SHARING_FILE; this points PRONIS_WEB_FILE)."""

from __future__ import annotations

import json
import re
import stat
from pathlib import Path

import pytest

from surface import web_door
from surface.handlers import sharing

CLIENT = "123-abc.apps.googleusercontent.com"
SECRET = "GOCSPX-made-up-secret"
INSTALL = Path(__file__).resolve().parents[2] / "machine" / "install" / "web.sh"


@pytest.fixture(autouse=True)
def web_in_tmp(monkeypatch, tmp_path):
    monkeypatch.setenv("PRONIS_WEB_FILE", str(tmp_path / "cfg" / "web.json"))


def good(**over):
    return {"on": True, "domain": "assistant.example.org", "google_client_id": CLIENT,
            "google_client_secret": SECRET, **over}


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_a_save_writes_web_json_and_a_private_secret_in_a_private_dir(tmp_path):
    web_door.change(good())
    assert json.loads(web_door.path().read_text()) == {
        "on": True, "domain": "assistant.example.org", "google_client_id": CLIENT}
    assert web_door.secret_path().read_text() == SECRET
    assert mode(web_door.secret_path()) == 0o600
    assert mode(web_door.secret_path().parent) == 0o700
    assert sorted(p.name for p in web_door.secret_path().parent.iterdir()) == ["google-client-secret"]


def test_a_loose_secret_dir_is_tightened_and_an_empty_secret_keeps_the_saved_one():
    folder = web_door.secret_path().parent
    folder.mkdir(parents=True, mode=0o755)
    web_door.change(good())
    assert mode(folder) == 0o700
    web_door.change({"google_client_secret": "", "domain": "other.example.org"})
    assert web_door.secret_path().read_text() == SECRET
    assert json.loads(web_door.path().read_text())["domain"] == "other.example.org"


@pytest.mark.parametrize("message, said", [
    ({"domain": "Assistant.Example.org/x"}, "hostname"),
    ({"domain": "localhost"}, "hostname"),
    ({"domain": "-a.example.org"}, "hostname"),
    ({"google_client_id": "123.apps.example.com"}, "googleusercontent"),
    ({"google_client_secret": "two words"}, "one word"),
    ({"google_client_secret": "line\nbreak"}, "one word"),
    ({"on": "yes"}, "true or false"),
])
def test_bad_input_is_refused_and_nothing_is_written(message, said):
    with pytest.raises(ValueError, match=said):
        web_door.change(good(**message) if "on" not in message else message)
    assert not web_door.path().exists()
    assert not web_door.secret_path().exists()


def test_it_cannot_be_switched_on_while_anything_is_missing_but_can_be_saved_off():
    with pytest.raises(ValueError, match="a domain, a Google client ID, the Google client secret"):
        web_door.change({"on": True})
    web_door.change({"domain": "assistant.example.org"})
    assert json.loads(web_door.path().read_text()) == {"domain": "assistant.example.org"}
    with pytest.raises(ValueError, match="the Google client secret"):
        web_door.change({"on": True, "google_client_id": CLIENT})
    assert "on" not in json.loads(web_door.path().read_text())


def test_a_broken_web_json_is_refused_never_saved_over():
    web_door.path().parent.mkdir(parents=True)
    web_door.path().write_text("{half")
    with pytest.raises(ValueError, match="not valid JSON"):
        web_door.change({"domain": "assistant.example.org"})
    assert web_door.path().read_text() == "{half"


def test_other_keys_in_web_json_stay():
    web_door.path().parent.mkdir(parents=True)
    web_door.path().write_text(json.dumps({"keep": 1}))
    web_door.change({"domain": "assistant.example.org"})
    assert json.loads(web_door.path().read_text())["keep"] == 1


def test_the_patterns_are_web_shs_own():
    text = INSTALL.read_text() if INSTALL.exists() else ""
    if not text:
        pytest.skip("the web door's install side is not beside this checkout")
    found = re.findall(r'ok\(c\.get\("(?:domain|google_client_id)"\), r"([^"]+)"\)', text)
    assert found == [web_door.DOMAIN.pattern, web_door.CLIENT_ID.pattern]


async def status(monkeypatch, active=True):
    async def units():
        return active
    monkeypatch.setattr(web_door, "_active", units)
    return await web_door.view()


async def test_the_status_walks_off_incomplete_pending_on_and_stopped(monkeypatch):
    assert (await status(monkeypatch))["status"] == "off"
    web_door.change({"domain": "assistant.example.org"})
    assert (await status(monkeypatch))["status"] == "off"

    web_door.path().write_text(json.dumps({"on": True, "domain": "assistant.example.org"}))
    seen = await status(monkeypatch)
    assert seen["status"] == "incomplete"
    assert seen["missing"] == ["a Google client ID", "the Google client secret"]

    web_door.change(good())
    assert (await status(monkeypatch))["status"] == "pending"

    web_door.env_path().write_text(
        f"PRONIS_WEB_PORT=1\nWEB_DOMAIN=assistant.example.org\nWEB_GOOGLE_CLIENT_ID={CLIENT}\n")
    seen = await status(monkeypatch)
    assert seen["status"] == "on" and seen["secret_saved"] is True
    assert (await status(monkeypatch, active=False))["status"] == "stopped"

    web_door.change({"domain": "moved.example.org"})
    assert (await status(monkeypatch))["status"] == "pending"
    web_door.change({"on": False})
    assert (await status(monkeypatch))["status"] == "pending"  # off, but setup has not stopped it


async def test_the_view_never_carries_the_secret(monkeypatch):
    web_door.change(good())
    assert SECRET not in json.dumps(await status(monkeypatch))


async def test_a_broken_file_reads_as_an_error_status_not_a_dead_panel(monkeypatch):
    web_door.path().parent.mkdir(parents=True)
    web_door.path().write_text("[1]")
    seen = await status(monkeypatch)
    assert seen["status"] == "error" and "settings object" in seen["error"]


async def test_units_down_or_systemctl_missing_count_as_not_active(monkeypatch):
    async def none(*a, **k):
        raise FileNotFoundError("systemctl")
    monkeypatch.setattr("asyncio.create_subprocess_exec", none)
    assert await web_door._active() is False


async def test_the_real_unit_check_answers_without_a_web_site_here():
    assert await web_door._active() in (True, False)  # a box without the units: inactive, no raise


def test_a_google_email_is_a_friend_like_any_login():
    out = sharing.apply({}, {"add_guest": " Friend@Example.org ", "daily_tokens": 500})
    assert out["guests"] == {"friend@example.org": {"daily_tokens": 500}}
    assert sharing.normalized(out)["guests"]["friend@example.org"]["daily_tokens"] == 500
    with pytest.raises(ValueError, match="Google email"):
        sharing.apply({}, {"add_guest": "two words", "daily_tokens": 5})


async def test_the_panel_answers_a_web_save_and_says_a_refusal_on_its_row(monkeypatch):
    from surface.gateway import Gateway
    from tests.test_sharing import config

    sent = []

    class Connection:
        async def send(self, text):
            sent.append(json.loads(text)["value"])

    async def units():
        return True
    monkeypatch.setattr(web_door, "_active", units)

    async def nothing(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(sharing, "tailscale", nothing)
    monkeypatch.setattr(sharing.sources, "guest_usage", nothing)
    monkeypatch.setattr(sharing.sources, "guest_queue", nothing)
    gw = Gateway(config())
    handler = sharing.on_sharing_set
    await handler(gw, Connection(), None, {"web": good(domain="bad domain")})
    assert "hostname" in sent[-1]["web_error"] and sent[-1]["web"]["status"] == "off"
    assert "web_saved" not in sent[-1]
    await handler(gw, Connection(), None, {"web": good()})
    assert "web_error" not in sent[-1] and sent[-1]["web"]["status"] == "pending"
    assert sent[-1]["web_saved"] is True  # the panel empties its fields on this answer alone
    assert SECRET not in json.dumps(sent[-1])
    await handler(gw, Connection(), None, {"web": {"on": True}})
    assert sent[-1]["web_saved"] is False  # the switch alone saved no field


def google_file(client=CLIENT, secret=SECRET) -> Path:
    """Google's "Download JSON" for a Web application client, where web.sh reads it."""
    file = web_door.path().parent / "web" / "google-client.json"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps({"web": {"client_id": client, "client_secret": secret,
                                        "redirect_uris": []}}))
    return file


async def test_a_downloaded_google_file_stands_in_for_the_id_and_secret_as_web_sh_reads_it(monkeypatch):
    google_file()
    web_door.change({"on": True, "domain": "assistant.example.org"})
    seen = await status(monkeypatch)
    assert seen["status"] == "pending" and seen["missing"] == []
    web_door.env_path().write_text(
        f"WEB_DOMAIN=assistant.example.org\nWEB_GOOGLE_CLIENT_ID={CLIENT}\n")
    assert (await status(monkeypatch))["status"] == "on"


@pytest.mark.parametrize("file", [{"installed": {"client_id": CLIENT, "client_secret": SECRET}},
                                  {"web": {"client_id": "not-a-client", "client_secret": SECRET}},
                                  {"web": {"client_id": CLIENT, "client_secret": " "}}, [1]])
def test_a_google_file_web_sh_would_refuse_stands_in_for_nothing(file):
    google_file().write_text(json.dumps(file))
    with pytest.raises(ValueError, match="a Google client ID, the Google client secret"):
        web_door.change({"on": True, "domain": "assistant.example.org"})


def test_a_google_file_setup_cannot_use_keeps_it_off_even_with_everything_else_saved():
    """web.sh stops at a file it cannot use, whatever web.json holds: the panel says so too."""
    web_door.change(good(on=False))
    google_file().write_text(json.dumps({"installed": {"client_id": CLIENT, "client_secret": SECRET}}))
    with pytest.raises(ValueError, match="google-client.json is a Desktop client"):
        web_door.change({"on": True})


# --- today's refused requests (D.209 chunk 5d): a count per reason, read from Caddy's log ---

def _line(ts, reason, status=403, ip="203.0.113.9", uri="/secret/path?e=friend@example.org"):
    """A refused.log line as the Caddyfile's `log` block writes it (json, headers cut)."""
    return json.dumps({
        "level": "info", "ts": ts, "logger": "http.log.access.log0",
        "msg": "handled request", "request": {
            "remote_ip": ip, "remote_port": "51234", "client_ip": ip, "proto": "HTTP/2.0",
            "method": "GET", "host": "assistant.example.org", "uri": uri},
        "bytes_read": 0, "user_id": "", "duration": 0.0001, "size": 0, "status": status,
        "reason": reason})


@pytest.fixture
def refused(monkeypatch, tmp_path):
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    folder = state / "pronis" / "web"
    folder.mkdir(parents=True)
    web_door.change(good())
    return folder


def _today_noon():
    import time
    now = time.localtime()
    return time.mktime((now.tm_year, now.tm_mon, now.tm_mday, 12, 0, 0, 0, 0, -1))


def test_the_count_is_nothing_while_the_site_is_off(refused):
    (refused / "refused.log").write_text(_line(_today_noon(), "rate", 429) + "\n")
    web_door.change({"on": False})
    assert web_door.refused_today() is None


def test_an_empty_log_counts_zero_and_a_missing_one_is_not_available(refused):
    (refused / "refused.log").write_text("")
    assert web_door.refused_today() == {"total": 0, "country": 0, "blocklist": 0, "rate": 0}
    (refused / "refused.log").unlink()
    assert web_door.refused_today() == {"unavailable": True}


def test_it_counts_today_per_reason_and_leaves_yesterday_out(refused):
    noon = _today_noon()
    lines = ([_line(noon, "country", 0)] * 3 + [_line(noon + 60, "blocklist")] * 2
             + [_line(noon + 120, "rate", 429), _line(noon - 86400, "rate", 429),
                _line(noon - 90000, "country", 0), _line(noon + 86400, "country", 0)])
    (refused / "refused.log").write_text("\n".join(lines) + "\n")
    assert web_door.refused_today() == {"total": 6, "country": 3, "blocklist": 2, "rate": 1}


def test_the_total_is_the_sum_of_the_reasons_shown(refused):
    """A logged line with no reason (a 421 to a wrong host name) is not one of the three shown."""
    noon = _today_noon()
    other = json.loads(_line(noon, "rate", 429))
    del other["reason"]
    (refused / "refused.log").write_text("\n".join([_line(noon, "country", 0), json.dumps(other)]) + "\n")
    assert web_door.refused_today() == {"total": 1, "country": 1, "blocklist": 0, "rate": 0}


def test_a_cut_off_last_line_and_garbage_cost_only_themselves(refused):
    noon = _today_noon()
    whole = _line(noon, "rate", 429)
    (refused / "refused.log").write_text(
        "\n".join([whole, "not json at all", '{"ts": "x", "reason": "rate"}', "[1, 2]",
                   _line(noon, "country", 0)[:40]]))
    assert web_door.refused_today() == {"total": 1, "country": 0, "blocklist": 0, "rate": 1}


def test_a_rolled_sibling_modified_today_counts_and_an_old_one_does_not(refused):
    import gzip
    import os
    noon = _today_noon()
    (refused / "refused.log").write_text(_line(noon, "rate", 429) + "\n")
    (refused / "refused-2026-12-19T10-00-00.000.log").write_text(_line(noon, "country", 0) + "\n")
    with gzip.open(refused / "refused-2026-12-19T09-00-00.000.log.gz", "wt") as out:
        out.write(_line(noon, "blocklist") + "\n")
    old = refused / "refused-2026-12-01T09-00-00.000.log"
    old.write_text(_line(noon, "country", 0) + "\n")
    os.utime(old, (noon - 10 * 86400,) * 2)
    assert web_door.refused_today() == {"total": 3, "country": 1, "blocklist": 1, "rate": 1}


def test_a_busy_day_is_counted_whole_in_the_log_and_at_the_end_of_a_gzipped_roll(refused):
    """A scanner storm is what the line is for: past 5 MB nothing is cut, and a roll holding
    yesterday then today counts today's lines at its end."""
    import gzip
    noon = _today_noon()
    many = 15000  # about 6 MB of real-shaped lines
    (refused / "refused.log").write_text((_line(noon, "rate", 429) + "\n") * many)
    with gzip.open(refused / "refused-2026-12-19T09-00-00.000.log.gz", "wt") as out:
        out.write((_line(noon - 86400, "rate", 429) + "\n") * many)
        out.write(_line(noon, "country", 0) + "\n")
    assert web_door.refused_today() == {"total": many + 1, "country": 1, "blocklist": 0, "rate": many}


def test_a_roll_being_compressed_is_counted_once(refused):
    import gzip
    noon = _today_noon()
    (refused / "refused.log").write_text("")
    (refused / "refused-2026-12-19T09-00-00.000.log").write_text(_line(noon, "rate", 429) + "\n")
    with gzip.open(refused / "refused-2026-12-19T09-00-00.000.log.gz", "wt") as out:
        out.write(_line(noon, "rate", 429) + "\n")
    assert web_door.refused_today()["total"] == 1


def test_a_corrupt_or_vanished_roll_costs_only_itself_and_the_panel_still_answers(refused):
    import gzip
    noon = _today_noon()
    (refused / "refused.log").write_text(_line(noon, "rate", 429) + "\n")
    good = gzip.compress((_line(noon, "country", 0) + "\n").encode())
    (refused / "refused-2026-12-19T08-00-00.000.log.gz").write_bytes(good[:12] + bytes([good[12] ^ 0xFF]) + good[13:])
    (refused / "refused-2026-12-19T07-00-00.000.log").symlink_to(refused / "pruned-by-caddy")
    assert web_door.refused_today()["total"] == 1


def test_the_figures_carry_no_address_path_or_email(refused):
    (refused / "refused.log").write_text(_line(_today_noon(), "rate", 429) + "\n")
    text = json.dumps(web_door.refused_today())
    assert "203.0.113" not in text and "secret" not in text and "@" not in text


async def test_the_panel_view_carries_it_only_when_the_site_is_on(refused):
    (refused / "refused.log").write_text(_line(_today_noon(), "rate", 429) + "\n")
    assert (await web_door.view())["refused"]["total"] == 1
    web_door.change({"on": False})
    assert (await web_door.view())["refused"] is None


def test_a_broken_roll_costs_only_itself_and_the_log_itself_unreadable_is_not_available(refused):
    noon = _today_noon()
    (refused / "refused.log").write_text(_line(noon, "rate", 429) + "\n")
    (refused / "refused-2026-12-19T09-00-00.000.log.gz").write_bytes(b"\x1f\x8bnot gzip")
    assert web_door.refused_today()["total"] == 1
    (refused / "refused.log").unlink()
    (refused / "refused.log").mkdir()  # exists but cannot be read as a file
    assert web_door.refused_today() == {"unavailable": True}


def test_a_saved_but_unapplied_site_puts_run_setup_on_the_card(tmp_path):
    import asyncio

    from surface.handlers import setup as setup_handler
    cfg = tmp_path / "cfg"
    (cfg / "web").mkdir(parents=True)
    (cfg / "web.json").write_text(json.dumps(
        {"on": True, "domain": "ai.example.org", "google_client_id": "1-a.apps.googleusercontent.com"}))
    (cfg / "web" / "google-client-secret").write_text("s3cret")
    state = {"done": True, "steps": [{"id": "setup", "ok": True}]}

    pending = asyncio.run(setup_handler.with_web(dict(state)))
    assert pending["done"] is False
    assert [s["id"] for s in pending["steps"]] == ["setup", "web"]

    (cfg / "web.env").write_text("WEB_DOMAIN=ai.example.org\nWEB_GOOGLE_CLIENT_ID=1-a.apps.googleusercontent.com\n")
    applied = asyncio.run(setup_handler.with_web(dict(state)))
    assert applied == state


def test_saved_site_settings_start_setup_by_themselves_once_per_settings(tmp_path, monkeypatch):
    """Switching the site on waited for a Run setup press nothing asked for (owner, 2026-12-21): the card's read
    and the Sharing panel both ask the composition to start install.sh, keyed by the settings saved."""
    import asyncio

    from surface import setup
    from surface.handlers import setup as setup_handler
    asked = []

    async def web_setup(key, argv=None):
        asked.append(key)
        return {"setup": "running"}
    monkeypatch.setattr(setup, "web_setup", web_setup)
    cfg = tmp_path / "cfg"
    (cfg / "web").mkdir(parents=True)
    (cfg / "web.json").write_text(json.dumps(
        {"on": True, "domain": "ai.example.org", "google_client_id": "1-a.apps.googleusercontent.com"}))
    (cfg / "web" / "google-client-secret").write_text("s3cret")
    state = {"done": True, "steps": [{"id": "setup", "ok": True}]}

    step = asyncio.run(setup_handler.with_web(dict(state)))["steps"][-1]
    assert step["detail"] == "its settings changed since setup last ran: setup is applying them by itself"
    assert step["quiet"] is True and len(asked) == 1 and re.fullmatch(r"[0-9a-f]{16}", asked[0])
    asyncio.run(setup_handler.with_web(dict(state)))
    assert asked[1] == asked[0], "the same settings ask with the same key, so setup_state starts one run"
    (cfg / "web.json").write_text(json.dumps(
        {"on": True, "domain": "chat.example.org", "google_client_id": "1-a.apps.googleusercontent.com"}))
    asyncio.run(setup_handler.with_web(dict(state)))
    assert asked[2] != asked[0], "a new domain is a new run"

    async def ended(key, argv=None):
        return {"setup": "failed"}
    monkeypatch.setattr(setup, "web_setup", ended)
    step = asyncio.run(setup_handler.with_web(dict(state)))["steps"][-1]
    assert step["detail"] == ("its settings changed since setup last ran: the setup run it started by itself"
                              " did not finish; Run setup to apply them")
    assert step["quiet"] is False

    async def broken(key, argv=None):
        raise setup.SetupError("no setup check")
    monkeypatch.setattr(setup, "web_setup", broken)
    step = asyncio.run(setup_handler.with_web(dict(state)))["steps"][-1]
    assert step["detail"] == "its settings changed since setup last ran: Run setup to apply them (no setup check)"

    async def elsewhere(key, argv=None):
        return {"setup": "", "note": "pronis: setup starts by itself only from the box's own checkout"}
    monkeypatch.setattr(setup, "web_setup", elsewhere)
    step = asyncio.run(setup_handler.with_web(dict(state)))["steps"][-1]
    assert step["detail"].endswith("Run setup to apply them (pronis: setup starts by itself only from the box's own checkout)")

    # A folder it may not read (a root-owned web/, as a sudo run leaves it) never breaks the panel or the card.
    (cfg / "web").chmod(0)
    try:
        view = asyncio.run(web_door.view())
        # web.sh's `[ -e ]` sees no file there, so the panel names only the secret it lacks, as web.sh does.
        assert view["status"] == "incomplete" and not any("google-client.json" in m for m in view["missing"]), view
        assert asyncio.run(setup_handler.with_web(dict(state))) == state, "nothing to apply: setup starts nothing"
    finally:
        (cfg / "web").chmod(0o700)

    # The cockpit's card read and the Sharing view arrive together: one asks at a time, so the second sees the
    # first's record instead of starting a second run beside it.
    inside, most = [0], [0]

    async def slow(key, argv=None):
        inside[0] += 1
        most[0] = max(most[0], inside[0])
        await asyncio.sleep(0.05)  # as long as both reads take to arrive; the subprocess takes longer
        inside[0] -= 1
        return {"setup": "running"}
    monkeypatch.setattr(setup, "web_setup", slow)

    async def together():
        await asyncio.gather(setup_handler.with_web(dict(state)), setup_handler.with_web(dict(state)))
    asyncio.run(together())
    assert most[0] == 1

    (cfg / "web.env").write_text("WEB_DOMAIN=chat.example.org\nWEB_GOOGLE_CLIENT_ID=1-a.apps.googleusercontent.com\n")
    monkeypatch.setattr(setup, "web_setup", web_setup)
    before = len(asked)
    assert asyncio.run(setup_handler.with_web(dict(state))) == state and len(asked) == before, "applied: nothing starts"


async def test_the_view_says_which_countries_the_site_answers(monkeypatch):
    web_door.change(good())
    assert (await status(monkeypatch))["countries"] == []
    web_door.path().write_text(json.dumps({**json.loads(web_door.path().read_text()), "countries": ["BE"]}))
    assert (await status(monkeypatch))["countries"] == ["BE"]
    # web.sh refuses a malformed list and changes nothing, so the panel never shows it as a filter
    web_door.path().write_text(json.dumps({**json.loads(web_door.path().read_text()), "countries": ["be"]}))
    assert (await status(monkeypatch))["countries"] == []
