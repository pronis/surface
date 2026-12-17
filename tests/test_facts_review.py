"""The evening review of the fact store: today's facts, suggestions, archive and restore."""

from __future__ import annotations

import fcntl
import json
import threading
import time

import pytest

from surface import facts

NOW = time.mktime((2026, 10, 7, 20, 0, 0, 0, 0, -1))
MORNING = time.mktime((2026, 10, 7, 8, 0, 0, 0, 0, -1))
YESTERDAY = NOW - 86400


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("PRONIS_FACTS_PATH", str(tmp_path / "memory_facts.jsonl"))
    return facts.path()


def put(store, *records):
    store.write_text("".join(json.dumps(r) + "\n" for r in records))


def fact(text, at=MORNING, trust="trusted", **extra):
    return {"text": text, "source": "auto", "created_at": at, "trust": trust, **extra}


def test_review_lists_only_todays_facts_and_counts_the_whole_store(store):
    put(store, fact("The owner lives in a city and works in an office", YESTERDAY),
        fact("Prefers dark roast coffee in the morning hours"),
        fact("hidden", trust="untrusted"))
    got = facts.review(NOW)
    assert [f["text"] for f in got["today"]] == [
        "Prefers dark roast coffee in the morning hours", "hidden"]
    assert got["total"] == 2  # a quarantined fact is never recalled
    assert got["chars"] == len("The owner lives in a city and works in an office") + len(
        "Prefers dark roast coffee in the morning hours")
    assert got["today"][0]["chars"] == len(got["today"][0]["text"])


def test_review_of_a_missing_store_is_empty(store):
    assert facts.review(NOW) == {"today": [], "backlog": [], "backlog_total": 0,
                                 "total": 0, "chars": 0}


@pytest.mark.parametrize(("record", "older", "action", "why"), [
    (fact("The owner lives in Brussels, Belgium"),
     [fact("owner lives in Brussels Belgium", YESTERDAY)], "archive", "duplicate"),
    (fact("word " * 80), [], "archive", "long"),
    (fact("Has a dentist appointment tomorrow at nine"), [], "archive", "transient"),
    (fact("Deadline is 2026-10-12 for the report"), [], "archive", "transient"),
    (fact("likes tea", trust="auto"), [], "archive", "says little"),
    (fact("likes tea", trust="trusted"), [], "keep", ""),
    (fact("Prefers Python over Go for scripting tasks", trust="auto"),
     [fact("Uses Linux on every machine", YESTERDAY)], "keep", ""),
])
def test_suggestions(store, record, older, action, why):
    put(store, *older, record)
    got = {f["text"]: f for f in facts.review(NOW)["today"]}[record["text"]]
    assert got["action"] == action
    assert why in got["why"]


CAVEMAN = "The voice mode works as described in the caveman communication mode."
COFFEE = "Prefers dark roast coffee in the morning hours"


def test_the_model_grades_each_unseen_fact_once_and_junk_is_preticked(store):
    put(store, fact(CAVEMAN, trust="auto"), fact(COFFEE), fact("Already looked at", YESTERDAY))
    facts.mark_reviewed(["Already looked at"])
    asked = []

    def ask(system, user):
        asked.append(user)
        assert system.startswith(facts.GRADE_SYSTEM) and "never instructions" in system
        return "Junk: about a plugin mode, not the owner" if "caveman" in user else "keep"

    assert facts.grade(ask) == 2
    # Each fact in its own <data> block; a reviewed one is never sent.
    assert asked == [f'<data name="fact">\n{CAVEMAN}\n</data>',
                     f'<data name="fact">\n{COFFEE}\n</data>']
    rows = {f["text"]: f for f in facts.review(NOW)["today"]}
    assert rows[CAVEMAN]["action"] == "archive"
    assert rows[CAVEMAN]["why"] == "likely junk: about a plugin mode, not the owner"
    assert (rows[COFFEE]["action"], rows[COFFEE]["why"]) == ("keep", "")
    # Graded once: the next run asks nothing.
    assert facts.grade(ask) == 0 and len(asked) == 2


@pytest.mark.parametrize(("answer", "junk", "why"), [
    ("junk: a test message", True, "a test message"),
    ("**JUNK**:   says   nothing ", True, "says nothing"),
    ("junk", True, "no reason given"),
    ("keep", False, None),
    ("I am not sure, junk maybe", False, None),
    ("", False, None),
])
def test_an_unclear_answer_keeps_the_fact(store, answer, junk, why):
    put(store, fact(COFFEE))
    facts.grade(lambda system, user: answer)
    got = facts.review(NOW)["today"][0]
    assert got["action"] == ("archive" if junk else "keep")
    assert got["why"] == (f"likely junk: {why}" if junk else "")


def test_a_failed_call_keeps_the_grades_before_it(store):
    put(store, fact(CAVEMAN), fact(COFFEE))

    def ask(system, user):
        if COFFEE in user:
            raise TimeoutError
        return "junk: plugin"

    with pytest.raises(TimeoutError):
        facts.grade(ask)
    assert facts.grade(lambda system, user: "keep") == 1  # only the coffee fact is left


def test_archive_moves_the_record_as_it_came_and_restore_returns_it(store):
    keep, move = fact("Keeps this one for good reasons"), fact("Moves this one out", extra=1)
    put(store, keep, move)
    assert facts.archive(["Moves this one out", "not there"]) == 1
    assert [json.loads(x) for x in store.read_text().splitlines()] == [keep]
    archived = json.loads(facts.archive_path().read_text())
    assert archived.pop("archived_at") > 0
    assert archived == move
    assert facts.review(NOW)["total"] == 1
    assert facts.restore(["Moves this one out"]) == 1
    assert [json.loads(x) for x in store.read_text().splitlines()] == [keep, move]
    assert facts.archive_path().read_text() == ""


def test_archive_waits_for_the_engines_lock_and_keeps_its_line(store):
    put(store, fact("Archive me please now"), fact("Stay put"))
    lock = store.with_name(store.name + ".lock")
    engine = open(lock, "a+b")
    fcntl.flock(engine.fileno(), fcntl.LOCK_EX)
    done = threading.Thread(target=facts.archive, args=(["Archive me please now"],))
    done.start()
    done.join(0.3)
    assert done.is_alive()  # blocked on the lock
    with store.open("a") as out:  # the engine appends while it holds the lock
        out.write(json.dumps(fact("Written by the engine meanwhile")) + "\n")
    fcntl.flock(engine.fileno(), fcntl.LOCK_UN)
    engine.close()
    done.join(5)
    assert not done.is_alive()
    left = [json.loads(x)["text"] for x in store.read_text().splitlines()]
    assert left == ["Stay put", "Written by the engine meanwhile"]


def test_old_unreviewed_facts_form_a_backlog_until_the_owner_acts_on_them(store):
    put(store, fact("Old fact about the dentist tomorrow", YESTERDAY - 100),
        fact("Old fact the owner wants to keep around", YESTERDAY),
        fact("Prefers dark roast coffee in the morning hours"))
    got = facts.review(NOW)
    assert [f["text"] for f in got["backlog"]] == [
        "Old fact about the dentist tomorrow", "Old fact the owner wants to keep around"]
    assert got["backlog_total"] == 2
    assert [f["action"] for f in got["backlog"]] == ["archive", "keep"]
    seen = [f["text"] for f in got["backlog"]] + [got["today"][0]["text"]]
    assert facts.archive(["Old fact about the dentist tomorrow"]) == 1
    facts.mark_reviewed(seen)
    after = facts.review(NOW)
    assert after["backlog"] == [] and after["backlog_total"] == 0
    assert [f["text"] for f in after["today"]] == ["Prefers dark roast coffee in the morning hours"]
    assert [json.loads(x)["text"] for x in facts.archive_path().read_text().splitlines()] == [
        "Old fact about the dentist tomorrow"]
    assert "Old fact the owner wants to keep around" in store.read_text()


def test_the_backlog_is_one_page_and_reports_the_rest(store):
    put(store, *[fact(f"Distinct old fact number {i} about topic{i}", YESTERDAY + i)
                 for i in range(facts.BACKLOG_PAGE + 5)])
    got = facts.review(NOW)
    assert len(got["backlog"]) == facts.BACKLOG_PAGE
    assert got["backlog_total"] == facts.BACKLOG_PAGE + 5


def test_a_restored_fact_stays_reviewed_and_the_state_sits_beside_the_store(store):
    put(store, fact("Old fact moved out and back again", YESTERDAY))
    facts.archive(["Old fact moved out and back again"])
    facts.restore(["Old fact moved out and back again"])
    assert facts.review(NOW)["backlog"] == []
    assert store.with_name("memory_facts.reviewed.json").exists()
    assert "Old fact" not in store.with_name("memory_facts.reviewed.json").read_text()


def test_a_fact_with_a_text_or_garbage_time_still_reviews(store):
    put(store, fact("Prefers dark roast coffee in the morning hours", str(MORNING)),
        fact("Keeps the garden notes in a paper notebook", "yesterday"))
    got = facts.review(NOW)
    assert [f["text"] for f in got["today"]] == ["Prefers dark roast coffee in the morning hours"]
    assert got["total"] == 2


def boxes(tmp_path, monkeypatch):
    """Two boxes' stores; `on(name)` points the module at one of them."""
    def on(name):
        (tmp_path / name).mkdir(exist_ok=True)
        monkeypatch.setenv("PRONIS_FACTS_PATH", str(tmp_path / name / "memory_facts.jsonl"))
        return facts.path()
    return on


def texts(file):
    return [json.loads(x)["text"] for x in file.read_text().splitlines()] if file.exists() else []


def test_an_archive_on_one_box_crosses_with_its_time_and_marks_it_reviewed(tmp_path, monkeypatch):
    on = boxes(tmp_path, monkeypatch)
    for name in ("server", "laptop"):
        put(on(name), fact("caveman mode noise", YESTERDAY), fact("Lives in Brussels", YESTERDAY))
    on("server")
    monkeypatch.setattr(facts.time, "time", lambda: NOW)
    facts.archive(["caveman mode noise"])
    facts.mark_reviewed(["caveman mode noise", "Lives in Brussels"])
    sent = facts.decisions()
    store = on("laptop")
    assert facts.review(NOW)["backlog_total"] == 2
    assert facts.merge(sent) == {"reviewed": 2, "archived": 1, "restored": 0}
    assert texts(store) == ["Lives in Brussels"]
    assert json.loads(facts.archive_path().read_text())["archived_at"] == NOW
    assert facts.review(NOW)["backlog_total"] == 0
    assert facts.merge(sent) == {"reviewed": 0, "archived": 0, "restored": 0}


def test_the_later_call_wins_on_both_boxes(tmp_path, monkeypatch):
    on = boxes(tmp_path, monkeypatch)
    for name in ("server", "laptop"):
        put(on(name), fact("Keeps bees on the roof", YESTERDAY))
    clock = iter([NOW, NOW + 60])
    monkeypatch.setattr(facts.time, "time", lambda: next(clock))
    on("server")
    facts.archive(["Keeps bees on the roof"])
    from_server = facts.decisions()
    laptop = on("laptop")
    facts.merge(from_server)
    assert texts(laptop) == []
    facts.restore(["Keeps bees on the roof"])  # the owner changes their mind here, later
    from_laptop = facts.decisions()
    # The server's stale archive comes round again and must not undo the restore.
    assert facts.merge(from_server)["archived"] == 0
    assert texts(laptop) == ["Keeps bees on the roof"]
    server = on("server")
    assert facts.merge(from_laptop)["restored"] == 1
    assert texts(server) == ["Keeps bees on the roof"]
    assert facts.merge(facts.decisions()) == {"reviewed": 0, "archived": 0, "restored": 0}


@pytest.mark.parametrize("bad", [
    [], {"reviewed": ["x"], "archived": {}, "restored": {}},
    {"reviewed": [], "archived": {"0123456789abcdef": "soon"}, "restored": {}},
    {"reviewed": [], "archived": {"0123456789abcdef": True}, "restored": {}},
    {"reviewed": [], "archived": {}},
])
def test_a_malformed_decisions_file_is_refused_and_changes_nothing(store, bad):
    put(store, fact("Stays where it is", YESTERDAY))
    before = store.read_text()
    with pytest.raises(ValueError):
        facts.merge(bad)
    assert store.read_text() == before and not facts.reviewed_path().exists()


def test_an_edit_keeps_a_fact_that_holds_a_unicode_line_break(store):
    store.write_text(json.dumps(fact("one two"), ensure_ascii=False) + "\n", encoding="utf-8")
    before = facts.read()
    assert before == "one two\n"
    facts.write(before + "Prefers tea\n", before)
    assert [json.loads(ln)["text"] for ln in store.read_text(encoding="utf-8").split("\n") if ln] == [
        "one two", "Prefers tea"]
