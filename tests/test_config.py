"""Spec 2 rule 5: the token comes from one file, or the sidecar refuses to start."""

from __future__ import annotations

import pytest

from hai_surface.config import DEFAULT_PORT, Config, ConfigError


def test_the_token_is_read_from_the_shared_file(tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("s3cret\n")
    config = Config.from_env({"HAI_TOKEN_FILE": str(token_file)})
    assert config.token == "s3cret"
    assert config.port == DEFAULT_PORT


def test_a_missing_or_empty_token_file_is_fatal(tmp_path):
    with pytest.raises(ConfigError):
        Config.from_env({"HAI_TOKEN_FILE": str(tmp_path / "absent")})
    empty = tmp_path / "token"
    empty.write_text("   \n")
    with pytest.raises(ConfigError):
        Config.from_env({"HAI_TOKEN_FILE": str(empty)})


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


def test_notifications_route_defaults_to_daemon(tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("s3cret")
    assert Config.from_env({"HAI_TOKEN_FILE": str(token_file)}).notifications_route == "daemon"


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
