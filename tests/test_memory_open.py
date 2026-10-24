"""A memory tier clicked on the Memory panel opens in Obsidian or the file manager."""

from __future__ import annotations

import asyncio
import json
import os
import time

import pytest
from websockets.asyncio.client import connect

from hai_surface import memory_open
from hai_surface.agui import EventType as AG
from hai_surface.config import Config
from hai_surface.gateway import Gateway
from tests.test_gateway import TOKEN, read_until


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A snapshot naming four stores, and an Obsidian list with a symlink vault."""
    field = tmp_path / "state" / "memoryfield"
    (field / "pages").mkdir(parents=True)
    facts = tmp_path / "openjarvis" / "memory_facts.jsonl"
    facts.parent.mkdir()
    facts.write_text("{}\n")
    vault = tmp_path / "Documents" / "memoryfield"
    vault.mkdir(parents=True)
    (vault / "this-box").symlink_to(field / "pages")
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text(json.dumps({"memory": {"tiers": [
        {"tier": "facts", "store": str(facts)},
        {"tier": "memoryfield", "store": str(field)},
        {"tier": "anneal", "store": "unset"},
        {"tier": "gone", "store": str(tmp_path / "nowhere.db")},
    ]}}))
    (tmp_path / "config" / "obsidian").mkdir(parents=True)
    (tmp_path / "config" / "obsidian" / "obsidian.json").write_text(
        json.dumps({"vaults": {"a": {"path": str(vault)}}}))
    monkeypatch.setenv("HAI_SNAPSHOT", str(snapshot))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return tmp_path


def test_the_memoryfield_opens_its_vault_in_obsidian(box):
    assert memory_open.uri("memoryfield") == "obsidian://open?vault=memoryfield"


def test_a_store_file_opens_its_folder_in_the_file_manager(box):
    assert memory_open.uri("facts") == (box / "openjarvis").as_uri()


def test_a_file_inside_a_vault_still_opens_its_folder(box):
    """A database is nothing Obsidian can show, whatever vault is around it."""
    (box / "config" / "obsidian" / "obsidian.json").write_text(
        json.dumps({"vaults": {"a": {"path": str(box)}}}))
    assert memory_open.uri("facts") == (box / "openjarvis").as_uri()


@pytest.mark.parametrize("tier", ["anneal", "gone", "nope", "", "../etc"])
def test_a_tier_with_no_store_on_disk_opens_nothing(box, tier):
    with pytest.raises(LookupError):
        memory_open.uri(tier)


@pytest.mark.parametrize(("token", "allowed"), [(TOKEN, True), ("surface-secret", False)])
async def test_only_the_cockpit_opens_a_memory_store(monkeypatch, token, allowed):
    """Every coding agent's child holds the surface token: no windows on the owner's desktop."""
    asked = []
    monkeypatch.setattr(memory_open, "open_tier",
                        lambda tier: asked.append(tier) or {"tier": tier, "opened": "x"})
    gateway = Gateway(Config(tokens={"cockpit": TOKEN, "surface": "surface-secret"},
                             host="127.0.0.1", port=0))
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}",
                           additional_headers={"x-hai-token": token}) as ws:
            await read_until(ws, AG.MESSAGES_SNAPSHOT)
            await ws.send(json.dumps({"type": "memory.open", "tier": "facts"}))
            answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
    assert answer["name"] == ("memory.opened" if allowed else "refused")
    if allowed:
        assert answer["value"] == {"tier": "facts", "opened": "x"} and asked == ["facts"]
    else:
        assert "may not send" in answer["value"]["error"] and asked == []


def test_a_handler_that_never_returns_does_not_hold_the_caller(box, tmp_path, monkeypatch):
    """xdg-open that lingers (a desktop with no handler) must not park the gateway thread."""
    fake = tmp_path / "bin" / "xdg-open"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\nexec sleep 20\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:{os.environ['PATH']}")
    started = time.monotonic()
    answer = memory_open.open_tier("facts")
    assert answer["tier"] == "facts"
    assert time.monotonic() - started < 5


def test_a_missing_xdg_open_is_an_error_not_a_crash(box, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(RuntimeError, match="xdg-open"):
        memory_open.open_tier("facts")
