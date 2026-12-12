"""The `PRONIS_*` readers: `env` is `os.environ.get`, and the old `HAI_*` names are read by nothing."""

from __future__ import annotations

from pathlib import Path

from surface import config, shutdown, travel
from surface.pronis_env import env, env_in

ROOT = Path(__file__).resolve().parents[1]


def test_window_copy_matches_the_package_copy():
    def body(p: str) -> str:
        t = (ROOT / p).read_text()
        return t[t.index("def env("):].split("\n\n\ndef env_in")[0].rstrip()

    assert body("window/pronis_env.py") == body("src/surface/pronis_env.py")


def test_env_reads_the_given_name_only_and_counts_empty_as_set(monkeypatch):
    monkeypatch.setenv("HAI_ZZ", "old")
    assert env("PRONIS_ZZ", "d") == "d"
    monkeypatch.setenv("PRONIS_ZZ", "")
    assert env("PRONIS_ZZ", "d") == ""
    assert env_in({"PRONIS_ZZ": "n", "HAI_ZZ": "o"}, "PRONIS_ZZ") == "n"


def test_only_the_new_name_reaches_a_config_mapping(monkeypatch, tmp_path):
    (tmp_path / "gateway").write_text("secret")
    monkeypatch.delenv("PRONIS_SURFACE_PORT", raising=False)
    cfg = config.Config.from_env({"PRONIS_SURFACE_PORT": "19999", "PRONIS_SURFACE_SPEAK": "0",
                                  "PRONIS_TOKEN_DIR": str(tmp_path)})
    assert cfg.port == 19999 and cfg.speak is False


def test_only_the_new_name_reaches_a_module_reader(monkeypatch):
    monkeypatch.delenv("PRONIS_TRAVEL", raising=False)
    monkeypatch.delenv("PRONIS_TRAVEL_MODE", raising=False)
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


def test_a_root_local_env_setup_has_not_renamed_yet_still_sets_the_minutes(tmp_path):
    """The root's `local.env` is renamed only by the F7b setup run (rename_box); a box that pulled without
    running setup still holds the old key, and losing it would power the box off after the 5-minute default."""
    f = tmp_path / "local.env"
    f.write_text("HAI_SHUTDOWN_IDLE_MINUTES=30\nHAI_SHUTDOWN_WAITING_MINUTES=90\n")
    assert shutdown.idle_minutes(f) == 30
    assert shutdown.idle_minutes(f, key=shutdown.WAIT_KEY, default=60) == 90
