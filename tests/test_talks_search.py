"""The reader behind the engine's `past_talks` tool (talks.py `search`, `read`)."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from surface import talks


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("PRONIS_TALKS_DIR", str(tmp_path / "talks"))
    (tmp_path / "talks").mkdir()
    return tmp_path / "talks"


def _talk(folder, talk_id, updated, *said, title="a talk"):
    messages = [{"id": str(i), "role": role, "content": text} for i, (role, text) in enumerate(said)]
    (folder / f"{talk_id}.json").write_text(json.dumps(
        {"id": talk_id, "title": title, "updated": updated, "messages": messages}))


def _ids(found):
    return [r["id"] for r in found["results"]]


def test_accents_and_case_do_not_matter(folder):
    _talk(folder, "a" * 12, "2026-01-01", ("user", "La CHAUDIÈRE fait du bruit"))
    for query in ("chaudiere", "Chaudière BRUIT"):
        found = talks.search(query)
        assert _ids(found) == ["a" * 12]
        assert found["results"][0]["excerpts"] == [{"who": "user", "text": "La CHAUDIÈRE fait du bruit"}]


def test_words_may_lie_in_two_messages_but_one_message_ranks_first(folder):
    _talk(folder, "a" * 12, "2026-03-01", ("user", "the boiler"), ("assistant", "costs a lot"))
    _talk(folder, "b" * 12, "2026-01-01", ("user", "boiler costs"))
    _talk(folder, "c" * 12, "2026-02-01", ("user", "boiler costs"))
    _talk(folder, "d" * 12, "2026-04-01", ("user", "boiler only"))
    assert _ids(talks.search("boiler costs")) == ["c" * 12, "b" * 12, "a" * 12]


def test_the_title_counts_and_notes_do_not(folder):
    _talk(folder, "a" * 12, "2026-01-01", ("note", "kumquat"), ("user", "hello"))
    _talk(folder, "b" * 12, "2026-01-01", ("user", "hello"), title="Kumquat jam")
    assert _ids(talks.search("kumquat")) == ["b" * 12]


def test_the_current_talk_is_left_out(folder):
    _talk(folder, "a" * 12, "2026-01-01", ("user", "kumquat"))
    _talk(folder, "b" * 12, "2026-01-02", ("user", "kumquat"))
    for query in ("kumquat", ""):
        found = talks.search(query, skip="b" * 12)
        assert _ids(found) == ["a" * 12] and found["searched"] == 1


def test_a_broken_file_is_counted_and_a_conflict_copy_ignored(folder):
    _talk(folder, "a" * 12, "2026-01-01", ("user", "kumquat"))
    (folder / ("b" * 12 + ".json")).write_text('{"id": "b')
    (folder / ("c" * 12 + ".json")).write_text('["not a talk"]')
    (folder / ("a" * 12 + ".sync-conflict.json")).write_text("{")
    found = talks.search("kumquat")
    assert (_ids(found), found["searched"], found["unreadable"]) == (["a" * 12], 1, 2)


def test_an_empty_or_missing_folder(folder):
    nothing = {"searched": 0, "unreadable": 0, "matched": 0, "results": []}
    assert talks.search("kumquat") == nothing
    folder.rmdir()
    assert talks.search("") == nothing


def test_a_long_message_is_cut_around_the_word(folder):
    _talk(folder, "a" * 12, "2026-01-01", ("user", "é " * 500 + "kumquat " + "x " * 500))
    text = talks.search("kumquat")["results"][0]["excerpts"][0]["text"]
    assert "kumquat" in text and text.startswith("…") and text.endswith("…") and len(text) < 260


def test_read_gives_what_was_said_and_refuses_other_ids(folder):
    _talk(folder, "a" * 12, "2026-01-01", ("user", "hi"), ("note", "internal"), ("assistant", "yo"))
    assert talks.read("a" * 12)["messages"] == [{"who": "user", "text": "hi"}, {"who": "assistant", "text": "yo"}]
    assert talks.read("b" * 12) == {"error": "unknown"}
    assert talks.read("../../etc") == {"error": "unknown"}
    (folder / ("c" * 12 + ".json")).write_text("{")
    assert talks.read("c" * 12) == {"error": "unreadable"}


def test_reading_moves_no_file_and_sees_one_not_yet_moved(folder, tmp_path):
    local = tmp_path / "xdg" / "pronis" / "talks"
    local.mkdir(parents=True)
    _talk(local, "a" * 12, "2026-01-01", ("user", "kumquat"))
    assert _ids(talks.search("kumquat")) == ["a" * 12]
    assert talks.read("a" * 12)["messages"]
    assert (local / ("a" * 12 + ".json")).exists() and not list(folder.iterdir())


def test_the_command_line_takes_a_query_starting_with_a_dash(folder):
    _talk(folder, "a" * 12, "2026-01-01", ("user", "run it with -x"))

    def run(*args):
        done = subprocess.run([sys.executable, "-m", "surface.talks", *args],
                              capture_output=True, text=True, env=dict(os.environ), check=True)
        return json.loads(done.stdout)

    assert _ids(run("--search", "-x", "")) == ["a" * 12]
    assert run("--read", "a" * 12)["messages"][0]["text"] == "run it with -x"
