"""Privacy mode's switch on the Trust panel (pronis D.199): the file hai-context's unit reads,
the restart that makes it bind, and what the panel is told."""

from __future__ import annotations

import asyncio

import pytest

from surface import privacy, sources


@pytest.fixture
def privacy_file(tmp_path, monkeypatch):
    path = tmp_path / "privacy.env"
    monkeypatch.setattr(privacy, "PRIVACY_FILE", path)
    return path


@pytest.mark.parametrize("mode, line", [("off", "PRONIS_CONTEXT_LOCAL_ONLY=0"),
                                        ("cloud", "PRONIS_CONTEXT_LOCAL_ONLY=cloud"),
                                        ("strict", "PRONIS_CONTEXT_LOCAL_ONLY=1")])
def test_each_position_writes_the_line_context_reads_and_restarts_it(privacy_file, mode, line):
    restarted = []
    assert privacy.switch(mode, restart=restarted.append) == mode
    assert privacy_file.read_text() == line + "\n"
    assert privacy_file.stat().st_mode & 0o077 == 0
    assert restarted == [privacy.CONTEXT_UNIT]
    assert privacy.chosen() == mode


@pytest.mark.parametrize("raw, mode", [
    (None, "off"),  # no file: a box installed before the setting, off
    ("PRONIS_CONTEXT_LOCAL_ONLY=cloud\n", "cloud"),
    ("PRONIS_CONTEXT_LOCAL_ONLY=1\n", "strict"),
    ("# a comment\nPRONIS_CONTEXT_LOCAL_ONLY=yes\n", "strict"),  # as context reads it: never off
    ("PRONIS_CONTEXT_LOCAL_ONLY=0\n", "off"),
    ("PRONIS_CONTEXT_LOCAL_ONLY=cloud\n", "cloud"),
])
def test_the_file_reads_as_context_reads_it(privacy_file, raw, mode):
    if raw is not None:
        privacy_file.write_text(raw)
    assert privacy.chosen() == mode


def test_an_unknown_position_is_refused_and_nothing_is_written(privacy_file):
    with pytest.raises(privacy.PrivacyError):
        privacy.switch("paranoid", restart=lambda unit: None)
    assert not privacy_file.exists()


def test_a_failed_restart_says_so_and_keeps_the_choice_for_the_next_start(privacy_file):
    def refuse(unit):
        raise privacy.PrivacyError("systemctl restart failed: unit not found")

    with pytest.raises(privacy.PrivacyError, match="unit not found"):
        privacy.switch("strict", restart=refuse)
    assert privacy.chosen() == "strict"


def test_the_budget_frame_carries_what_is_chosen_and_what_is_in_force(privacy_file):
    privacy_file.write_text("PRONIS_CONTEXT_LOCAL_ONLY=cloud\n")
    frame = sources.budget_frame({"day": "2026-12-11", "tokens_spent": 0},
                                 {"local_only": False, "strict": False}, "partner")
    cloud = frame["data"]["cloud"]
    # Chosen cloud only, still off in the running proxy: the restart has not landed yet.
    assert (frame["data"]["privacy"], cloud["local_only"], cloud["strict"]) == ("cloud", False, False)


def test_a_pronis_line_beats_a_hai_line_whatever_the_order(privacy_file):
    """Context prefers the new name over the old one, so the panel must lit the same position."""
    privacy_file.write_text("PRONIS_CONTEXT_LOCAL_ONLY=0\nHAI_CONTEXT_LOCAL_ONLY=1\n")
    assert privacy.chosen() == "off"
    privacy_file.write_text("HAI_CONTEXT_LOCAL_ONLY=1\n")
    assert privacy.chosen() == "strict"  # the old name alone still counts


async def test_two_sockets_pressing_at_once_switch_one_after_the_other(monkeypatch):
    import threading
    import time
    from types import SimpleNamespace

    from surface.handlers import policy

    log, guard = [], threading.Lock()

    def slow_switch(mode):
        with guard:
            log.append("in")
        time.sleep(0.05)
        with guard:
            log.append("out")
        return mode

    async def cloud_mode(config, **_):
        return {"local_only": True, "strict": True}

    class Gw:
        config = None
        state = SimpleNamespace(state={})

        async def private(self, connection, name, produce):
            await asyncio.to_thread(produce)

    monkeypatch.setattr(privacy, "switch", slow_switch)
    monkeypatch.setattr(sources, "cloud_mode", cloud_mode)
    press = policy.on_privacy(Gw(), None, None, {"mode": "strict"})
    await asyncio.gather(press, policy.on_privacy(Gw(), None, None, {"mode": "cloud"}))
    assert log == ["in", "out", "in", "out"]


async def test_a_poll_that_began_before_a_switch_does_not_publish_the_old_ledger(
        privacy_file, tmp_path):  # fmt: skip
    from surface.config import Config
    from tests.fakes import AGENT_SPEND_BODY, RUN_SPEND_BODY, FakeContext, dream_toml

    class Switching(FakeContext):
        """The first ledger read is answered by the old proxy, and the switch lands meanwhile."""

        def handler(self, request):
            answer = super().handler(request)
            if request.url.path == "/v1/cloud/ledger":
                if not getattr(self, "switched", False):
                    self.switched = True
                    privacy.switch("strict", restart=lambda unit: None)
                    self.ledger = {**self.ledger, "local_only": True, "strict": True}
            return answer

    fake = Switching()
    config = Config(tokens={"gateway": "t"}, budget_poll_s=0,
                    dream_toml=dream_toml(tmp_path / "dream.toml", "partner"))
    gen = sources.poll_budget(config, transport=fake.transport,
                              agent_spend=lambda: AGENT_SPEND_BODY,
                              run_spend=lambda: RUN_SPEND_BODY)
    try:
        frame = await asyncio.wait_for(gen.__anext__(), 2)
    finally:
        await gen.aclose()
    assert frame["data"]["cloud"]["strict"] is True
