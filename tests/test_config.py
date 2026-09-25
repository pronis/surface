"""Spec 2 rule 5: the token comes from one file, or the sidecar refuses to start."""

from __future__ import annotations

import pytest

from hai_surface import config
from hai_surface.config import (
    DEFAULT_BUDGET_POLL_S,
    DEFAULT_DREAM_TOML,
    DEFAULT_PORT,
    Config,
    ConfigError,
)


def only(tmp_path: object, **env: str) -> dict[str, str]:
    """An environment with no per-principal token directory behind it.

    `Config.from_env` falls back to `~/.config/hai/tokens/` when the variable is
    unset, so on an installed box these tests read the owner's real principals
    and never see the file they just wrote. Pointing the directory at an empty
    path is what makes the case under test the only source there is.
    """
    return {"HAI_TOKEN_DIR": str(tmp_path / "no-tokens"), **env}


def test_the_token_is_read_from_the_shared_file(tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("s3cret\n")
    config = Config.from_env(only(tmp_path, HAI_TOKEN_FILE=str(token_file)))
    assert config.tokens == {"gateway": "s3cret"}
    assert config.port == DEFAULT_PORT


def test_a_missing_or_empty_token_file_is_fatal(tmp_path):
    with pytest.raises(ConfigError):
        Config.from_env(only(tmp_path, HAI_TOKEN_FILE=str(tmp_path / "absent")))
    empty = tmp_path / "token"
    empty.write_text("   \n")
    with pytest.raises(ConfigError):
        Config.from_env(only(tmp_path, HAI_TOKEN_FILE=str(empty)))


def test_the_events_url_is_derived_from_the_upstream(tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("s3cret")
    env = {
        "HAI_TOKEN_FILE": str(token_file),
        "HAI_SURFACE_UPSTREAM": "http://127.0.0.1:8000/",
        "HAI_SURFACE_AGENT_ID": "a1",
    }
    assert Config.from_env(env).events_url == "ws://127.0.0.1:8000/v1/agents/events?agent_id=a1"


def test_approvals_source_defaults_to_poll(tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("s3cret")
    assert Config.from_env({"HAI_TOKEN_FILE": str(token_file)}).approvals_source == "poll"


def test_approvals_source_accepts_bus(tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("s3cret")
    env = {"HAI_TOKEN_FILE": str(token_file), "HAI_SURFACE_APPROVALS_SOURCE": "BUS"}
    assert Config.from_env(env).approvals_source == "bus"


def test_an_unknown_approvals_source_is_fatal(tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("s3cret")
    env = {"HAI_TOKEN_FILE": str(token_file), "HAI_SURFACE_APPROVALS_SOURCE": "webhook"}
    with pytest.raises(ConfigError):
        Config.from_env(env)


def test_notifications_route_defaults_to_daemon(tmp_path, monkeypatch):
    token_file = tmp_path / "token"
    token_file.write_text("s3cret")
    monkeypatch.setattr(config, "OMARCHY_MARKER", str(tmp_path / "absent"))
    assert Config.from_env({"HAI_TOKEN_FILE": str(token_file)}).notifications_route == "daemon"


def test_notifications_route_defaults_to_off_on_omarchy(tmp_path, monkeypatch):
    # Omarchy's shell owns the notifications name and cannot be stopped without
    # taking the bar with it, and watching the bus would show every popup twice.
    token_file = tmp_path / "token"
    token_file.write_text("s3cret")
    (tmp_path / "omarchy").mkdir()
    monkeypatch.setattr(config, "OMARCHY_MARKER", str(tmp_path / "omarchy"))
    assert Config.from_env({"HAI_TOKEN_FILE": str(token_file)}).notifications_route == "off"


def test_an_explicit_route_still_wins_on_omarchy(tmp_path, monkeypatch):
    token_file = tmp_path / "token"
    token_file.write_text("s3cret")
    (tmp_path / "omarchy").mkdir()
    monkeypatch.setattr(config, "OMARCHY_MARKER", str(tmp_path / "omarchy"))
    env = {"HAI_TOKEN_FILE": str(token_file), "HAI_SURFACE_NOTIFICATIONS_ROUTE": "daemon"}
    assert Config.from_env(env).notifications_route == "daemon"


def test_notifications_route_accepts_monitor(tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("s3cret")
    env = {"HAI_TOKEN_FILE": str(token_file), "HAI_SURFACE_NOTIFICATIONS_ROUTE": "MONITOR"}
    assert Config.from_env(env).notifications_route == "monitor"


def test_an_unknown_notifications_route_is_fatal(tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("s3cret")
    env = {"HAI_TOKEN_FILE": str(token_file), "HAI_SURFACE_NOTIFICATIONS_ROUTE": "webhook"}
    with pytest.raises(ConfigError):
        Config.from_env(env)


def test_the_budget_poll_and_dream_toml_have_defaults(tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("s3cret")
    config = Config.from_env({"HAI_TOKEN_FILE": str(token_file)})
    assert config.budget_poll_s == DEFAULT_BUDGET_POLL_S == 30.0
    assert config.dream_toml == DEFAULT_DREAM_TOML
    # The dial is hai-os's file; the sidecar only reads it.
    assert DEFAULT_DREAM_TOML.endswith("/hai-os/background/dream.toml")


def test_the_budget_poll_and_dream_toml_come_from_the_environment(tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("s3cret")
    dream = tmp_path / "dream.toml"
    env = {
        "HAI_TOKEN_FILE": str(token_file),
        "HAI_SURFACE_BUDGET_POLL_S": "5",
        "HAI_SURFACE_DREAM_TOML": str(dream),
    }
    config = Config.from_env(env)
    assert config.budget_poll_s == 5.0
    assert config.dream_toml == str(dream)
