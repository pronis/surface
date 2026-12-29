"""What the reader must keep true: it reads the right file, and only that file.

Two different sources, one rule each. A transcript is somebody's whole working
day and a note is their private vault, so the tests that matter are the ones
about what a request cannot reach — outside the root, and the session log.
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from surface import notes, statefile, transcripts  # noqa: E402


def write_jsonl(path, records) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))


def claude_session(root, project, name, *, title="Autostart configuration"):
    """A Claude Code log: mixed record types, the title rewritten as it goes."""
    write_jsonl(root / project / f"{name}.jsonl", [
        {"type": "mode", "mode": "normal"},
        {"type": "user", "timestamp": "2026-09-08T10:00:00Z",
         "message": {"role": "user", "content": "SECRET-PROMPT-BODY"}},
        {"type": "ai-title", "aiTitle": "a first guess at the title"},
        {"type": "assistant", "timestamp": "2026-09-08T10:00:04Z", "message": {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "weighing it up", "signature": "AAAA"},
                {"type": "text", "text": "here is the answer"},
                {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}},
            ],
        }},
        {"type": "user", "timestamp": "2026-09-08T10:00:06Z", "message": {
            "role": "user",
            "content": [{"type": "tool_result", "content": [{"type": "text", "text": "a b c"}]}],
        }},
        {"type": "ai-title", "aiTitle": title},
    ])
    return root / project / f"{name}.jsonl"


def omp_session(root, project, name, *, title="Activate file-list rendering"):
    """An oh-my-pi log: its own record types, its title at the top."""
    write_jsonl(root / project / f"{name}.jsonl", [
        {"type": "title", "title": title},
        {"type": "session", "id": name, "cwd": "/home/someone/code", "title": title},
        {"type": "message", "timestamp": "2026-09-08T09:00:00Z", "message": {
            "role": "user", "content": [{"type": "text", "text": "can you activate this"}]}},
        {"type": "custom", "note": "not a turn"},
    ])
    return root / project / f"{name}.jsonl"


@pytest.fixture
def stores(tmp_path, monkeypatch):
    claude, omp = tmp_path / "claude", tmp_path / "omp"
    monkeypatch.setenv("PRONIS_CLAUDE_PROJECTS", str(claude))
    monkeypatch.setenv("PRONIS_OMP_SESSIONS", str(omp))
    return claude, omp


def test_sessions_lists_both_agents_newest_first_with_their_own_titles(stores):
    claude, omp = stores
    old = omp_session(omp, "-Documents", "01a00ef7")
    new = claude_session(claude, "-home-someone-code", "f8503e97")
    os.utime(old, (1_000_000, 1_000_000))
    os.utime(new, (2_000_000, 2_000_000))

    listed = transcripts.sessions()
    assert [s["id"] for s in listed] == ["f8503e97", "01a00ef7"]
    assert listed[0]["agent"] == "claude-code"
    # The last ai-title, not the first: Claude Code renames a session as it
    # learns what it is about, and the picker must show what it ended up being.
    assert listed[0]["title"] == "Autostart configuration"
    assert listed[1]["title"] == "Activate file-list rendering"


def test_subagents_are_listed_under_their_parent_never_beside_it(stores):
    claude, _ = stores
    parent = claude_session(claude, "-home-someone-code", "f8503e97")
    subdir = claude / "-home-someone-code" / "f8503e97" / "subagents"
    write_jsonl(subdir / "agent-a1.jsonl", [{"type": "user", "isSidechain": True,
        "message": {"role": "user", "content": "go read chunk 1"}}])
    (subdir / "agent-a1.meta.json").write_text(json.dumps(
        {"agentType": "general-purpose", "description": "Analyze chat chunk 1"}))
    write_jsonl(subdir / "agent-a2.jsonl", [{"type": "user", "isSidechain": True,
        "message": {"role": "user", "content": "no meta beside this one"}}])
    os.utime(parent, (1_000_000, 1_000_000))
    os.utime(subdir / "agent-a1.jsonl", (3_000_000, 3_000_000))

    listed = transcripts.sessions()
    assert [s["id"] for s in listed] == ["f8503e97"]
    children = listed[0]["subagents"]
    assert [c["id"] for c in children] == ["agent-a1", "agent-a2"]
    assert children[0]["title"] == "Analyze chat chunk 1"
    assert children[0]["kind"] == "general-purpose"
    assert children[1]["title"] is None
    # A subagent is still readable on its own, by the id the list gave it.
    assert transcripts.read("claude-code", "agent-a1")["messages"] == 1


STEM_DEFAULT = "2026-09-11T10-00-00-000Z_01a00000-aaaa-7000-8000-000000000001"
STEM_PROFILE = "2026-09-11T11-00-00-000Z_01a00000-bbbb-7000-8000-000000000002"
STEM_SPARE = "2026-09-11T11-30-00-000Z_01a00000-cccc-7000-8000-000000000003"
STEM_TAB = "2026-09-11T12-00-00-000Z_01a00000-dddd-7000-8000-000000000004"


def omp_file(path, stem, *, title=None, prompt="a synthetic first prompt", at="2026-09-11T10:00:00Z"):
    """An oh-my-pi log or subagent log as it is written: a session header
    (carrying the title only when omp named one), then the turns."""
    header = {"type": "session", "version": 3, "id": stem.partition("_")[2] or stem,
              "timestamp": at, "cwd": "/home/someone/code"}
    write_jsonl(path, [
        {**header, **({"title": title} if title else {})},
        {"type": "message", "id": "3ff67fef", "parentId": None, "timestamp": at, "message": {
            "role": "user", "content": [{"type": "text", "text": prompt}]}},
    ])
    return path


@pytest.fixture
def omp_sources(tmp_path, monkeypatch, stores):
    """One omp session in each kind of root: the default profile, two named
    profiles (one with a launcher in the table, one without) and a cockpit tab's
    own directory. The tab's copy of STEM_TAB is also in the spare profile, older."""
    from surface.terminals import records

    _, default = stores
    profiles, state = tmp_path / "profiles", tmp_path / "state"
    monkeypatch.setenv("PRONIS_OMP_PROFILES", str(profiles))
    monkeypatch.setattr(records, "STATE_DIR", state)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    profile_one, spare = profiles / "door/agent/sessions/-proj", profiles / "spare/agent/sessions/-proj"
    omp_file(default / "-proj" / f"{STEM_DEFAULT}.jsonl", STEM_DEFAULT, title="Default one")
    omp_file(profile_one / f"{STEM_PROFILE}.jsonl", STEM_PROFILE, title="Profile one")
    omp_file(spare / f"{STEM_SPARE}.jsonl", STEM_SPARE, title="Spare one")
    omp_file(spare / f"{STEM_TAB}.jsonl", STEM_TAB, title="Tab one", at="2026-09-11T12:00:00Z")
    omp_file(state / "omp/hai-omp-door-1" / f"{STEM_TAB}.jsonl", STEM_TAB, title="Tab one",
             at="2026-09-11T12:30:00Z")
    # Child ids repeat across sessions: both parents have a `0-Explore`.
    for stem, parent in ((STEM_DEFAULT, default / "-proj"), (STEM_PROFILE, profile_one)):
        omp_file(parent / stem / "0-Explore.jsonl", "0-Explore",
                 title="Map the router" if stem == STEM_DEFAULT else "Map the schema")
        (parent / stem / "0-Explore.md").write_text("output")
    omp_file(default / "-proj" / STEM_DEFAULT / "1-Task.jsonl", "1-Task", prompt="Rename the flag")
    return default, profile_one, state


def test_every_omp_source_is_listed_once_with_the_launcher_that_resumes_it(omp_sources):
    listed = transcripts.sessions(profile_launchers={"door": "omp-door"})
    assert listed, "fixtures were not seen"
    assert {s["id"]: s["launcher"] for s in listed} == {
        STEM_DEFAULT: "omp", STEM_PROFILE: "omp-door",
        STEM_SPARE: None,  # no launcher passes `--profile spare`
        STEM_TAB: "omp-door",  # the tab dir's copy is the newer one, not the spare profile's
    }
    assert [s["title"] for s in listed if s["id"] == STEM_TAB] == ["Tab one"]
    assert not any(s["id"].startswith(("0-", "1-")) for s in listed), "a subagent became a row"


def _launchers(listed):
    return {s["id"]: s["launcher"] for s in listed}


def test_a_profile_is_read_under_either_name_it_has_on_disk(omp_sources, tmp_path):
    assert _launchers(transcripts.sessions(profile_launchers={"door": "omp-door"}))[STEM_PROFILE] == "omp-door"
    # Only the old name on disk, as on a box the setup step has not reached: still read, still resumable.
    profiles = tmp_path / "profiles"
    (profiles / "door").rename(profiles / "hai")
    assert _launchers(transcripts.sessions(profile_launchers={"hai": "omp-door"}))[STEM_PROFILE] == "omp-door"
    # The shipped table names `door` (its tab starts `hai` there, `tmux._profile_on_disk`).
    assert _launchers(transcripts.sessions(profile_launchers={"door": "omp-door"}))[STEM_PROFILE] == "omp-door"
    assert STEM_PROFILE in _launchers(transcripts.sessions())


@pytest.mark.parametrize("table_name", ["door", "hai"])
def test_the_old_name_kept_as_a_link_lists_each_session_once_under_the_real_launcher(
        omp_sources, tmp_path, table_name):
    (tmp_path / "profiles" / "hai").symlink_to("door")
    listed = transcripts.sessions(profile_launchers={table_name: "omp-door"})
    assert [s["id"] for s in listed].count(STEM_PROFILE) == 1
    assert _launchers(listed)[STEM_PROFILE] == "omp-door"
    paths = [r.path for r in transcripts.roots()["oh-my-pi"]]
    assert any(p.parts[-3] == "door" for p in paths) and not any(p.parts[-3] == "hai" for p in paths)


def test_a_tab_directory_names_its_launcher(omp_sources):
    _, _, state = omp_sources
    omp_file(state / "omp/hai-omp-cloud-3" / "2026-09-11T13-00-00-000Z_x.jsonl", "x")
    omp_file(state / "omp/not-a-tab" / "2026-09-11T13-00-00-000Z_y.jsonl", "y")
    launchers = {s["id"]: s["launcher"] for s in transcripts.sessions()}
    assert launchers["2026-09-11T13-00-00-000Z_x"] == "omp-cloud"
    # A directory that is no tab's has no launcher to name, so it is not a root.
    assert "2026-09-11T13-00-00-000Z_y" not in launchers


def test_an_omp_subagent_is_listed_under_its_parent_with_its_title_and_kind(omp_sources):
    parent = next(s for s in transcripts.sessions() if s["id"] == STEM_DEFAULT)
    children = {c["id"]: c for c in parent["subagents"]}
    assert children.keys() == {f"{STEM_DEFAULT}.0-Explore", f"{STEM_DEFAULT}.1-Task"}
    explore, task = children[f"{STEM_DEFAULT}.0-Explore"], children[f"{STEM_DEFAULT}.1-Task"]
    assert (explore["title"], explore["kind"]) == ("Map the router", "explore")
    # No title in its header: named by its first prompt, as a Claude session is.
    assert (task["title"], task["kind"]) == ("Rename the flag", "task")


def test_a_repeated_omp_child_id_reads_and_trashes_the_right_session_file(omp_sources, tmp_path):
    default, profile_one, _ = omp_sources
    mine = f"{STEM_DEFAULT}.0-Explore"
    theirs = f"{STEM_PROFILE}.0-Explore"
    assert transcripts.read("oh-my-pi", mine)["title"] == "Map the router"
    assert transcripts.read("oh-my-pi", theirs)["title"] == "Map the schema"

    transcripts.trash("oh-my-pi", theirs)
    assert not (profile_one / STEM_PROFILE / "0-Explore.jsonl").exists()
    assert (default / "-proj" / STEM_DEFAULT / "0-Explore.jsonl").exists()
    with pytest.raises(transcripts.TranscriptError):
        transcripts.read("oh-my-pi", theirs)

    # A parent takes its artifacts directory with it, as Claude's takes its subagents.
    transcripts.trash("oh-my-pi", STEM_DEFAULT)
    assert not (default / "-proj" / STEM_DEFAULT).exists()
    assert not (default / "-proj" / f"{STEM_DEFAULT}.jsonl").exists()


def test_a_stem_in_two_roots_is_read_from_the_copy_written_last(omp_sources, tmp_path):
    _, _, state = omp_sources
    tab = state / "omp/hai-omp-door-1" / f"{STEM_TAB}.jsonl"
    spare = tmp_path / f"profiles/spare/agent/sessions/-proj/{STEM_TAB}.jsonl"
    for newer, older in ((tab, spare), (spare, tab)):
        os.utime(newer, (2_000_000, 2_000_000))
        os.utime(older, (1_000_000, 1_000_000))
        assert transcripts._find("oh-my-pi", STEM_TAB)[0] == newer


def test_the_list_carries_no_message_text(stores):
    claude, _ = stores
    claude_session(claude, "-home-someone-code", "f8503e97")
    assert "SECRET-PROMPT-BODY" not in json.dumps(transcripts.sessions())


def test_a_read_renders_every_kind_of_block(stores):
    claude, _ = stores
    claude_session(claude, "-home-someone-code", "f8503e97")
    out = transcripts.read("claude-code", "f8503e97")

    assert out["title"] == "Autostart configuration"
    assert out["messages"] == 3
    kinds = [(t["role"], t["kind"]) for t in out["turns"]]
    assert kinds == [
        ("user", "text"),
        ("assistant", "thinking"),
        ("assistant", "text"),
        ("assistant", "tool"),
        ("user", "result"),
    ]
    tool = next(t for t in out["turns"] if t["kind"] == "tool")
    assert tool["tool"] == "Bash" and "ls" in tool["text"]
    assert out["turns"][-1]["text"] == "a b c"


def test_oh_my_pi_turns_are_read_from_its_own_record_type(stores):
    _, omp = stores
    omp_session(omp, "-Documents", "01a00ef7")
    out = transcripts.read("oh-my-pi", "01a00ef7")
    assert out["messages"] == 1
    assert out["turns"][0]["text"] == "can you activate this"


def test_an_oh_my_pi_tool_call_and_its_result_are_read_as_a_call_and_a_result(stores):
    """The shapes that were silently dropped: `toolCall` blocks and `toolResult`."""
    _, omp = stores
    write_jsonl(omp / "-Documents" / "tools.jsonl", [
        {"type": "session", "id": "tools", "cwd": "/home/someone/code"},
        {"type": "message", "message": {"role": "assistant", "content": [
            {"type": "toolCall", "id": "t1", "name": "glob",
             "arguments": {"path": "**/file-list.ts"}, "intent": "Locating file-list.ts"},
        ]}},
        {"type": "message", "message": {
            "role": "toolResult", "toolName": "glob", "isError": True,
            "content": [{"type": "text", "text": "No files found matching pattern"}]}},
    ])
    out = transcripts.read("oh-my-pi", "tools")
    call, result = out["turns"]
    assert call["kind"] == "tool" and call["tool"] == "glob"
    assert call["intent"] == "Locating file-list.ts" and "file-list.ts" in call["text"]
    assert result["kind"] == "result" and result["tool"] == "glob"
    assert result["error"] is True and "No files found" in result["text"]
    assert out["meter"]["tools"] == 1 and out["meter"]["errors"] == 1


def test_the_meter_reports_what_each_agent_wrote_down_and_invents_nothing(stores):
    """Both spellings of usage add up; a price only appears where one was quoted."""
    claude, omp = stores
    write_jsonl(omp / "-Documents" / "spend.jsonl", [
        {"type": "session", "id": "spend", "cwd": "/home/someone/code"},
        {"type": "message", "message": {
            "role": "assistant", "content": [{"type": "text", "text": "hi"}],
            "model": "hai//home/someone/models/Nemotron-3-Nano.gguf", "duration": 6500.0,
            "usage": {"input": 2, "output": 269, "cacheRead": 40,
                      "cost": {"total": 0.2964}}}},
    ])
    write_jsonl(claude / "p" / "free.jsonl", [
        {"type": "assistant", "message": {
            "role": "assistant", "content": [{"type": "text", "text": "hi"}],
            "model": "claude-opus-5",
            "usage": {"input_tokens": 4, "output_tokens": 10,
                      "cache_read_input_tokens": 10005}}},
    ])
    paid = transcripts.read("oh-my-pi", "spend")["meter"]
    assert paid == {"replies": 1, "input": 2, "output": 269, "cached": 40,
                    "cost": 0.2964, "seconds": 6.5, "models": ["Nemotron-3-Nano.gguf"],
                    "tools": 0, "errors": 0}
    unpriced = transcripts.read("claude-code", "free")["meter"]
    assert unpriced["input"] == 4 and unpriced["cached"] == 10005
    # No price and no duration were written, so none is reported — a zero here
    # would read as "this session was free".
    assert unpriced["cost"] is None and unpriced["seconds"] is None
    assert unpriced["models"] == ["claude-opus-5"]


def test_each_answer_carries_what_all_its_model_calls_took(stores):
    """An answer is every call made for one message: the count sits on its last block."""
    _, omp = stores

    def said(role, *content, **rest):
        return {"type": "message", "message": {"role": role, "content": list(content), **rest}}

    def call(read, wrote):
        return {"model": "box/qwen", "duration": 1500,
                "usage": {"input": read, "output": wrote, "cacheRead": 100}}

    write_jsonl(omp / "-Documents" / "two.jsonl", [
        {"type": "session", "id": "two", "cwd": "/home/someone/code"},
        said("user", {"type": "text", "text": "first"}),
        said("assistant", {"type": "toolCall", "id": "t", "name": "read", "arguments": {}},
             **call(10, 1)),
        said("toolResult", {"type": "text", "text": "x"}, toolName="read"),
        said("assistant", {"type": "text", "text": "done"}, **call(20, 2)),
        said("user", {"type": "text", "text": "second"}),
        said("assistant", {"type": "text", "text": "again"}, **call(40, 4)),
        said("user", {"type": "text", "text": "third"}),
        said("assistant", {"type": "text", "text": "uncounted"}),
    ])
    out = transcripts.read("oh-my-pi", "two")
    meters = {t["text"]: t["meter"] for t in out["turns"] if "meter" in t}
    assert meters == {
        "done": {"replies": 2, "input": 30, "output": 3, "cached": 200, "cost": None,
                 "seconds": 3.0, "models": ["qwen"]},
        "again": {"replies": 1, "input": 40, "output": 4, "cached": 100, "cost": None,
                  "seconds": 1.5, "models": ["qwen"]},
    }
    assert (out["meter"]["replies"], out["meter"]["input"]) == (3, 70)


def test_what_lands_in_the_middle_of_an_answer_does_not_split_its_count(stores):
    claude, _ = stores

    def said(kind, text, n=0, **record):
        usage = {"usage": {"input_tokens": 1, "output_tokens": n}, "id": f"m{n}"} if n else {}
        return {"type": kind, "message": {"role": kind, "content": text, **usage}, **record}

    write_jsonl(claude / "p" / "asides.jsonl", [
        said("user", "do it"),
        said("assistant", "one", 5),
        said("user", "<system-reminder>x</system-reminder>", isMeta=True),
        said("assistant", "two", 7),
        said("user", "<local-command-stdout>x</local-command-stdout>"),
        said("user", "<bash-stdout>x</bash-stdout><bash-stderr></bash-stderr>"),
        said("user", "look there", isSidechain=True),
        said("assistant", "found", 2, isSidechain=True),
        said("assistant", "three", 9),
        said("assistant", "still looking", 1, isSidechain=True),
        said("user", "carry on", isMeta=True, promptSource="system"),
        said("assistant", "four", 11),
    ])
    out = transcripts.read("claude-code", "asides")
    assert {t["text"]: t["meter"]["output"] for t in out["turns"] if "meter" in t} == {
        "three": 24, "four": 11}


def test_a_reply_claude_code_wrote_as_several_records_is_counted_once(stores):
    """One record per content block, each repeating the reply's id and usage."""
    claude, _ = stores
    usage = {"input_tokens": 4, "output_tokens": 10, "cache_creation_input_tokens": 600,
             "cache_read_input_tokens": 1000}
    block = {"role": "assistant", "id": "msg_1", "model": "claude-opus-5", "usage": usage}
    write_jsonl(claude / "p" / "split.jsonl", [
        {"type": "assistant", "message": {**block, "content": [{"type": "thinking", "thinking": "hm"}]}},
        {"type": "assistant", "message": {**block, "content": [{"type": "text", "text": "hi"}]}},
    ])
    out = transcripts.read("claude-code", "split")
    assert "meter" not in out["turns"][0]
    for meter in (out["turns"][1]["meter"], out["meter"]):
        assert (meter["replies"], meter["input"], meter["output"], meter["cached"]) == (1, 604, 10, 1000)


def test_a_long_session_shows_its_end_and_says_what_it_dropped(stores):
    claude, _ = stores
    write_jsonl(claude / "p" / "long.jsonl", [
        {"type": "user", "message": {"role": "user", "content": f"turn {i}"}} for i in range(50)
    ])
    out = transcripts.read("claude-code", "long", limit=10)
    assert out["messages"] == 50
    assert len(out["turns"]) == 10
    assert out["dropped"] == 40
    assert out["turns"][-1]["text"] == "turn 49", "the reader showed the start, not the end"


@pytest.mark.parametrize("session_id", ["../../../etc/passwd", "a/b", "", "..", "x" * 200])
def test_a_session_id_that_is_not_a_filename_is_refused(stores, session_id):
    with pytest.raises(transcripts.TranscriptError):
        transcripts.read("claude-code", session_id)


def test_a_session_id_with_a_trailing_newline_is_not_a_filename():
    assert transcripts.SAFE_ID.match("abc\n") is None


def test_an_unknown_agent_reads_nothing(stores):
    with pytest.raises(transcripts.TranscriptError):
        transcripts.read("some-other-agent", "f8503e97")


def test_a_symlink_out_of_the_store_is_not_followed(stores, tmp_path):
    claude, _ = stores
    outside = tmp_path / "elsewhere.jsonl"
    write_jsonl(outside, [{"type": "user", "message": {"role": "user", "content": "not yours"}}])
    (claude / "p").mkdir(parents=True)
    (claude / "p" / "sneaky.jsonl").symlink_to(outside)
    with pytest.raises(transcripts.TranscriptError):
        transcripts.read("claude-code", "sneaky")


# -- the vault side ---------------------------------------------------------


@pytest.fixture
def vault(tmp_path, monkeypatch):
    root = tmp_path / "private"
    (root / "Work").mkdir(parents=True)
    (root / "Focus point.md").write_text("# Focus point\n\n- [ ] one thing\n")
    monkeypatch.setenv("PRONIS_VAULT", str(root))
    return root


def test_a_note_comes_back_with_its_text_and_a_way_to_open_it_properly(vault):
    out = notes.read("Focus point.md")
    assert out["title"] == "Focus point"
    assert "- [ ] one thing" in out["text"]
    assert out["href"].startswith("obsidian://open?vault=private&file=Focus%20point")


@pytest.mark.parametrize("path", [
    "../../../etc/passwd",
    "/etc/passwd",
    "Work/../../outside.md",
    "Focus point.txt",
    "",
])
def test_a_path_that_leaves_the_vault_or_is_not_a_note_is_refused(vault, path):
    with pytest.raises(notes.NoteError):
        notes.read(path)


def test_a_symlink_out_of_the_vault_is_not_followed(vault, tmp_path):
    secret = tmp_path / "secret.md"
    secret.write_text("someone else's")
    (vault / "link.md").symlink_to(secret)
    with pytest.raises(notes.NoteError):
        notes.read("link.md")


def test_a_file_in_the_vault_that_is_not_a_note_is_refused(vault):
    """The suffix check, against a file that really is there.

    A traversal is caught by containment; this is the other half — the vault
    holds more than notes, and the reader is not a way to page through it.
    """
    (vault / "secrets.env").write_text("TOKEN=not-for-the-page")
    with pytest.raises(notes.NoteError):
        notes.read("secrets.env")


def test_the_project_is_read_from_the_log_rather_than_guessed_from_the_directory(stores):
    """A subagent log sits under `subagents/`, which says nothing about where it ran."""
    claude, _ = stores
    write_jsonl(claude / "-home-someone-code" / "subagents" / "agent-abc.jsonl", [
        {"type": "user", "cwd": "/home/someone/code",
         "message": {"role": "user", "content": "go"}},
    ])
    assert transcripts.read("claude-code", "agent-abc")["project"] == "/home/someone/code"


def test_a_note_too_large_to_show_says_so_rather_than_sending_it(vault, monkeypatch):
    monkeypatch.setattr(notes, "MAX_BYTES", 16)
    with pytest.raises(notes.NoteError, match="too large"):
        notes.read("Focus point.md")


# -- over the socket --------------------------------------------------------


async def test_a_note_answers_only_the_asker_and_never_the_session_log(vault, tmp_path):
    """The two rules that make reading a private note in the page acceptable.

    A note is not an event: it goes to the one client that asked, and it does
    not enter the log the replay view can scrub, where anyone who can open the
    cockpit would find the owner's vault waiting for them.
    """
    from websockets.asyncio.client import connect

    from surface.config import Config
    from surface.gateway import Gateway
    from surface.sessionlog import SessionLog

    log = SessionLog(str(tmp_path / "sessions.db"))
    gateway = Gateway(Config(tokens={"cockpit": "t"}, host="127.0.0.1", port=0), log=log)
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with connect(url, additional_headers={"x-pronis-token": "t"}) as ws:
            while json.loads(await ws.recv())["type"] != "STATE_SNAPSHOT":
                pass
            await ws.send(json.dumps({"type": "note", "path": "Focus point.md"}))
            async with asyncio.timeout(20):
                while True:
                    ev = json.loads(await ws.recv())
                    if ev.get("name") == "note.read":
                        break
            assert "one thing" in ev["value"]["text"]

    rows = log._conn.execute("SELECT payload FROM events")
    logged = json.dumps([json.loads(row[0]) for row in rows])
    assert "one thing" not in logged, "the note's text reached the session log"


async def test_a_refused_path_answers_with_an_error_rather_than_silence(vault, tmp_path):
    """A dead click is indistinguishable from a broken page; a refusal is not."""
    from websockets.asyncio.client import connect

    from surface.config import Config
    from surface.gateway import Gateway
    from surface.sessionlog import SessionLog

    gateway = Gateway(
        Config(tokens={"cockpit": "t"}, host="127.0.0.1", port=0),
        log=SessionLog(str(tmp_path / "s.db")),
    )
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with connect(url, additional_headers={"x-pronis-token": "t"}) as ws:
            while json.loads(await ws.recv())["type"] != "STATE_SNAPSHOT":
                pass
            await ws.send(json.dumps({"type": "note", "path": "../../../etc/passwd"}))
            async with asyncio.timeout(20):
                while True:
                    ev = json.loads(await ws.recv())
                    if ev.get("name") == "note.read":
                        break
            assert ev["value"]["error"]


async def test_the_socket_keeps_serving_while_a_transcript_is_read(stores, tmp_path):
    """The read is off the event loop: a 40 MB log must not stall other clients."""
    from websockets.asyncio.client import connect

    from surface.config import Config
    from surface.gateway import Gateway
    from surface.sessionlog import SessionLog

    claude, _ = stores
    claude_session(claude, "-home-someone-code", "f8503e97")
    slow = {"count": 0}

    def counting_read(*args, **kwargs):
        slow["count"] += 1
        time.sleep(0.05)
        return {"agent": "claude-code", "id": "f8503e97", "turns": []}

    gateway = Gateway(
        Config(tokens={"cockpit": "t"}, host="127.0.0.1", port=0),
        log=SessionLog(str(tmp_path / "s.db")),
    )
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with connect(url, additional_headers={"x-pronis-token": "t"}) as ws:
            while json.loads(await ws.recv())["type"] != "STATE_SNAPSHOT":
                pass
            import surface.transcripts as module

            original, module.read = module.read, counting_read
            try:
                await ws.send(json.dumps(
                    {"type": "transcript", "agent": "claude-code", "id": "f8503e97"}
                ))
                # While that runs in a thread, the loop still answers this one.
                await ws.send(json.dumps({"type": "sessions"}))
                seen = set()
                async with asyncio.timeout(20):
                    while {"transcript.read", "session.list"} - seen:
                        ev = json.loads(await ws.recv())
                        if ev.get("name"):
                            seen.add(ev["name"])
            finally:
                module.read = original
    assert slow["count"] == 1


# -- deleting a session -------------------------------------------------------


def test_a_deleted_session_goes_to_the_trash_with_its_subagents(stores, tmp_path,
                                                               monkeypatch):
    claude, _ = stores
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    claude_session(claude, "-home-someone-code", "f8503e97")
    claude_session(claude, "-home-someone-code", "keepme01")
    write_jsonl(claude / "-home-someone-code" / "f8503e97" / "subagents" / "agent-a1.jsonl",
                [{"type": "user", "message": {"role": "user", "content": "sub"}}])
    assert len(transcripts.sessions()) == 2

    answer = transcripts.trash("claude-code", "f8503e97")
    assert answer == {"agent": "claude-code", "id": "f8503e97"}

    assert [s["id"] for s in transcripts.sessions()] == ["keepme01"]
    trash = tmp_path / "data" / "Trash"
    assert (trash / "files" / "f8503e97.jsonl").is_file()
    assert (trash / "files" / "f8503e97" / "subagents" / "agent-a1.jsonl").is_file()
    # The .trashinfo is what lets the file manager put it back where it was.
    info = (trash / "info" / "f8503e97.jsonl.trashinfo").read_text()
    assert f"Path={claude}/-home-someone-code/f8503e97.jsonl" in info
    assert "DeletionDate=" in info


def test_a_second_delete_of_the_same_name_keeps_the_first(stores, tmp_path, monkeypatch):
    claude, _ = stores
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    claude_session(claude, "a", "f8503e97", title="first")
    transcripts.trash("claude-code", "f8503e97")
    claude_session(claude, "a", "f8503e97", title="second")
    transcripts.trash("claude-code", "f8503e97")
    files = tmp_path / "data" / "Trash" / "files"
    assert sorted(p.name for p in files.iterdir()) == ["f8503e97.jsonl", "f8503e97.jsonl.2"]


@pytest.mark.parametrize("session_id", ["../../../etc/passwd", "a/b", "", ".."])
def test_a_delete_refuses_what_a_read_refuses(stores, tmp_path, monkeypatch,
                                              session_id):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    with pytest.raises(transcripts.TranscriptError):
        transcripts.trash("claude-code", session_id)
    assert not (tmp_path / "data").exists()


def test_a_symlink_out_of_the_store_is_not_trashed(stores, tmp_path, monkeypatch):
    claude, _ = stores
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    outside = tmp_path / "elsewhere.jsonl"
    write_jsonl(outside, [{"type": "user", "message": {"role": "user", "content": "not yours"}}])
    (claude / "p").mkdir(parents=True)
    (claude / "p" / "sneaky.jsonl").symlink_to(outside)
    with pytest.raises(transcripts.TranscriptError):
        transcripts.trash("claude-code", "sneaky")
    assert outside.exists()


def test_a_title_written_mid_session_is_found_past_the_head_and_tail(stores):
    # Claude Code wrote one ai-title 276 KB into a 20 MB session and never again.
    claude, _ = stores
    filler = {"type": "attachment", "blob": "x" * 4000}
    write_jsonl(claude / "a" / "f8503e97.jsonl", [filler] * 10
                + [{"type": "ai-title", "aiTitle": "Home page clock frame bug"}] + [filler] * 60)
    assert transcripts.sessions()[0]["title"] == "Home page clock frame bug"


def test_a_session_claude_never_titled_is_named_by_its_first_prompt(stores):
    claude, _ = stores
    write_jsonl(claude / "a" / "f8503e97.jsonl", [
        {"type": "user", "message": {"role": "user", "content":
            "<command-message>login</command-message>\n<command-args></command-args>"}},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "text", "text": "<system-reminder>harness</system-reminder>"},
            {"type": "text", "text": "  is there a way to secure this system so that people cannot "
                                     "use a local model that is obliterated"}]}},
        {"type": "user", "message": {"role": "user", "content": "a later prompt"}},
    ])
    title = transcripts.sessions()[0]["title"]
    assert title.startswith("is there a way to secure this system")
    assert len(title) <= transcripts.PROMPT_TITLE_CAP


def test_a_session_of_only_bang_commands_is_named_by_its_first_command(stores):
    """Eight runs of `! echo <url>` listed as "(untitled session)" (owner, 2026-12-28)."""
    claude, _ = stores
    path = claude / "a" / "f8503e97.jsonl"
    commands = [
        {"type": "user", "message": {"role": "user", "content": "<bash-input> echo https://example.org/zz</bash-input>"}},
        {"type": "user", "message": {"role": "user", "content":
            "<bash-stdout>https://example.org/zz</bash-stdout><bash-stderr></bash-stderr>"}},
        {"type": "user", "message": {"role": "user", "content": "<bash-input>ls</bash-input>"}},
    ]
    write_jsonl(path, commands)
    assert transcripts.sessions()[0]["title"] == "! echo https://example.org/zz"
    # The owner's own words name it better than a command run before them.
    write_jsonl(path, [*commands, {"type": "user", "message": {"role": "user", "content": "why is that link dead"}}])
    assert transcripts.sessions()[0]["title"] == "why is that link dead"


def test_a_rename_outranks_the_ai_title_written_after_it(stores):
    claude, _ = stores
    path = claude_session(claude, "a", "f8503e97")
    with path.open("a") as handle:
        handle.write(json.dumps({"type": "custom-title", "customTitle": "my own name",
                                 "sessionId": "f8503e97"}) + "\n")
        handle.write(json.dumps({"type": "ai-title", "aiTitle": "a later guess"}) + "\n")
    assert transcripts.sessions()[0]["title"] == "my own name"


def test_sessions_order_by_last_use_or_by_start_never_by_mtime(stores):
    claude, omp = stores
    # Started first, used last: the mtime (bumped by a rewrite hours after
    # the last turn) is set to put it last, and must not count.
    resumed = claude_session(claude, "-home-someone-code", "f8503e97")
    write_jsonl(resumed, [
        {"type": "user", "timestamp": "2026-09-01T08:00:00Z",
         "message": {"role": "user", "content": "begin"}},
        {"type": "ai-title", "aiTitle": "Autostart configuration"},
        {"type": "user", "timestamp": "2026-09-09T08:00:00Z",
         "message": {"role": "user", "content": "resume"}},
    ])
    fresh = omp_session(omp, "-Documents", "01a00ef7")  # all stamps 2026-09-08
    os.utime(resumed, (1_000_000, 1_000_000))
    os.utime(fresh, (2_000_000, 2_000_000))

    by_use = transcripts.sessions()
    assert [s["id"] for s in by_use] == ["f8503e97", "01a00ef7"]
    assert by_use[0]["at"] == by_use[0]["used"] == 1_788_940_800.0  # 2026-09-09T08:00Z
    assert by_use[0]["started"] == 1_788_249_600.0  # 2026-09-01T08:00Z
    by_start = transcripts.sessions(order="started")
    assert [s["id"] for s in by_start] == ["01a00ef7", "f8503e97"]
    assert by_start[1]["at"] == by_start[1]["started"]


def test_a_search_looks_through_every_session_not_only_the_newest(stores):
    claude, omp = stores
    old = omp_session(omp, "-Documents", "01a00ef7", title="Orb goes GREY on Été wallpaper")
    for n in range(3):
        claude_session(claude, "-home-someone-code", f"f8503e9{n}")
    os.utime(old, (1_000_000, 1_000_000))

    def found(query, **how):
        return [s["id"] for s in transcripts.sessions(query=query, **how)]

    assert transcripts.sessions(1)[0]["id"] != "01a00ef7"
    assert found("grey ORB", limit=1) == ["01a00ef7"]  # any order, any case
    assert found("été") == ["01a00ef7"]
    assert found("someone/code grey") == ["01a00ef7"]  # its folder and its title together
    assert len(found("autostart", limit=2)) == 2
    assert found("orb autostart") == []
    assert found("grey", only_saved=True) == []


def test_a_closed_session_was_last_used_when_it_was_closed(stores):
    claude, _ = stores
    # Claude Code writes an untimestamped cost-state record on exit, so the
    # mtime of a log ending on one is the close; an open one ends without it.
    turn = {"type": "user", "timestamp": "2026-09-09T08:00:00Z",
            "message": {"role": "user", "content": "hi"}}
    closed = claude_session(claude, "-home-someone-code", "c1053d00")
    write_jsonl(closed, [turn, {"type": "cost-state", "sessionId": "c1053d00",
                                "totalCostUSD": 0.1}])
    still_open = claude_session(claude, "-home-someone-code", "0be70000")
    write_jsonl(still_open, [turn])
    os.utime(closed, (1_788_944_400, 1_788_944_400))  # 09:00Z, an hour on
    os.utime(still_open, (1_788_948_000, 1_788_948_000))  # 10:00Z
    rows = {s["id"]: s for s in transcripts.sessions()}
    assert len(rows) == 2
    assert rows["c1053d00"]["used"] == 1_788_944_400.0
    assert rows["0be70000"]["used"] == 1_788_940_800.0  # its last turn, never the mtime
    assert [s["id"] for s in transcripts.sessions()] == ["c1053d00", "0be70000"]


def test_a_log_without_timestamps_is_ordered_by_its_mtime(stores):
    claude, _ = stores
    bare = claude / "-home-someone-code" / "bare0001.jsonl"
    write_jsonl(bare, [{"type": "user", "message": {"role": "user", "content": "hi"}}])
    os.utime(bare, (3_000_000, 3_000_000))
    (row,) = transcripts.sessions()
    assert row["started"] == row["used"] == row["at"] == 3_000_000.0


def test_a_log_that_vanishes_mid_listing_is_skipped_not_fatal(stores):
    """A dangling `.jsonl` is what `rglob` shows for a file deleted between the
    listing and its `stat`."""
    claude, omp = stores
    claude_session(claude, "proj", "keep")
    omp_session(omp, "proj", "keep-omp")
    (claude / "proj" / "gone.jsonl").symlink_to(claude / "proj" / "missing")
    parent = claude_session(claude, "proj", "parent")
    sub = parent.parent / "parent" / "subagents"
    write_jsonl(sub / "agent-a.jsonl", [{"type": "user"}])
    (sub / "agent-b.jsonl").symlink_to(sub / "missing")
    rows = {r["id"]: r for r in transcripts.sessions()}
    assert sorted(rows) == ["keep", "keep-omp", "parent"]
    assert [a["id"] for a in rows["parent"]["subagents"]] == ["agent-a"]
    # The omp log sits in the default profile's directory, not a cockpit tab's: no folder of the owner's.
    assert transcripts.recent_cwds() == []


def test_recent_cwds_counts_only_sessions_a_person_started(stores, tmp_path):
    """A script's runs (`claude -p`, omp from the bench or a lane) are not where the
    owner works: their folders were pinned in the cockpit's row (owner, 2026-12-09)."""
    from surface.terminals import records

    claude, omp = stores

    def claude_log(name, cwd, entrypoint, at):
        log = claude / "-proj" / f"{name}.jsonl"
        write_jsonl(log, [{"type": "user", "cwd": cwd, "entrypoint": entrypoint,
                           "message": {"role": "user", "content": "hi"}}])
        os.utime(log, (at, at))

    def omp_log(root, cwd, at):
        log = root / "-proj" / f"{cwd.strip('/').replace('/', '-')}.jsonl"
        write_jsonl(log, [{"type": "session", "id": "x", "cwd": cwd}])
        os.utime(log, (at, at))

    claude_log("typed", "/home/someone/typed", "cli", 1_000_000)
    claude_log("headless", "/home/someone/headless", "sdk-cli", 2_000_000)
    omp_log(omp, "/home/someone/bench", 3_000_000)
    omp_log(records.state_dir() / "omp" / "hai-omp-1", "/home/someone/tab", 4_000_000)
    assert transcripts.recent_cwds() == ["/home/someone/tab", "/home/someone/typed"]


def test_a_script_s_runs_stay_out_of_the_list_unless_looked_for(stores):
    """Six `claude -p "say ok"` probes topped Past sessions (owner, 2026-12-28)."""
    claude, _ = stores

    def log(name, *entrypoints):
        write_jsonl(claude / "-proj" / f"{name}.jsonl", [
            {"type": "user", "cwd": "/home/someone/proj", "entrypoint": e,
             "timestamp": f"2026-12-28T09:0{i}:00Z", "message": {"role": "user", "content": "say ok"}}
            for i, e in enumerate(entrypoints)])

    def ids(**how):
        return {s["id"] for s in transcripts.sessions(**how)}

    log("typed", "cli")
    log("zed", "sdk-ts")
    log("resumed", "sdk-cli", "cli")
    for n in range(3):
        log(f"probe{n}", "sdk-cli", "sdk-cli", "sdk-cli")

    # The probes are the newest, and take no place in a short list either.
    assert ids() == ids(limit=3) == {"typed", "zed", "resumed"}
    assert "probe0" in ids(query="proj")
    transcripts.save("probe1", True)
    assert ids(only_saved=True) == {"probe1"}
    assert ids() == {"typed", "zed", "resumed", "probe1"}


def test_a_second_listing_reads_only_the_logs_written_since(stores, monkeypatch):
    claude, _ = stores
    still = claude_session(claude, "-home-someone-code", "still001")
    grown = claude_session(claude, "-home-someone-code", "grown001")
    before = {s["id"]: s for s in transcripts.sessions()}
    assert set(before) == {"still001", "grown001"}

    with grown.open("a") as f:
        f.write(json.dumps({"type": "custom-title", "customTitle": "Renamed"}) + "\n")
        f.write(json.dumps({"type": "user", "timestamp": "2030-01-01T00:00:00Z",
                            "message": {"role": "user", "content": "more"}}) + "\n")
    opened: list = []
    real_open = pathlib.Path.open
    monkeypatch.setattr(pathlib.Path, "open", lambda self, *a, **k: opened.append(self) or real_open(self, *a, **k))
    after = {s["id"]: s for s in transcripts.sessions()}

    assert grown in opened and still not in opened
    assert after["still001"] == before["still001"]
    assert after["grown001"]["title"] == "Renamed"
    assert after["grown001"]["used"] > before["grown001"]["used"]


# -- saving a session for later -----------------------------------------------


def test_a_saved_session_is_kept_and_the_saved_view_lists_it_alone(stores):
    claude, omp = stores
    claude_session(claude, "-home-someone-code", "f8503e97")
    omp_session(omp, "-home-someone-code", "keepme01")
    assert transcripts.sessions(only_saved=True) == []

    assert transcripts.save("keepme01", True) == {"saved": ["keepme01"]}

    assert len(transcripts.sessions()) == 2
    assert transcripts.saved() == ["keepme01"]
    assert [s["id"] for s in transcripts.sessions(only_saved=True)] == ["keepme01"]

    assert transcripts.save("keepme01", False) == {"saved": []}
    assert transcripts.sessions(only_saved=True) == []


def test_saving_twice_keeps_one_mark_and_a_bad_id_is_refused(stores):
    transcripts.save("abc", True)
    assert transcripts.save("abc", True) == {"saved": ["abc"]}
    with pytest.raises(transcripts.TranscriptError):
        transcripts.save("../etc/passwd", True)


def test_a_box_s_own_old_list_joins_the_shared_one_once_and_is_kept(stores):
    shared = transcripts.saved_path()
    old = transcripts.legacy_saved_path()
    assert shared != old
    statefile.write_json(shared, ["fromother", "both"])
    statefile.write_json(old, ["both", "mine01"])

    assert transcripts.saved() == ["fromother", "both", "mine01"]
    assert not old.exists()
    assert json.loads(old.with_name(old.name + ".migrated").read_text()) == ["both", "mine01"]

    # Once merged, an unsave sticks: the old file never brings the id back.
    assert transcripts.save("mine01", False) == {"saved": ["fromother", "both"]}
    assert transcripts.saved() == ["fromother", "both"]


def test_last_reply_is_the_newest_assistant_text_of_either_agent(stores):
    claude, omp = stores
    claude_session(claude, "-home-someone-code", "abc-123")
    assert transcripts.last_reply("abc-123") == {
        "agent": "claude-code", "text": "here is the answer", "at": "2026-09-08T10:00:04Z"}
    path = omp_session(omp, "proj", "2026-09-08T09-00-00_xyz")
    with path.open("a") as f:
        for text in ("first", "second"):
            f.write(json.dumps({"type": "message", "timestamp": "2026-09-08T09:01:00Z", "message": {
                "role": "assistant", "content": [{"type": "text", "text": text}]}}) + "\n")
    assert transcripts.last_reply("2026-09-08T09-00-00_xyz")["text"] == "second"


def test_last_reply_is_none_when_nothing_is_said_or_found(stores):
    claude, omp = stores
    omp_session(omp, "proj", "only-the-prompt")
    assert transcripts.last_reply("only-the-prompt") is None
    assert transcripts.last_reply("no-such-session") is None
    assert transcripts.last_reply("../escape") is None
    assert transcripts.last_reply("") is None


def test_the_vault_is_the_env_then_vaults_toml_then_the_neutral_default(tmp_path, monkeypatch):
    monkeypatch.delenv("PRONIS_VAULT")
    monkeypatch.setattr(notes, "HOME", tmp_path)
    monkeypatch.setenv("PRONIS_VAULTS_FILE", str(tmp_path / "vaults.toml"))
    assert notes.root() == tmp_path / "Documents" / "vault"
    (tmp_path / "vaults.toml").write_text(f'private = "{tmp_path}/mine"\n')
    assert notes.root() == tmp_path / "mine"
    monkeypatch.setenv("PRONIS_VAULT", str(tmp_path / "env"))
    assert notes.root() == tmp_path / "env"
