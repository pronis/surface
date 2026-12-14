"""The availability display is deliberately narrower than readiness."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

from surface import coding_availability
from surface.handlers import agents
from surface.terminals.table import TerminalError


class _Gateway:
    def __init__(self):
        self.sent = None

    async def private(self, connection, name, producer):
        self.sent = (connection, name, producer())


def test_cockpit_availability_request_returns_the_sanitized_report():
    gateway = _Gateway()
    expected = {"terminal": {"readiness": "not_verified", "agents": []}}

    with patch.object(agents, "load_table", return_value={}) as loaded, \
            patch.object(coding_availability, "from_terminal_table", return_value=expected) as report:
        asyncio.run(agents.on_coding_availability(gateway, "cockpit", None, {}))

    loaded.assert_called_once_with()
    report.assert_called_once_with({})
    assert gateway.sent == ("cockpit", "coding.availability", expected)


def test_table_load_failure_returns_a_neutral_report_without_its_error():
    gateway = _Gateway()

    with patch.object(agents, "load_table", side_effect=TerminalError("private table detail")):
        asyncio.run(agents.on_coding_availability(gateway, "cockpit", None, {}))

    assert gateway.sent == (
        "cockpit", "coding.availability", {
            "terminal": {"readiness": "not_verified", "agents": [
                {"agent": "claude", "availability": "not_checked"},
                {"agent": "omp", "availability": "not_checked"},
            ]},
            "coder": {"availability": "not_checked", "readiness": "not_verified"},
            "live_probe": {"state": "not_available", "call_made": False},
        },
    )


def test_malformed_toml_reaches_the_handler_as_a_neutral_report(tmp_path, monkeypatch):
    table = tmp_path / "terminals.toml"
    table.write_text('[terminals.omp]\nargv = ["omp"]\nenv = "bad"\n')
    monkeypatch.setenv("PRONIS_SURFACE_TERMINALS", str(table))
    gateway = _Gateway()

    asyncio.run(agents.on_coding_availability(gateway, "cockpit", None, {}))

    assert gateway.sent == (
        "cockpit", "coding.availability", coding_availability.not_checked()
    )


@pytest.mark.parametrize("error", [OSError("private table detail"), PermissionError("private table detail")])
def test_table_os_errors_return_a_neutral_report_without_their_error(error):
    gateway = _Gateway()

    with patch.object(agents, "load_table", side_effect=error):
        asyncio.run(agents.on_coding_availability(gateway, "cockpit", None, {}))

    assert gateway.sent == (
        "cockpit", "coding.availability", coding_availability.not_checked()
    )
    assert "private table detail" not in repr(gateway.sent)


def test_terminal_path_lookup_reports_only_controlled_availability_enums():
    table = {
        "claude": {"argv": ["claude"], "env": {}, "token_env": None},
        "omp": {"argv": ["omp", "--hook=omp_state_hook.js"], "env": {}, "token_env": None},
    }

    with patch.object(coding_availability.shutil, "which", side_effect=["/private/claude", None]):
        report = coding_availability.from_terminal_table(table)

    assert report == {
        "terminal": {
            "readiness": "not_verified",
            "agents": [
                {"agent": "claude", "availability": "available"},
                {"agent": "omp", "availability": "unavailable"},
            ],
        },
        "coder": {"availability": "not_checked", "readiness": "not_verified"},
        "live_probe": {"state": "not_available", "call_made": False},
    }


def test_path_lookup_never_runs_the_program_or_returns_its_path():
    table = {"claude": {"argv": ["claude"], "env": {}, "token_env": None}}

    with patch.object(coding_availability.shutil, "which", return_value="/secret/bin/claude") as which:
        report = coding_availability.from_terminal_table(table)

    assert report["terminal"]["agents"] == [
        {"agent": "claude", "availability": "available"},
        {"agent": "omp", "availability": "not_checked"},
    ]
    assert "/secret/bin/claude" not in repr(report)
    which.assert_called_once()


def test_missing_or_malformed_launchers_fail_closed_to_not_checked():
    report = coding_availability.from_terminal_table({"claude": {"argv": []}})

    assert report["terminal"]["agents"] == [
        {"agent": "claude", "availability": "not_checked"},
        {"agent": "omp", "availability": "not_checked"},
    ]


def test_malformed_launcher_data_with_missing_argv_fails_closed():
    report = coding_availability.from_terminal_table({"omp": {}})

    assert report["terminal"]["agents"] == [
        {"agent": "claude", "availability": "not_checked"},
        {"agent": "omp", "availability": "not_checked"},
    ]


@pytest.mark.parametrize("table", [
    None,
    [],
    "not a launcher table",
    {"omp": None},
    {"omp": []},
    {"omp": {"argv": "omp"}},
    {"omp": {"argv": [None]}},
    {"omp": {"argv": ["omp"], "env": []}},
    {"omp": {"argv": ["omp"], "env": {}, "token_env": []}},
])
def test_malformed_table_types_fail_closed_without_path_lookup(table):
    with patch.object(coding_availability.shutil, "which") as which:
        report = coding_availability.from_terminal_table(table)

    assert report == coding_availability.not_checked()
    which.assert_not_called()


def test_unexpected_launcher_processing_failure_is_not_silenced():
    with patch.object(coding_availability.records, "launchers_taking_prefill", side_effect=RuntimeError("bug")):
        with pytest.raises(RuntimeError, match="bug"):
            coding_availability.from_terminal_table({})


def test_unexpected_child_environment_failure_is_not_silenced():
    table = {"claude": {"argv": ["claude"], "env": {}, "token_env": None}}

    with patch.object(coding_availability.tmux, "_child_env", side_effect=ValueError("bug")):
        with pytest.raises(ValueError, match="bug"):
            coding_availability.from_terminal_table(table)
