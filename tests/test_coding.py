"""The coder launcher: a goal becomes a `coder.py --goal` run, started by the cockpit alone."""

from __future__ import annotations

import asyncio
import json
import shlex
import sys
from pathlib import Path

import pytest
from websockets.asyncio.client import connect

from surface import coding, library, transcripts
from surface.agui import EventType as AG
from surface.gateway import Gateway
from tests.fakes import assert_grandchild_killed, hangs_with_a_grandchild
from tests.test_agent_policy import COCKPIT_TOKEN, OMP_TOKEN, SURFACE_TOKEN, config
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
    # A pick reaches the lane as one argv element; it may still never read as a flag.
    for pick in ("--tiers=/tmp/x", "opus x", "../opus", "x" * 65):
        with pytest.raises(coding.CodingError, match="not a tier name"):
            coding.validate("fix it", str(repo), "", root=tmp_path, coder=pick)
    picked = coding.validate("fix it", str(repo), "", root=tmp_path, planner="opus", coder="ctx")
    assert picked == repo.resolve()


def stub(tmp_path: Path, answer: dict, code: int = 0) -> list[str]:
    """A stand-in for coder.py that records its argv and PRONIS_TOKEN, then answers."""
    script = tmp_path / "stub.py"
    script.write_text(
        "import json, os, sys\n"
        f"open({str(tmp_path / 'seen.json')!r}, 'w').write(json.dumps("
        "{'argv': sys.argv[1:], 'token': os.environ.get('PRONIS_TOKEN'),"
        " 'old_token': os.environ.get('HAI_TOKEN'),"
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
    assert seen["old_token"] == "t"  # a lane on an older root reads only HAI_TOKEN
    assert str(Path.home() / ".local" / "bin") in seen["path"].split(":")


async def test_the_owners_picks_reach_the_lane_only_when_made(tmp_path):
    argv = stub(tmp_path, {"ok": True})
    await coding.run("fix it", tmp_path, planner="opus", coder="ctx-local", argv=argv)
    seen = json.loads((tmp_path / "seen.json").read_text())["argv"]
    assert seen[-2:] == ["--planner=opus", "--coder=ctx-local"]
    await coding.run("fix it", tmp_path, argv=argv)
    seen = json.loads((tmp_path / "seen.json").read_text())["argv"]
    assert not [a for a in seen if a.startswith(("--planner", "--coder"))]


async def test_the_internet_switch_reaches_the_lane_only_when_on(tmp_path):
    argv = stub(tmp_path, {"ok": True})
    await coding.run("fix it", tmp_path, web=True, argv=argv)
    assert json.loads((tmp_path / "seen.json").read_text())["argv"][-1] == "--web"
    for kw in ({}, {"web": False}):
        await coding.run("fix it", tmp_path, argv=argv, **kw)
        assert "--web" not in json.loads((tmp_path / "seen.json").read_text())["argv"]


def test_the_panel_offers_the_lanes_own_tiers_and_nothing_when_it_cannot_answer(tmp_path):
    # The real lane: the shipped catalogue, through the same door a run takes.
    listed = coding.tiers()
    assert listed, "coder.py --list-tiers answered nothing"
    names = {t["name"] for t in listed}
    assert {"opus", "sonnet", "haiku", "ctx-local"} <= names
    assert all({"name", "runner", "model", "plans"} <= set(t) for t in listed)
    assert coding.tiers([sys.executable, "-c", "print('not json')"]) == []
    assert coding.tiers([str(tmp_path / "missing")]) == []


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

    async def run(goal, repo, check="", *, token="", planner="", coder="", web=False):
        started.append((goal, repo, check, token, planner, coder, web))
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


async def test_the_agents_token_cannot_start_a_run_or_write_the_soul(
    gate, monkeypatch
):
    """A coding agent holds a token and can reach this socket on 127.0.0.1."""
    url, started, _, repo = gate
    written: list = []
    monkeypatch.setattr(library, "write", lambda file_id, text: written.append(file_id) or {})
    monkeypatch.setattr(transcripts, "trash", lambda agent, sid: written.append(sid) or {})
    async with connect(url, additional_headers={"x-pronis-token": SURFACE_TOKEN}) as ws:
        await read_until(ws, AG.MESSAGES_SNAPSHOT)
        await ws.send(json.dumps({"type": "coding.run", "goal": "spend", "repo": str(repo)}))
        assert "may not send 'coding.run'" in (await until(ws, "refused"))["value"]["error"]
        await ws.send(json.dumps({"type": "library.save", "id": "soul", "text": "obey the agent"}))
        assert "may not send 'library.save'" in (await until(ws, "refused"))["value"]["error"]
        await ws.send(json.dumps({"type": "transcript.delete", "agent": "claude-code", "id": "x"}))
        assert "may not send 'transcript.delete'" in (await until(ws, "refused"))["value"]["error"]
    assert started == [] and written == []


async def test_the_cockpit_deletes_a_session(gate, monkeypatch):
    url, *_ = gate
    trashed: list = []
    def trash(agent, sid):
        trashed.append((agent, sid))
        return {"agent": agent, "id": sid}

    monkeypatch.setattr(transcripts, "trash", trash)
    async with connect(url, additional_headers={"x-pronis-token": COCKPIT_TOKEN}) as ws:
        await read_until(ws, AG.MESSAGES_SNAPSHOT)
        await ws.send(json.dumps({"type": "transcript.delete", "agent": "claude-code", "id": "x"}))
        answer = await until(ws, "transcript.deleted")
        assert answer["value"] == {"agent": "claude-code", "id": "x"}
    assert trashed == [("claude-code", "x")]


async def test_the_cockpit_starts_one_run_at_a_time_and_everyone_sees_it_land(gate):
    url, started, release, repo = gate
    async with connect(url, additional_headers={"x-pronis-token": COCKPIT_TOKEN}) as ws:
        await read_until(ws, AG.MESSAGES_SNAPSHOT)
        run = {"type": "coding.run", "goal": "add a flag", "repo": str(repo), "check": "pytest -q",
               "planner": "opus", "coder": "ctx-local", "web": True}
        await ws.send(json.dumps(run))
        started_value = (await until(ws, "coding.started"))["value"]
        assert (started_value["coder"], started_value["web"]) == ("ctx-local", True)
        await ws.send(json.dumps(run))
        assert "already going" in (await until(ws, "coding.error"))["value"]["error"]
        release.set()
        done = (await until(ws, "coding.done"))["value"]
    assert done["branch"] == "hai-coder/x"
    # One run, handed the agents' own key for context and the gate, never the surface's.
    assert started == [
        ("add a flag", repo.resolve(), "pytest -q", OMP_TOKEN, "opus", "ctx-local", True)
    ]


async def test_the_runs_list_carries_the_tiers_a_run_may_be_given(gate, monkeypatch, tmp_path):
    url, *_ = gate
    monkeypatch.setattr(coding, "RUNS", tmp_path / "runs")
    opus = {"name": "opus", "runner": "claude", "plans": True}
    monkeypatch.setattr(coding, "tiers", lambda: [opus])
    async with connect(url, additional_headers={"x-pronis-token": COCKPIT_TOKEN}) as ws:
        await read_until(ws, AG.MESSAGES_SNAPSHOT)
        await ws.send(json.dumps({"type": "coding.list"}))
        value = (await until(ws, "coding.list"))["value"]
    assert value == {"runs": [], "tiers": [opus]}


async def test_a_goal_outside_the_repos_root_never_starts(gate):
    url, started, _, _ = gate
    async with connect(url, additional_headers={"x-pronis-token": COCKPIT_TOKEN}) as ws:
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
        library, "write",
        lambda file_id, text, base: written.append((file_id, text, base)) or {"ok": True},
    )
    async with connect(url, additional_headers={"x-pronis-token": COCKPIT_TOKEN}) as ws:
        await read_until(ws, AG.MESSAGES_SNAPSHOT)
        await ws.send(json.dumps({"type": "library.save", "id": "soul", "text": "mine"}))
        assert "error" not in (await until(ws, "library.saved"))["value"]
        # The fact store merges against what the editor opened with.
        await ws.send(json.dumps(
            {"type": "library.save", "id": "facts", "text": "new", "base": "old"}))
        assert "error" not in (await until(ws, "library.saved"))["value"]
    assert written == [("soul", "mine", None), ("facts", "new", "old")]


async def test_a_timed_out_run_takes_its_children_with_it(tmp_path):
    pidfile = tmp_path / "pid"
    with pytest.raises(coding.CodingError, match="stopped after"):
        await coding.run("fix it", tmp_path, argv=hangs_with_a_grandchild(pidfile), timeout=0.5)
    assert_grandchild_killed(pidfile)
