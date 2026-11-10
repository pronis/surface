"""The box-local WhatsApp-to-a family member script: it speaks only on mains power."""

from __future__ import annotations

import importlib.machinery
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "poweroff-whatsapp-family"


def _load():
    loader = importlib.machinery.SourceFileLoader("poweroff_family", str(SCRIPT))
    spec = importlib.util.spec_from_loader("poweroff_family", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _supply(root: Path, name: str, **files: str) -> None:
    (root / name).mkdir()
    for key, value in files.items():
        (root / name / key).write_text(value + "\n")


def test_mains_alone_counts_and_battery_or_nothing_does_not(tmp_path):
    family = _load()
    _supply(tmp_path, "ADP1", type="Mains", online="1")
    _supply(tmp_path, "BAT1", type="Battery", status="Charging")
    assert family.on_mains(str(tmp_path))
    (tmp_path / "ADP1" / "online").write_text("0\n")
    assert not family.on_mains(str(tmp_path))
    assert not family.on_mains(str(tmp_path / "none"))


def test_a_discharging_battery_refuses_whatever_the_supply_claims(tmp_path):
    family = _load()
    _supply(tmp_path, "ADP1", type="Mains", online="1")
    _supply(tmp_path, "BAT1", type="Battery", status="Discharging")
    assert not family.on_mains(str(tmp_path))


def test_a_supply_without_an_online_file_is_not_mains(tmp_path):
    family = _load()
    _supply(tmp_path, "ADP1", type="Mains")
    assert not family.on_mains(str(tmp_path))
