"""Every `HAI_*` reader also takes `PRONIS_*` (rename plan F2, readers step)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from surface import config, shutdown, travel
from surface.pronis_env import env, env_in

ROOT = Path(__file__).resolve().parents[1]

# A reader of the old name that does not go through `pronis_env` (or carries the new name beside it).
RAW = re.compile(
    r"""os\.environ\.get\(\s*['"]HAI_|os\.environ\[\s*['"]HAI_[A-Z0-9_]+['"]\s*\](?!\s*=[^=])|os\.getenv\(\s*['"]HAI_"""
    r"""|['"]HAI_[A-Z0-9_]+['"]\s+(?:not\s+)?in\s+os\.environ|process\.env\.HAI_"""
)
# A read by a variable or constant (`os.environ.get(ROWS_ENV)`): the regex above cannot see its name.
INDIRECT = re.compile(r"""os\.environ\.get\(\s*[^'"\s)]|os\.getenv\(\s*[^'"\s)]|os\.environ\[\s*[^'"\s\]]""")
# Indirect reads of names that are not ours (desktop session variables), and a write.
INDIRECT_OK = {"src/surface/terminals/tmux.py", "window/renderer_ab.py"}
# Shell reads, outside Python (a docstring there may name `$HAI_X`).
SHELL = re.compile(r"(?<!PRONIS_)\$\{HAI_|(?<!PRONIS_)\$HAI_")
# A shell line that reads the old name only inside the nested default of the new one is fine.
SHELL_OK = re.compile(r"\$\{PRONIS_[A-Z0-9_]+:-\$\{HAI_|\$\{PRONIS_[A-Z0-9_]+:-\$HAI_")
# Standalone script that cannot import surface; reads both spellings inline.
ALLOWED = {"scripts/poweroff-whatsapp-family"}


def _sources() -> list[str]:
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    skip = ("tests/", "docs/", "avatar/rive/")
    return [f for f in out.split() if not f.startswith(skip) and not f.endswith((".md", ".lock", ".wasm"))
            and f != "src/surface/pronis_env.py" and f != "window/pronis_env.py"]


def test_no_reader_of_a_hai_variable_skips_the_helper():
    files = _sources()
    assert len(files) > 100 and "src/surface/config.py" in files
    bad = []
    for name in files:
        if name in ALLOWED:
            continue
        try:
            text = (ROOT / name).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if line.lstrip().startswith(("#", "//")):
                continue
            hit = (RAW.search(line) or (not name.endswith(".py") and SHELL.search(line))
                   or (name not in INDIRECT_OK and INDIRECT.search(line)))
            if hit and not SHELL_OK.search(line):
                bad.append(f"{name}:{n}: {line.strip()[:100]}")
    assert not bad, "readers that skip pronis_env:\n" + "\n".join(bad)


def test_window_copy_matches_the_package_copy():
    def body(p: str) -> str:
        t = (ROOT / p).read_text()
        return t[t.index("def env("):].split("\n\n\ndef env_in")[0].rstrip()

    assert body("window/pronis_env.py") == body("src/surface/pronis_env.py")


def test_env_prefers_the_new_name_and_counts_empty_as_set(monkeypatch):
    monkeypatch.setenv("HAI_ZZ", "old")
    assert env("HAI_ZZ") == "old"
    monkeypatch.setenv("PRONIS_ZZ", "")
    assert env("HAI_ZZ", "d") == ""
    monkeypatch.delenv("HAI_ZZ")
    monkeypatch.delenv("PRONIS_ZZ")
    assert env("HAI_ZZ", "d") == "d" and env_in({"PRONIS_ZZ": "n", "HAI_ZZ": "o"}, "HAI_ZZ") == "n"


def test_only_the_new_name_reaches_a_config_mapping(monkeypatch, tmp_path):
    (tmp_path / "gateway").write_text("secret")
    for k in ("HAI_SURFACE_PORT", "PRONIS_SURFACE_PORT", "HAI_TOKEN_FILE", "HAI_TOKEN_DIR"):
        monkeypatch.delenv(k, raising=False)
    cfg = config.Config.from_env({"PRONIS_SURFACE_PORT": "19999", "PRONIS_SURFACE_SPEAK": "0",
                                  "PRONIS_TOKEN_DIR": str(tmp_path)})
    assert cfg.port == 19999 and cfg.speak is False


def test_only_the_new_name_reaches_a_module_reader(monkeypatch):
    monkeypatch.delenv("HAI_TRAVEL", raising=False)
    monkeypatch.delenv("HAI_TRAVEL_MODE", raising=False)
    assert travel.enabled() is False
    monkeypatch.setenv("PRONIS_TRAVEL", "on")
    monkeypatch.setenv("PRONIS_TRAVEL_MODE", "walk")
    assert travel.enabled() is True and travel.mode() == "walk"


def test_the_shutdown_file_reader_takes_the_new_key(tmp_path):
    f = tmp_path / "local.env"
    f.write_text("HAI_SHUTDOWN_IDLE_MINUTES=10\nPRONIS_SHUTDOWN_IDLE_MINUTES=42\n")
    assert shutdown.idle_minutes(f) == 42
    f.write_text("PRONIS_SHUTDOWN_IDLE_MINUTES=7\n")
    assert shutdown.idle_minutes(f) == 7


@pytest.mark.parametrize("name", ["HAI_TRAVEL"])
def test_unset_falls_back_to_default(monkeypatch, name):
    monkeypatch.delenv(name, raising=False)
    assert env(name, "x") == "x"
