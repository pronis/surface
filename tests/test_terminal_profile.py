"""claude-shared's shared setup: the real profile and the real overlay, merged as a spawn merges them."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from surface.terminals import claude_profile, tmux
from surface.terminals.table import TerminalError, load_table

ROOT = Path(__file__).resolve().parents[2]
PROFILE = ROOT / "memoryfield" / "claude"
OVERLAY = ROOT / "machine" / "policy" / "claude_shared_settings.json"
PATH_IN_COMMAND = re.compile(r'"((?:\$HOME)?[^"$]+\.(?:sh|py))"')

pytestmark = pytest.mark.skipif(not (PROFILE / "settings.json").is_file(), reason="no memoryfield checkout")


def _commands(settings: dict) -> list[str]:
    cmds = [h["command"] for groups in settings["hooks"].values() for g in groups for h in g["hooks"]]
    return [*cmds, settings["statusLine"]["command"]]


def test_every_command_names_a_script_that_exists_on_any_box():
    merged = claude_profile.merged_settings(PROFILE, OVERLAY)
    commands = _commands(merged)
    assert len(commands) > 10, "the profile's hooks did not come through"
    assert not any("CLAUDE_CONFIG_DIR" in c for c in commands), (
        "a command still points at the config folder, which on another box holds none of these scripts"
    )
    unnamed = [c for c in commands if not PATH_IN_COMMAND.search(c)]
    assert not unnamed, f"commands whose script this check cannot find: {unnamed}"
    paths = [p.replace("$HOME", str(Path.home())) for c in commands for p in PATH_IN_COMMAND.findall(c)]
    missing = [p for p in paths if not Path(p).is_file()]
    assert not missing, f"commands name scripts that do not exist: {missing}"


def test_the_cockpit_hooks_and_the_profile_hooks_both_run():
    merged = claude_profile.merged_settings(PROFILE, OVERLAY)
    joined = " ".join(_commands(merged))
    assert "pane_state.sh" in joined and "claude_permission_hook.py" in joined, "the tab's dot and approvals were lost"
    assert "context-rules.sh" in joined, "the profile's rules hook was lost"
    assert merged["enabledPlugins"].get("superpowers@superpowers-marketplace"), "the profile's plugins were lost"
    assert "**/.claude/CLAUDE.md" in merged["claudeMdExcludes"], "the person's own CLAUDE.md would load too"


def test_every_kit_plugin_the_installer_installs_is_enabled_in_the_tab():
    # install-plugins.sh installs kit's own plugins at user scope but restores the person's settings,
    # so only the profile's enabledPlugins turns them on (2026-12-12: research and grilling were missing)
    market = json.loads((PROFILE.parent / ".claude-plugin" / "marketplace.json").read_text())
    kit = [f"{p['name']}@kit" for p in market["plugins"]
           if isinstance(p["source"], str) and p["source"].startswith("./") and not p.get("description", "").startswith("old name of")]
    assert "research@kit" in kit and "think@kit" in kit, f"kit's marketplace no longer lists its plugins: {kit}"
    enabled = claude_profile.merged_settings(PROFILE, OVERLAY)["enabledPlugins"]
    assert not [k for k in kit if not enabled.get(k)], f"kit plugins installed but never enabled: {kit}"


def test_the_prompt_carries_the_profile_instructions_and_the_every_session_rule():
    prompt = claude_profile.merged_prompt(PROFILE)
    assert "## How you work" in prompt
    assert (PROFILE / "rules" / "memory.md").read_text().strip() in prompt


def test_a_spawn_swaps_the_settings_and_adds_the_prompt(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    spec = load_table()["claude-shared"]
    assert spec["claude_profile"], "claude-shared no longer names the shared setup"
    spec = {**spec, "claude_profile": str(PROFILE)}
    argv = tmux._argv_for("claude-shared", spec, None)
    settings = Path(argv[argv.index("--settings") + 1])
    prompt = Path(argv[argv.index("--append-system-prompt-file") + 1])
    assert settings.parent == prompt.parent == tmp_path / "pronis" / "claude-shared"
    assert "pane_state.sh" in settings.read_text() and "## How you work" in prompt.read_text()
    assert json.loads(settings.read_text())["hooks"]
    assert argv[argv.index("--setting-sources") + 1] == "project"


def test_a_missing_profile_refuses_the_tab_with_the_reason(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    spec = {**load_table()["claude-shared"], "claude_profile": str(tmp_path / "nowhere")}
    with pytest.raises(TerminalError, match="shared Claude Code setup"):
        tmux._argv_for("claude-shared", spec, None)
