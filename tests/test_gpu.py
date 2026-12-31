"""gpu.py reads the card from a fake sysfs and /proc, never from the card."""

from __future__ import annotations

import asyncio
import io
import os
from pathlib import Path

from surface import gpu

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
    _proc(tmp_path, 11, "python3", ["python3", "-m", "voice", "--speak"],
          ["/dev/nvidia-uvm"])
    _proc(tmp_path, 12, "obsidian", ["obsidian"], ["/dev/dri/renderD128"])
    _proc(tmp_path, 13, "firefox", ["firefox"], ["/dev/dri/card0", "/dev/null"])
    (tmp_path / "proc/self").mkdir()
    _, dev = gpu.card(sysfs)
    found = gpu.holders(dev, tmp_path / "proc", sysfs)
    assert found, "the fake tree holds three processes on the card"
    assert [(h["pid"], h["name"], h["kind"]) for h in found] == [
        (10, "llama-server (local model)", "model"),
        (11, "voice --speak", "voice"),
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
    monkeypatch.setenv("PRONIS_LLAMA_KEY_FILE", str(key))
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
    from surface.config import COCKPIT, SURFACE
    from surface.gateway import Gateway, _Client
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


def _ledger(path: Path, rows: list[tuple]) -> Path:
    import sqlite3

    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE exchanges (id INTEGER PRIMARY KEY, upstream TEXT, principal TEXT,"
                   " request_headers TEXT, started_at TEXT, finished_at TEXT)")
        db.executemany("INSERT INTO exchanges (upstream, principal, request_headers, started_at,"
                       " finished_at) VALUES (?, ?, ?, strftime('%Y-%m-%dT%H:%M:%S', 'now', ?),"
                       " NULL)", rows)
    return path


def _socket(root: Path, pid: int, inode: int, port: int, environ: str = "",
            unit: str = "app.slice/other.scope", state: str = "01") -> None:
    p = root / "proc" / str(pid)
    (p / "fd").mkdir(parents=True)
    (p / "comm").write_text(f"proc{pid}\n")
    (p / "environ").write_bytes(environ.encode() + b"\0")
    (p / "cgroup").write_text(f"0::/user.slice/{unit}\n")
    os.symlink(f"socket:[{inode}]", p / "fd" / "3")
    net = root / "proc/net"
    net.mkdir(exist_ok=True)
    head = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when  uid  inode\n"
    rows = (net / "tcp").read_text() if (net / "tcp").exists() else head
    (net / "tcp").write_text(rows + f"   0: 0100007F:9C40 0100007F:{port:04X} {state}"
                             f" 00000000:00000000 00:00000000 00000000  1000  0 {inode} 1\n")


def test_callers_name_who_asked_the_model(tmp_path):
    ledger = _ledger(tmp_path / "t.sqlite3", [
        ("http://127.0.0.1:18703", "surface", '{"x-hai-task": "morning"}', "-10 seconds"),  # a row stored before the rename
        ("http://127.0.0.1:18703", "research", "{}", "-20 seconds"),
        ("http://127.0.0.1:18703", "gateway", "{}", "-300 seconds"),  # too old
        ("https://openrouter.ai/api", "scheduler", '{"x-pronis-task": "scout"}', "-5 seconds"),
        ("http://127.0.0.1:18703", "surface", '{"x-pronis-task": "digest"}', "-6 seconds"),
    ])
    _socket(tmp_path, 30, 111, 18703, environ="PRONIS_RUNNER_JOB=dream")
    _socket(tmp_path, 31, 112, 18706, unit="app.slice/pronis-context.service")
    _socket(tmp_path, 32, 113, 18706, unit="app.slice/pronis-research.service")
    _socket(tmp_path, 33, 114, 8080)  # not a model port
    _socket(tmp_path, 34, 115, 18703, state="06")  # TIME_WAIT: the call is over
    (tmp_path / "proc/self").mkdir()
    assert gpu.callers(tmp_path / "proc", ledger) == [
        "context", "digest", "dream", "morning", "research"]
    assert gpu.callers(tmp_path / "proc", tmp_path / "missing.sqlite3") == [
        "context", "dream", "research"]


def test_watch_keeps_the_last_caller_while_the_card_is_held(tmp_path, monkeypatch):
    sysfs = _sys(tmp_path)
    _proc(tmp_path, 10, "llama-server", ["llama-server"], ["/dev/nvidia0"])
    asked = iter([["morning"], [], ["inbox"]])
    monkeypatch.setattr(gpu, "callers", lambda *a: next(asked))
    w = gpu.Watch()
    read = lambda: w.read(1.0, False, sysfs=sysfs, proc=tmp_path / "proc")["asked"]  # noqa: E731
    assert [read(), read(), read()] == [["morning"], ["morning"], ["inbox"]]
    (tmp_path / "proc/10/fd/0").unlink()
    assert read() == []


def test_a_holder_that_is_not_the_model_gets_no_caller(monkeypatch, tmp_path):
    """A browser on the card while pronis-memory asks the embedder: the two are unrelated."""
    sysfs = _sys(tmp_path)
    _proc(tmp_path, 10, "brave", ["brave"], ["/dev/nvidiactl"])
    monkeypatch.setattr(gpu, "callers", lambda *a: ["pronis-memory"])
    frame = gpu.Watch().read(1.0, False, sysfs=sysfs, proc=tmp_path / "proc")
    assert [h["name"] for h in frame["holders"]] == ["brave"] and frame["asked"] == []


async def test_the_gpu_frame_carries_the_box_only_when_one_is_configured(monkeypatch, tmp_path):
    import json

    from surface import boxes as gateway_boxes
    from surface import sources
    from surface.gateway import Gateway
    from tests.test_models import config

    calls = []

    def _working(names):
        async def working():
            return set(names)
        return working

    monkeypatch.setattr(gateway_boxes, "working", _working(()))

    async def listed(cfg, *, boxes=False):
        calls.append(boxes)  # the boxes plugged in here alone: never a friend's, on a poll
        return [{"id": "box/tiiny/Qwen", "owned_by": "tiiny", "pronis_box": {"box": "tiiny", "available": True, "loaded": True}}]

    gw = Gateway(config())
    monkeypatch.setattr(gw._gpu, "read", lambda *a, **k: {"type": "gpu.state", "card": "absent"})
    monkeypatch.setattr(gpu, "card", lambda *a: ("absent", None))
    monkeypatch.setattr(sources, "shared_models", listed)
    monkeypatch.setenv("PRONIS_BOXES_FILE", str(tmp_path / "none.json"))
    await gw.gpu_once()
    assert calls == [] and "box" not in gw._gpu_frame
    (tmp_path / "boxes.json").write_text(json.dumps({"boxes": {"tiiny": {"url": "http://x"}}}))
    monkeypatch.setenv("PRONIS_BOXES_FILE", str(tmp_path / "boxes.json"))
    await gw.gpu_once()
    await gw._box_task
    await gw.gpu_once()
    assert gw._gpu_frame["box"] == [
        {"name": "tiiny", "state": "running", "text": "tiiny: Qwen loaded", "models": ["Qwen"]}]
    assert gw._gpu_frame["box_now"] == {"tiiny": {"state": "ok", "text": "loaded now: Qwen",
                                                  "loaded": ["box/tiiny/Qwen"], "names": ["Qwen"]}}
    await gw.gpu_once()
    assert calls == [True]  # not asked again inside the interval
    # Whether it is serving is asked every tick, unlike the list.
    monkeypatch.setattr(gateway_boxes, "working", _working({"tiiny"}))
    await gw.gpu_once()
    assert gw._gpu_frame["box"] == [{"name": "tiiny", "state": "running", "busy": True,
                                     "text": "tiiny: Qwen loaded, working", "models": ["Qwen"]}]
    assert calls == [True]


def test_now_says_how_long_each_holder_has_kept_the_card(tmp_path):
    """Talk's system_status asks this from a fresh process, so the age comes from /proc, not Watch."""
    sysfs = _sys(tmp_path)
    _proc(tmp_path, 10, "llama-server", ["llama-server"], ["/dev/nvidia0"])
    _proc(tmp_path, 11, "obsidian", ["obsidian"], ["/dev/dri/renderD128"])
    ticks = os.sysconf("SC_CLK_TCK")
    # Field 22 of /proc/<pid>/stat is the start time in clock ticks after boot; comm may hold spaces.
    for pid, start_s in ((10, 4000), (11, 9400)):
        (tmp_path / f"proc/{pid}/stat").write_text(
            f"{pid} (x y) S " + " ".join(["0"] * 18) + f" {start_s * ticks} 0 0\n")
    (tmp_path / "proc/uptime").write_text("10000.00 5.0\n")
    now = gpu.now(False, sysfs=sysfs, proc=tmp_path / "proc")
    assert now["card"] == "active" and now["busy"] is False
    assert [(h["name"], h["for_s"]) for h in now["holders"]] == [
        ("llama-server (local model)", 6000), ("obsidian", 600)]
    (sysfs / "devices/pci0000:00" / PCI / "power/runtime_status").write_text("suspended\n")
    assert gpu.now(False, sysfs=sysfs, proc=tmp_path / "proc") == {
        "card": "suspended", "busy": False, "holders": []}


async def test_what_a_box_has_loaded_is_pushed_once_when_it_changes(monkeypatch, tmp_path):
    import json

    from surface import boxes as gateway_boxes
    from surface import sources
    from surface.config import COCKPIT
    from surface.gateway import Gateway, _Client
    from tests.test_models import config

    async def working():
        return set()

    monkeypatch.setattr(gateway_boxes, "working", working)
    answer = [[{"id": "box/tiiny/Qwen", "owned_by": "tiiny", "pronis_box": {"box": "tiiny", "available": True, "loaded": True}}]]

    async def listed(cfg, *, boxes=False):
        return answer[0]

    gw = Gateway(config())
    monkeypatch.setattr(gw._gpu, "read", lambda *a, **k: {"type": "gpu.state", "card": "absent"})
    monkeypatch.setattr(gpu, "card", lambda *a: ("absent", None))
    monkeypatch.setattr(sources, "shared_models", listed)
    (tmp_path / "boxes.json").write_text(json.dumps({"boxes": {"tiiny": {"url": "http://x"}}}))
    monkeypatch.setenv("PRONIS_BOXES_FILE", str(tmp_path / "boxes.json"))
    cockpit = _Client(COCKPIT)
    gw._clients.add(cockpit)
    await gw.gpu_once()
    await gw._box_task
    cockpit.queue = asyncio.Queue()  # the card's own first frame is not what is asked here
    assert await gw.gpu_once() is True
    first = cockpit.queue.get_nowait()
    assert first["box_now"]["tiiny"]["text"] == "loaded now: Qwen"
    assert await gw.gpu_once() is False and cockpit.queue.empty()  # unchanged: nothing sent

    answer[0] = [{"id": "box/tiiny/Qwen", "owned_by": "tiiny", "pronis_box": {"box": "tiiny", "available": True, "loaded": False}},
                 {"id": "box/tiiny/Llama", "owned_by": "tiiny", "pronis_box": {"box": "tiiny", "available": True, "loaded": True}}]
    gw._box_at = 0.0  # the poll is due again
    await gw.gpu_once()
    await gw._box_task
    assert await gw.gpu_once() is True
    assert cockpit.queue.get_nowait()["box_now"]["tiiny"]["text"] == "loaded now: Llama"
    assert await gw.gpu_once() is False and cockpit.queue.empty()
