from datetime import datetime

import pytest

from hai_surface import stages

NOW = datetime(2026, 10, 7, 8, 0).astimezone()


def test_each_stage_is_asked_alone_then_the_notes_together():
    source = {"mail": "Ana | contract", "calendar": "09:00-09:15: Standup", "tasks": ""}
    calls = []

    def ask(system, user):
        calls.append((system, user))
        return f"note {len(calls)}"

    pipeline = stages.Pipeline(final="Bring them together.", stages=(
        stages.Stage("mail", lambda now: source["mail"], "Which mail matters?"),
        stages.Stage("tasks", lambda now: source["tasks"], "Which tasks matter?"),
        stages.Stage("calendar", lambda now: source["calendar"]),
    ))
    text, kept = stages.run(pipeline, NOW, ask)
    # Tasks had nothing to read, the calendar passes through, the mail gets one call.
    assert [c[0] for c in calls] == ["Which mail matters?" + stages.DATA_RULE,
                                     "Bring them together." + stages.DATA_RULE]
    assert calls[0][1] == '<data name="mail">\nAna | contract\n</data>'
    assert calls[1][1] == ('<data name="mail">\nnote 1\n</data>\n\n'
                           '<data name="calendar">\n09:00-09:15: Standup\n</data>')
    assert text == "note 2" and set(kept) == {"mail", "calendar"}  # tasks never ran
    # Again with the same material: only the final call runs.
    stages.run(pipeline, NOW, ask, kept)
    assert len(calls) == 3 and calls[2][0].startswith("Bring")
    # New mail re-asks that stage alone.
    source["mail"] = "Bob | invoice"
    stages.run(pipeline, NOW, ask, kept)
    assert [c[0][:5] for c in calls[3:]] == ["Which", "Bring"]


def test_a_failure_keeps_the_notes_that_landed_before_it():
    def ask(system, user):
        if system.startswith("second"):
            raise OSError("refused")
        return "first note"

    pipeline = stages.Pipeline(final="end", stages=(
        stages.Stage("one", lambda now: "a", "first"),
        stages.Stage("two", lambda now: "b", "second"),
    ))
    kept = {}
    with pytest.raises(OSError):
        stages.run(pipeline, NOW, ask, kept)
    assert kept["one"]["text"] == "first note" and "two" not in kept


def test_nothing_to_read_asks_nothing():
    pipeline = stages.Pipeline(final="end", stages=(stages.Stage("one", lambda now: " "),))
    assert stages.run(pipeline, NOW, lambda s, u: pytest.fail("asked")) == ("", {})
