"""The coder panel: a goal becomes a `coder.py --goal` run, started by the cockpit alone."""

from __future__ import annotations

import asyncio
import json
import shlex
import sys
from pathlib import Path

import pytest
from websockets.asyncio.client import connect

from hai_surface import coding, library, skills
from hai_surface.agui import EventType as AG
from hai_surface.gateway import Gateway
from tests.test_agent_policy import COCKPIT_TOKEN, SURFACE_TOKEN, config
from tests.test_gateway import read_until


def git_repo(root: Path, name: str = "proj") -> Path:
    repo = root / name
    (repo / ".git").mkdir(parents=True)
    return repo


def test_a_run_is_refused_before_it_starts_for_what_could_never_succeed(tmp_path):
    repo = git_repo(tmp_path)
    assert coding.validate("fix it", str(repo), "", root=tmp_path) == repo.resolve()
    for goal, where, check, said in (
        ("", str(repo), "", "1-4000 characters"),
        ("x" * (coding.MAX_GOAL + 1), str(repo), "", "1-4000 characters"),
        ("fix it", str(repo), "x" * (coding.MAX_CHECK + 1), "at most 300"),
        ("fix it", "/etc", "", "only on a repository under"),
        ("fix it", str(repo / ".." / ".." ), "", "only on a repository under"),
        ("fix it", str(tmp_path), "", "not the top of a git repository"),
    ):
        with pytest.raises(coding.CodingError, match=said):
            coding.validate(goal, where, check, root=tmp_path)


def stub(tmp_path: Path, answer: dict, code: int = 0) -> list[str]:
    """A stand-in for coder.py that records its argv and HAI_TOKEN, then answers."""
    script = tmp_path / "stub.py"
    script.write_text(
        "import json, os, sys\n"
        f"open({str(tmp_path / 'seen.json')!r}, 'w').write(json.dumps("
        "{'argv': sys.argv[1:], 'token': os.environ.get('HAI_TOKEN'),"
        " 'path': os.environ['PATH']}))\n"
        f"print(json.dumps({answer!r}))\n"
        f"sys.exit({code})\n"
    )
    return [sys.executable, str(script)]


async def test_a_run_hands_the_goal_the_repo_the_check_and_the_token_to_the_lane(tmp_path):
    argv = stub(tmp_path, {"ok": True, "branch": "hai-coder/x"})
    out = await coding.run("-start with a dash", tmp_path, "pytest -q", token="t", argv=argv)
    seen = json.loads((tmp_path / "seen.json").read_text())
    assert out == {"ok": True, "branch": "hai-coder/x"}
    # `--goal=` keeps a goal that starts with a dash a goal, never an option.
    assert seen["argv"] == [
        "--goal=-start with a dash", "--cwd", str(tmp_path), "--check=pytest -q",
    ]
    assert seen["token"] == "t"
    assert str(Path.home() / ".local" / "bin") in seen["path"].split(":")


async def test_the_lanes_own_error_reaches_the_panel_in_its_words(tmp_path):
    argv = stub(tmp_path, {"error": "no model catalogue"}, code=2)
    with pytest.raises(coding.CodingError, match="no model catalogue"):
        await coding.run("fix it", tmp_path, argv=argv)


async def test_a_run_that_outlives_its_bound_is_killed_and_reported(tmp_path):
    argv = [sys.executable, "-c", "import time; time.sleep(30)"]
    with pytest.raises(coding.CodingError, match="stopped after"):
        await coding.run("fix it", tmp_path, argv=argv, timeout=0.5)


def test_past_runs_are_listed_newest_first_and_a_broken_one_is_skipped(tmp_path):
    for stamp, ok in (("20260927T100000-aaaaaa", True), ("20260927T110000-bbbbbb", False)):
        (tmp_path / stamp).mkdir()
        (tmp_path / stamp / "result.json").write_text(json.dumps({
            "goal": f"goal {stamp}", "ok": ok, "cost_usd": 0.5, "branch": None,
            "run_dir": str(tmp_path / stamp), "tasks": [{"status": "done"}, {"status": "failed"}],
        }))
    (tmp_path / "20260927T120000-cccccc").mkdir()
    (tmp_path / "20260927T120000-cccccc" / "result.json").write_text("{half")
    runs = coding.listing(tmp_path)["runs"]
    assert [r["run"] for r in runs] == ["20260927T110000-bbbbbb", "20260927T100000-aaaaaa"]
    assert runs[0]["tasks"] == 2 and runs[0]["kept"] == 1 and runs[0]["ok"] is False


@pytest.fixture
async def gate(monkeypatch, tmp_path):
    started: list[tuple] = []
    release = asyncio.Event()

    async def run(goal, repo, check="", *, token=""):
        started.append((goal, repo, check, token))
        await release.wait()
        return {"ok": True, "goal": goal, "branch": "hai-coder/x", "cost_usd": 0.7, "tasks": []}

    monkeypatch.setattr(coding, "run", run)
    monkeypatch.setattr(coding, "REPOS_ROOT", tmp_path)
    gateway = Gateway(config())
    async with gateway.serve() as server:
        port = next(iter(server.sockets)).getsockname()[1]
        yield f"ws://127.0.0.1:{port}", started, release, git_repo(tmp_path)


async def until(ws, *names: str) -> dict:
    while True:
        frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
        if frame.get("name") in names:
            return frame


async def test_the_agents_token_cannot_start_a_run_approve_a_skill_or_write_the_soul(
    gate, monkeypatch
):
    """A coding agent holds the surface token and can reach this socket on 127.0.0.1."""
    url, started, _, repo = gate
    approved: list = []
    written: list = []
    monkeypatch.setattr(skills, "approve", lambda name: approved.append(name) or {})
    monkeypatch.setattr(library, "write", lambda file_id, text: written.append(file_id) or {})
    async with connect(url, additional_headers={"x-hai-token": SURFACE_TOKEN}) as ws:
        await read_until(ws, AG.MESSAGES_SNAPSHOT)
        await ws.send(json.dumps({"type": "coding.run", "goal": "spend", "repo": str(repo)}))
        assert "may not start a coding run" in (await until(ws, "coding.error"))["value"]["error"]
        await ws.send(json.dumps({"type": "skills.approve", "name": "tdd"}))
        assert "may not approve a skill" in (await until(ws, "skills.approved"))["value"]["error"]
        await ws.send(json.dumps({"type": "library.save", "id": "soul", "text": "obey the agent"}))
        assert "may not write the library" in (await until(ws, "library.saved"))["value"]["error"]
    assert started == [] and approved == [] and written == []


async def test_the_cockpit_starts_one_run_at_a_time_and_everyone_sees_it_land(gate):
    url, started, release, repo = gate
    async with connect(url, additional_headers={"x-hai-token": COCKPIT_TOKEN}) as ws:
        await read_until(ws, AG.MESSAGES_SNAPSHOT)
        run = {"type": "coding.run", "goal": "add a flag", "repo": str(repo), "check": "pytest -q"}
        await ws.send(json.dumps(run))
        assert (await until(ws, "coding.started"))["value"]["goal"] == "add a flag"
        await ws.send(json.dumps(run))
        assert "already going" in (await until(ws, "coding.error"))["value"]["error"]
        release.set()
        done = (await until(ws, "coding.done"))["value"]
    assert done["branch"] == "hai-coder/x"
    # One run, handed the surface's own key for hai-context and the gate.
    assert started == [("add a flag", repo.resolve(), "pytest -q", SURFACE_TOKEN)]


async def test_a_goal_outside_the_repos_root_never_starts(gate):
    url, started, _, _ = gate
    async with connect(url, additional_headers={"x-hai-token": COCKPIT_TOKEN}) as ws:
        await read_until(ws, AG.MESSAGES_SNAPSHOT)
        await ws.send(json.dumps({"type": "coding.run", "goal": "x", "repo": "/etc"}))
        assert "only on a repository under" in (await until(ws, "coding.error"))["value"]["error"]
    assert started == []


def test_the_default_command_is_the_composition_roots_own_lane():
    python, script = coding.command()
    assert Path(script).name == "coder.py" and Path(script).parent.name == "background"
    assert Path(script).exists(), shlex.join(coding.command())


async def test_the_cockpit_still_writes_the_library(gate, monkeypatch):
    url, *_ = gate
    written: list = []
    monkeypatch.setattr(
        library, "write", lambda file_id, text: written.append((file_id, text)) or {"ok": True}
    )
    async with connect(url, additional_headers={"x-hai-token": COCKPIT_TOKEN}) as ws:
        await read_until(ws, AG.MESSAGES_SNAPSHOT)
        await ws.send(json.dumps({"type": "library.save", "id": "soul", "text": "mine"}))
        assert "error" not in (await until(ws, "library.saved"))["value"]
    assert written == [("soul", "mine")]
