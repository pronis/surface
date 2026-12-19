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
    await handler(gw, Connection(), None, {"web": good()})
    assert "web_error" not in sent[-1] and sent[-1]["web"]["status"] == "pending"
    assert SECRET not in json.dumps(sent[-1])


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
