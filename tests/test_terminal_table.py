"""What the allowlist must keep true: only a named launcher runs,
a custom one is frozen, a shell is gated."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from surface.terminals import records as terminal_records
from surface.terminals import table as terminal_table
from surface.terminals import tmux as terminal_tmux
from tests.support.terminal_kit import TABLE

pytestmark = pytest.mark.usefixtures("_terminal_state", "_tmux_test_socket")


@pytest.mark.parametrize("key", terminal_table.OPT_IN_LAUNCHERS)
def test_the_shell_launcher_is_gated_on_the_environment_variable(tmp_path, monkeypatch, key):
    """`shell` runs with no allowlist inside it, and `nvim` reaches one, so each
    exists in the table only for a run that opted in with PRONIS_TERMINAL_SHELL=1."""
    path = tmp_path / "terminals.toml"
    path.write_text(f'[terminals.{key}]\nargv = ["/usr/bin/zsh", "-l"]\ncwd = "~"\n')

    monkeypatch.delenv("PRONIS_TERMINAL_SHELL", raising=False)
    assert key not in terminal_table.load_table(path)

    monkeypatch.setenv("PRONIS_TERMINAL_SHELL", "0")
    assert key not in terminal_table.load_table(path), 'only "1" may opt in'

    monkeypatch.setenv("PRONIS_TERMINAL_SHELL", "1")
    assert key in terminal_table.load_table(path)


@pytest.mark.parametrize("key", terminal_table.OPT_IN_LAUNCHERS)
def test_the_experimental_dial_opts_in_to_the_shell(tmp_path, monkeypatch, key, unsafe_unlocked):
    """On the experimental dial Claude Code already runs every command unasked,
    so a token holder gains nothing from `shell` and it shows without the variable;
    the dial read fresh, so moving it back takes the launcher away again."""
    path = tmp_path / "terminals.toml"
    path.write_text(f'[terminals.{key}]\nargv = ["/usr/bin/zsh", "-l"]\ncwd = "~"\n')
    dream = tmp_path / "dream.toml"
    monkeypatch.setenv("PRONIS_SURFACE_DREAM_TOML", str(dream))
    monkeypatch.delenv("PRONIS_TERMINAL_SHELL", raising=False)

    dream.write_text('[operator.gates]\ndial = "experimental"\n')
    assert key in terminal_table.load_table(path)
    dream.write_text('[operator.gates]\ndial = "observer"\n')
    assert key not in terminal_table.load_table(path)


def test_a_shell_is_refused_at_launch_once_the_dial_leaves_experimental(tmp_path, monkeypatch):
    """A page loads its table once per connection: a `shell` button drawn while the
    dial was experimental must not open after the owner moved it back."""
    dream = tmp_path / "dream.toml"
    dream.write_text('[operator.gates]\ndial = "observer"\n')
    monkeypatch.setenv("PRONIS_SURFACE_DREAM_TOML", str(dream))
    monkeypatch.delenv("PRONIS_TERMINAL_SHELL", raising=False)
    for key, argv in (("shell", ["/usr/bin/zsh", "-l"]), ("mine", ["bash"])):
        spec = {"title": key, "argv": argv, "cwd": "~"}
        with pytest.raises(terminal_table.TerminalError, match="experimental dial"):
            terminal_records.launch_session(key, spec, "t", str(tmp_path), 80, 24)
    assert terminal_records._records() == {}, "a refused launch left a record"


def test_a_custom_shell_is_gated_like_the_shipped_one(tmp_path, monkeypatch):
    """`add_custom` is the cockpit's "+": typing `bash` there must not open the
    raw shell the shipped `shell` entry is gated for."""
    path = tmp_path / "terminals.toml"
    path.write_text('[terminals.omp]\nargv = ["omp"]\ncwd = "~"\n')
    monkeypatch.delenv("PRONIS_TERMINAL_SHELL", raising=False)

    for argv in (["bash"], ["/usr/bin/zsh", "-l"], ["sh", "-i"]):
        with pytest.raises(terminal_table.TerminalError, match="PRONIS_TERMINAL_SHELL"):
            terminal_table.add_custom_terminal("sh1", "sh1", argv, default_path=path)
    assert "sh1" not in terminal_table.load_table(path)
    # Any other program is the owner's own choice, and a shell handed a fixed
    # script runs only that script: both are what the help page documents.
    assert "lazygit" in terminal_table.add_custom_terminal(
        "lazygit", "", ["lazygit"], default_path=path
    )
    table = terminal_table.add_custom_terminal(
        "cat", "", ["sh", "-c", "cat ~/x"], default_path=path
    )
    assert "cat" in table
    pipe = ["bash", "-lc", "ls | head"]
    assert "pipe" in terminal_table.add_custom_terminal("pipe", "", pipe, default_path=path)

    monkeypatch.setenv("PRONIS_TERMINAL_SHELL", "1")
    assert "sh1" in terminal_table.add_custom_terminal("sh1", "sh1", ["bash"], default_path=path)


def test_a_custom_terminal_is_frozen_once_and_never_edited(tmp_path):
    """The write-then-frozen contract: a second add of the same key is
    refused rather than replacing the command, and only removing it first
    opens the name back up."""
    path = tmp_path / "terminals.toml"
    path.write_text(TABLE)

    table = terminal_table.add_custom_terminal(
        "lazygit", "lazygit", ["/usr/bin/lazygit"], default_path=path
    )
    assert table["lazygit"]["argv"] == ["/usr/bin/lazygit"]
    assert table["lazygit"]["title"] == "lazygit"
    # The shipped entries are untouched by a custom one landing beside them.
    assert table["echo"]["argv"][0] == "/bin/sh"

    with pytest.raises(terminal_table.TerminalError, match="already a terminal"):
        terminal_table.add_custom_terminal(
            "lazygit", "lazygit", ["/usr/bin/htop"], default_path=path
        )
    # The refused second write did not overwrite the file with the new argv.
    assert terminal_table.load_table(path)["lazygit"]["argv"] == ["/usr/bin/lazygit"]

    with pytest.raises(terminal_table.TerminalError, match="already a terminal"):
        terminal_table.add_custom_terminal("echo", "echo", ["/usr/bin/true"], default_path=path)

    table = terminal_table.remove_custom_terminal("lazygit", default_path=path)
    assert "lazygit" not in table

    with pytest.raises(terminal_table.TerminalError, match="not a custom terminal"):
        terminal_table.remove_custom_terminal("lazygit", default_path=path)
    with pytest.raises(terminal_table.TerminalError, match="not a custom terminal"):
        # A shipped entry is never removable through this path.
        terminal_table.remove_custom_terminal("echo", default_path=path)

    table = terminal_table.add_custom_terminal(
        "lazygit", "lazygit", ["/usr/bin/htop"], default_path=path
    )
    assert table["lazygit"]["argv"] == ["/usr/bin/htop"], "the name is free again once removed"


def test_a_custom_terminal_key_is_checked_the_same_way_a_session_name_is(tmp_path):
    path = tmp_path / "terminals.toml"
    path.write_text(TABLE)
    for bad in ["Has-Caps", "-leading-dash", "has space", "semi;colon", ""]:
        with pytest.raises(terminal_table.TerminalError, match="not a valid terminal name"):
            terminal_table.add_custom_terminal(bad, bad, ["/usr/bin/true"], default_path=path)
    with pytest.raises(terminal_table.TerminalError, match="needs a command"):
        terminal_table.add_custom_terminal("empty", "empty", [], default_path=path)


def test_a_malformed_table_is_refused_whole(tmp_path):
    """Half a launcher table is a table nobody can predict by reading it."""
    bad = tmp_path / "terminals.toml"
    bad.write_text('[terminals.oops]\nargv = "not a list"\n')
    with pytest.raises(terminal_table.TerminalError, match="non-empty list"):
        terminal_table.load_table(bad)

    with pytest.raises(terminal_table.TerminalError, match="no launcher table"):
        terminal_table.load_table(tmp_path / "absent.toml")


@pytest.mark.parametrize(("body", "message"), [
    ('terminals = ["not a table"]\n', "terminals must be a table"),
    ('[terminals.claude]\nargv = ["claude"]\nenv = "not a table"\n', "env must be a table"),
    ('[terminals.claude]\nargv = ["claude"]\nenv = []\n', "env must be a table"),
    ('[terminals.claude]\nargv = ["claude"]\ntoken_env = ["PRONIS_TOKEN"]\n', "token_env must be a string"),
])
def test_malformed_toml_field_types_raise_terminal_error(tmp_path, body, message):
    path = tmp_path / "terminals.toml"
    path.write_text(body)

    with pytest.raises(terminal_table.TerminalError, match=message):
        terminal_table.load_table(path)


def test_env_values_keep_the_existing_string_conversion_and_unknown_fields_are_ignored(tmp_path):
    path = tmp_path / "terminals.toml"
    path.write_text(
        '[terminals.claude]\nargv = ["claude"]\nenv = { RETRIES = 3, ENABLED = true }\n'
        'future_option = ["not interpreted by this loader"]\n'
    )

    table = terminal_table.load_table(path)

    assert table["claude"]["env"] == {"RETRIES": "3", "ENABLED": "True"}


def test_the_shipped_table_starts_nothing_that_takes_a_command(monkeypatch, tmp_path):
    """The repo's own table, read as the gateway reads it — with `shell`
    itself dropped, since this run does not opt in to it. Read from a copy: the
    checkout's own `user_terminals.toml` holds this box's custom launchers (an
    addon's added one there and failed the gate, 2026-12-13)."""
    monkeypatch.delenv("PRONIS_TERMINAL_SHELL", raising=False)
    shipped = tmp_path / "terminals.toml"
    shipped.write_text(terminal_table.DEFAULT_TABLE.read_text())
    table = terminal_table.load_table(shipped)
    # In the order of the launcher buttons, which follow the table's: the owner
    # asked for omp-cloud's right after omp-door's.
    assert list(table) == [
        "claude", "claude-shared", "omp", "omp-door", "omp-cloud", "doctor",
        "install", "openjarvis",
    ]
    for key, spec in table.items():
        assert not spec["argv"][0].startswith("~"), f"{key} kept an unexpanded path"
        assert os.path.basename(spec["argv"][0]) not in {"sh", "bash", "zsh", "env"}, (
            f"{key} starts a shell, which makes the launcher table decorative"
        )
    # Only the gated launchers are handed the token, which their gate hook
    # authenticates with, and it is handed a variable name — the table never
    # holds a secret.
    assert [k for k, s in table.items() if s["token_env"]] == ["omp-door", "omp-cloud"]
    for key in ("omp-cloud", "omp-door"):
        assert table[key]["token_env"] == "PRONIS_TOKEN"
        assert "--profile" in table[key]["argv"], (
            f"{key} must run in its own profile, or it uses the owner's own providers"
        )
        # The hook gates the agent's tool calls, and it fails closed, so losing
        # it here would quietly widen this launcher.
        assert any(a.startswith("--hook=") and a.endswith("/omp_hook.js") for a in table[key]["argv"]), (
            f"{key} must carry the policy hook, or its tool calls are ungoverned"
        )
    cloud = table["omp-cloud"]
    assert cloud["env"]["PRONIS_POLICY_AGENT"] == "omp-cloud", "its approvals would read as omp-door's"
    # It runs on the owner's subscriptions, direct to each vendor: no context model.
    assert "--model" not in cloud["argv"]
    # The owner's Claude Code hooks run inside it, from his settings file alone.
    assert any(a.endswith("/machine/policy/omp-hooks/src/omp-hooks.ts") for a in cloud["argv"])
    assert cloud["env"]["OMP_HOOKS_SETTINGS"] == "~/.claude/settings.json"
    # omp-door's small model reads the memoryfield but may not write it until the
    # owner says so: the project's pronis-memory server inherits this list.
    assert table["omp-door"]["env"]["PRONIS_MEMORY_TOOLS"] == "memory_search,memory_read"
    # omp starts a session at `high`, which any-local's catalogue entry now sends to the box;
    # the tab starts with thinking off and the owner's selector turns it on (2026-11-17).
    assert "--thinking=off" in table["omp-door"]["argv"]
    # omp-door is the tab a person opens for the local model: it runs sandboxed by default.
    assert table["omp-door"]["sandbox"].endswith("/machine/policy/tab_sandbox.py")
    assert not table["omp-door"]["sandbox"].startswith("~")
    assert [k for k, s in table.items() if s["sandbox"]] == ["omp-door"]
    # claude-shared is the person's own binary under the shared setup (D.168): its own
    # settings file laid over the profile, project setting sources only, and no MCP
    # server but the one this repo declares. Losing any of these silently loads the
    # person's own settings beside the shared ones.
    assert table["claude-shared"]["claude_profile"].endswith("memoryfield/claude")
    hai_argv = table["claude-shared"]["argv"]
    assert "claude_shared_settings.json" in " ".join(hai_argv), (
        "claude-shared must carry its own settings file, or an edit there reaches the owner"
    )
    assert hai_argv[hai_argv.index("--setting-sources") + 1] == "project", (
        "claude-shared must load project settings only, or the owner's user settings load"
    )
    assert "--strict-mcp-config" in hai_argv and "--mcp-config" in hai_argv, (
        "claude-shared must name its MCP config, or the owner's user-scope servers load"
    )
    assert table["claude"]["argv"] != hai_argv, "the two Claude launchers start the same way"

    assert not table["omp"]["token_env"], "the plain omp launcher must not get the token"
    assert not table["claude"]["token_env"], (
        "Claude Code speaks the Anthropic API, not context's /v1 — handing it "
        "the token would route nothing and leak it into a child's environment"
    )
    # The setup banner's button starts this one and no argument reaches it from
    # the page: `install.sh` re-run bare is idempotent, while its own `--trust`
    # would set the autonomy preset from a click.
    assert table["install"]["argv"] == [
        os.path.expanduser("~/.local/share/pronis/root/machine/install/install.sh")
    ]


def test_the_shipped_table_names_no_home_but_this_ones():
    """No launcher hands a child a path under somebody else's home — wherever in
    the argument it appears. Three were `--hook=<abs>`, one was `--settings
    <abs>`, and `omp-door`'s `--model` carried one inside a routing name, which
    nothing expands at all. On any checkout but the authoring box that is a tab
    that opens and vanishes: `claude --settings <missing>` exits before tmux
    draws it."""
    table = terminal_table.load_table()
    assert table, "the shipped table parsed to nothing"
    home = str(Path.home()) + "/"
    for key, spec in table.items():
        for arg in spec["argv"]:
            at = arg.find("/home/")
            assert at == -1 or arg[at:].startswith(home), f"{key}: {arg}"


def test_a_flag_carrying_a_tilde_path_is_expanded_too():
    """`Path.expanduser` only looks at the front of a string, which is why the
    `--hook=` entries could not use `~` before."""
    home = str(Path.home())
    assert terminal_table._expand_home("~/x") == f"{home}/x"
    assert terminal_table._expand_home("--hook=~/x") == f"--hook={home}/x"
    # Not a path, and a `~` that is not the start of the value: left alone.
    assert terminal_table._expand_home("--model") == "--model"
    assert terminal_table._expand_home("hai/~/x") == "hai/~/x"


def test_an_emoji_in_a_custom_terminal_title_still_loads(tmp_path):
    path = tmp_path / "terminals.toml"
    path.write_text(TABLE)
    table = terminal_table.add_custom_terminal(
        "lazy", "git 🚀", ["/usr/bin/lazygit"], default_path=path
    )
    assert table["lazy"]["title"] == "git 🚀"
    reread = terminal_table.load_table(path)["lazy"]["title"]
    assert reread == "git 🚀", "the next connect read it back"


def test_a_table_that_would_not_parse_is_refused_and_the_file_stays(tmp_path, monkeypatch):
    path = tmp_path / "terminals.toml"
    path.write_text(TABLE)
    terminal_table.add_custom_terminal("keep", "keep", ["/usr/bin/true"], default_path=path)
    user = terminal_table._user_table_path(path)
    before = user.read_text()
    monkeypatch.setattr(terminal_table, "_render_user_table", lambda terms: "[broken\n")
    with pytest.raises(terminal_table.TerminalError, match="refusing"):
        terminal_table.add_custom_terminal("more", "more", ["/usr/bin/true"], default_path=path)
    assert user.read_text() == before


@pytest.mark.parametrize("pattern", ["SESSION_RE", "CUSTOM_KEY_RE"])
def test_a_name_with_a_trailing_newline_is_not_a_name(pattern):
    good = {"SESSION_RE": "hai-cat-1", "CUSTOM_KEY_RE": "lazy"}[pattern]
    owner = {"SESSION_RE": terminal_tmux, "CUSTOM_KEY_RE": terminal_table}[pattern]
    regex = getattr(owner, pattern)
    assert regex.match(good) and regex.match(good + "\n") is None


def test_a_shell_is_gated_whatever_its_name_in_the_set():
    """`ksh` is a shell the gate names; `bwrap` is not one (the runs_shell set differs)."""
    assert terminal_table.reads_commands_interactively(["ksh"])
    assert not terminal_table.reads_commands_interactively(["bwrap", "--", "/bin/true"])


def test_the_shipped_table_names_the_launcher_of_each_omp_profile():
    """Past sessions resume under the launcher that passes the session's profile."""
    found = terminal_table.profile_launchers(terminal_table.load_table(
        Path(terminal_table.DEFAULT_TABLE)))
    assert found["door"] == "omp-door"
    assert found["cloud"] == "omp-cloud"
    spaced = {"a": {"argv": ["omp", "--profile", "p1"]}, "b": {"argv": ["omp", "--profile=p2"]},
              "c": {"argv": ["omp", "--profile", "p1"]}, "d": {"argv": ["omp", "--profile"]}}
    assert terminal_table.profile_launchers(spaced) == {"p1": "a", "p2": "b"}


def test_a_tab_started_in_the_root_link_runs_in_the_checkout(tmp_path):
    """The shipped table names `~/.local/share/pronis/root`; a tab must start in the
    checkout it points at, or Claude and omp key its sessions by a second path."""
    checkout = tmp_path / "pronis"
    checkout.mkdir()
    (tmp_path / "root").symlink_to(checkout)
    terms = terminal_table._parse_terms({"t": {"argv": ["true"], "cwd": str(tmp_path / "root")}})
    assert terms["t"]["cwd"] == str(checkout)


def test_no_terminal_kind_runs_companions_or_addons_and_nothing_still_names_one(monkeypatch):
    """The Marketplace installs in the background on the gateway (marketplace.py), never in a tab: the two
    launchers that once did are gone from the table, and no page, handler or check still starts one."""
    import re

    monkeypatch.delenv("PRONIS_TERMINAL_SHELL", raising=False)
    table = terminal_table.load_table()
    assert table, "the shipped table loaded"
    assert not {"companions", "addons"} & set(table)

    root = Path(__file__).resolve().parents[1]
    sources = [*root.glob("cockpit/*.js"), root / "cockpit/selftest.py", *root.glob("src/surface/**/*.py"),
               root / "terminals.toml"]
    assert len(sources) > 20 and all(p.is_file() for p in sources)
    pattern = re.compile(
        r"""\[terminals\.(?:companions|addons)\]"""
        r"""|startTerminal\(\s*["'](?:companions|addons)["']"""
        r"""|key\s*[=!]==?\s*["'](?:companions|addons)["']"""
        r"""|key:\s*["'](?:companions|addons)["']""")
    hits = [f"{p.relative_to(root)}:{n}: {line.strip()}" for p in sources
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if pattern.search(line)]
    assert hits == []
