"""mailwatch.py: new mail in the dashboard's own accounts, checked on its own clock."""

import json

import httpx
import pytest

from pronis_surface import mailwatch, sources
from pronis_surface.config import Config
from pronis_surface.gateway import Gateway
from pronis_surface.translate import Translator


def inbox(*uids):
    return {"accounts": [{"account": "me@example.com", "reached": True, "messages": [
        {"uid": str(u), "uidvalidity": "1",
         "headers": {"from": "Ana <ana@example.org>", "subject": f"note {u}"}}
        for u in uids]}]}


class FakeGateway:
    def __init__(self):
        self.config = None
        self.told = []

    async def _announce(self, summary, body, **kwargs):
        self.told.append((summary, body, kwargs))


async def test_each_new_message_is_told_once_and_a_restart_forgets_nothing(monkeypatch):
    answers = iter([inbox(1), inbox(1, 2), inbox(1, 2, 3)])
    monkeypatch.setattr(sources, "engine_mail", lambda config: next(answers))
    gw = FakeGateway()
    assert await mailwatch.once(gw) == 0  # the first read learns the inbox
    assert await mailwatch.once(gw) == 1
    assert gw.told == [("Ana", "note 2", {"app_name": "me@example.com", "quiet": True,
                                         "mail": True, "opens": {"surface": "mail"}})]
    later = FakeGateway()  # a restart between: the state file carries what was held
    assert await mailwatch.once(later) == 1
    assert [body for _, body, _ in later.told] == ["note 3"]
    assert json.loads(mailwatch.state_path().read_text()) == {
        "me@example.com": [["1", "1"], ["1", "2"], ["1", "3"]]}


async def test_a_corrupt_state_file_is_said_and_never_read_as_empty(monkeypatch):
    monkeypatch.setattr(sources, "engine_mail", lambda config: inbox(1, 2))
    mailwatch.state_path().parent.mkdir(parents=True, exist_ok=True)
    mailwatch.state_path().write_text("{not json")
    with pytest.raises(ValueError):
        await mailwatch.once(FakeGateway())


async def test_the_announced_line_is_the_dashboards_mail(monkeypatch):
    """Through the real gateway: the row the cockpit draws with the inbox tray."""
    answers = iter([inbox(1), inbox(1, 2)])
    monkeypatch.setattr(sources, "engine_mail", lambda config: next(answers))
    gateway = Gateway(Config(tokens={"cockpit": "t"}, host="127.0.0.1", port=0))
    sent = []

    async def ingest(message):
        sent.extend(Translator().bus(message))

    monkeypatch.setattr(gateway, "ingest_bus", ingest)
    await mailwatch.once(gateway)
    await mailwatch.once(gateway)
    value = next(e["value"] for e in sent if e.get("name") == "notification")
    assert (value["app"], value["summary"], value["body"]) == ("me@example.com", "Ana", "note 2")
    assert (value["mail"], value["quiet"]) == ("dashboard", True)
    assert value["open"] == {"surface": "mail"}


async def test_an_engine_that_cannot_answer_waits_for_the_next_check(monkeypatch):
    def down(config):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(sources, "engine_mail", down)
    monkeypatch.setattr(mailwatch, "_minutes", lambda: 0)
    slept = []

    async def stop(seconds):
        slept.append(seconds)
        raise SystemExit

    monkeypatch.setattr(mailwatch.asyncio, "sleep", stop)
    with pytest.raises(SystemExit):
        await mailwatch.watch(FakeGateway())
    assert slept == [0]


def test_the_check_interval_is_a_setting(monkeypatch):
    monkeypatch.delenv(mailwatch.CHECK_ENV, raising=False)
    assert mailwatch._minutes() == 5
    monkeypatch.setenv(mailwatch.CHECK_ENV, "2")
    assert mailwatch._minutes() == 2
    monkeypatch.setenv(mailwatch.CHECK_ENV, "soon")
    assert mailwatch._minutes() == 5
