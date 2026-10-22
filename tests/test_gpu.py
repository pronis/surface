"""gpu.py reads the card from a fake sysfs and /proc, never from the card."""

from __future__ import annotations

import io
import os
from pathlib import Path

from hai_surface import gpu

PCI = "0000:01:00.0"


def _sys(root: Path, status: str | None = "active") -> Path:
    sysfs = root / "sys"
    dev = sysfs / "devices/pci0000:00" / PCI
    (dev / "power").mkdir(parents=True)
    if status is not None:
        (dev / "power/runtime_status").write_text(status + "\n")
        drv = sysfs / "bus/pci/drivers/nvidia"
        drv.mkdir(parents=True)
        (drv / PCI).symlink_to(dev)
    for node, owner in (("card1", dev), ("renderD128", dev), ("card0", sysfs / "devices/igpu")):
        (owner).mkdir(parents=True, exist_ok=True)
        d = sysfs / "class/drm" / node
        d.mkdir(parents=True)
        (d / "device").symlink_to(owner)
    (sysfs / "class/drm/card1-DP-1").mkdir()
    return sysfs


def _proc(root: Path, pid: int, comm: str, args: list[str], fds: list[str]) -> None:
    p = root / "proc" / str(pid)
    (p / "fd").mkdir(parents=True)
    (p / "comm").write_text(comm + "\n")
    (p / "cmdline").write_bytes(b"\0".join(a.encode() for a in args) + b"\0")
    for i, target in enumerate(fds):
        os.symlink(target, p / "fd" / str(i))


def test_card_states(tmp_path):
    for status in ("active", "suspended"):
        root = tmp_path / status
        assert gpu.card(_sys(root, status))[0] == status
    assert gpu.card(_sys(tmp_path / "none", None))[0] == "absent"


def test_holders_are_named_and_the_igpu_is_not_one(tmp_path):
    sysfs = _sys(tmp_path)
    _proc(tmp_path, 10, "llama-server", ["llama-server", "-m", "x"],
          ["/dev/nvidia0", "/dev/nvidiactl"])
    _proc(tmp_path, 11, "python3", ["python3", "/x/hai_voice.py", "--speak"],
          ["/dev/nvidia-uvm"])
    _proc(tmp_path, 12, "obsidian", ["obsidian"], ["/dev/dri/renderD128"])
    _proc(tmp_path, 13, "firefox", ["firefox"], ["/dev/dri/card0", "/dev/null"])
    (tmp_path / "proc/self").mkdir()
    _, dev = gpu.card(sysfs)
    found = gpu.holders(dev, tmp_path / "proc", sysfs)
    assert found, "the fake tree holds three processes on the card"
    assert [(h["pid"], h["name"], h["kind"]) for h in found] == [
        (10, "llama-server (local model)", "model"),
        (11, "hai_voice --speak", "voice"),
        (12, "obsidian", "other"),
    ]


def test_a_pid_that_vanishes_mid_scan_is_skipped(tmp_path):
    sysfs = _sys(tmp_path)
    _proc(tmp_path, 20, "obsidian", ["obsidian"], ["/dev/nvidia0"])
    _proc(tmp_path, 21, "gone", ["gone"], ["/dev/nvidia0"])
    (tmp_path / "proc/21/comm").unlink()  # fd listed, then the process exits
    _proc(tmp_path, 22, "other-user", ["x"], ["/dev/nvidia0"])
    (tmp_path / "proc/22/fd").chmod(0)
    _, dev = gpu.card(sysfs)
    try:
        found = gpu.holders(dev, tmp_path / "proc", sysfs)
    finally:
        (tmp_path / "proc/22/fd").chmod(0o700)
    assert [h["pid"] for h in found if h["pid"] in (20, 21)] == [20]


def test_model_busy_asks_nothing_while_the_unit_is_stopped():
    calls = []
    assert gpu.model_busy(False, 1, get=lambda *a: calls.append(a)) is False
    assert calls == []


def test_model_busy_reads_props_before_slots():
    seen = []

    def get(port, path, timeout):
        seen.append(path)
        return {"is_sleeping": True} if path == "/props" else [{"is_processing": True}]

    assert gpu.model_busy(True, 1, get=get) is False
    assert seen == ["/props"], "a sleeping server is never asked for /slots, which would wake it"
    seen.clear()

    def awake(port, path, timeout):
        seen.append(path)
        if path == "/props":
            return {"is_sleeping": False}
        return [{"is_processing": False}, {"is_processing": True}]

    assert gpu.model_busy(True, 1, get=awake) is True
    assert seen == ["/props", "/slots"]


def test_get_presents_the_backend_key_only_when_one_is_minted(tmp_path, monkeypatch):
    sent = []

    class Reply(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def urlopen(request, timeout):
        sent.append(request.get_header("Authorization"))
        return Reply(b"{}")

    key = tmp_path / "llama"
    monkeypatch.setenv("HAI_LLAMA_KEY_FILE", str(key))
    monkeypatch.setattr(gpu.urllib.request, "urlopen", urlopen)
    gpu._get(1, "/props", 0.1)
    key.write_text("backend-secret\n")
    gpu._get(1, "/props", 0.1)
    assert sent == [None, "Bearer backend-secret"]


def test_watch_remembers_when_the_card_came_on(tmp_path):
    sysfs = _sys(tmp_path)
    (tmp_path / "proc").mkdir()
    w = gpu.Watch()
    first = w.read(100.0, False, sysfs=sysfs, proc=tmp_path / "proc")
    assert first["card"] == "active" and first["since"] == 100.0
    assert w.read(150.0, False, sysfs=sysfs, proc=tmp_path / "proc")["since"] == 100.0
    (sysfs / "devices/pci0000:00" / PCI / "power/runtime_status").write_text("suspended\n")
    off = w.read(160.0, False, sysfs=sysfs, proc=tmp_path / "proc")
    assert off["since"] is None and off["holders"] == [] and off["busy"] is False


async def test_the_gateway_tells_only_cockpit_clients_when_the_reading_changes(monkeypatch):
    from hai_surface.config import COCKPIT, SURFACE
    from hai_surface.gateway import Gateway, _Client
    from tests.test_models import config

    frames = iter([{"type": "gpu.state", "card": "suspended"}] * 2
                  + [{"type": "gpu.state", "card": "active"}])
    gw = Gateway(config())
    monkeypatch.setattr(gw._gpu, "read", lambda *a, **k: next(frames))
    monkeypatch.setattr(gpu, "card", lambda *a: ("suspended", None))
    cockpit, surface = _Client(COCKPIT), _Client(SURFACE)
    gw._clients |= {cockpit, surface}
    assert [await gw.gpu_once() for _ in range(3)] == [True, False, True]
    assert [cockpit.queue.get_nowait()["card"] for _ in range(2)] == ["suspended", "active"]
    assert cockpit.queue.empty() and surface.queue.empty()
