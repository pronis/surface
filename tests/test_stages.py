from datetime import datetime

import pytest

from pronis_surface import stages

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


def test_a_stage_gathered_as_parts_asks_once_per_part():
    parts = {"Money": "- [ ] invoice Ana", "Empty": " ", "Home": "- [ ] fix the tap"}
    calls = []

    def ask(system, user):
        calls.append(user)
        return f"note {len(calls)}"

    pipeline = stages.Pipeline(final="end", stages=(
        stages.Stage("sections", lambda now: parts, "Which tasks?"),))
    _, kept = stages.run(pipeline, NOW, ask)
    assert calls[:2] == ['<data name="sections:Money">\n- [ ] invoice Ana\n</data>',
                         '<data name="sections:Home">\n- [ ] fix the tap\n</data>']
    assert calls[2] == ('<data name="sections:Money">\nnote 1\n</data>\n\n'
                        '<data name="sections:Home">\nnote 2\n</data>')
    # One part changed: only it and the final call run again.
    parts["Home"] = "- [ ] call the plumber"
    stages.run(pipeline, NOW, ask, kept)
    assert len(calls) == 5 and "plumber" in calls[3]


def test_parts_asked_under_one_label_share_their_opening():
    """A stage whose parts share most of their text (the same chat, a different point)
    labels each call alike, so the server reuses the prompt it already holds; the final
    call still names each note by its part."""
    calls = []
    pipeline = stages.Pipeline(final="end", stages=(
        stages.Stage("point", lambda now: {"a": "chat\na", "b": "chat\nb"}, "Read it.",
                     label="point"),))
    stages.run(pipeline, NOW, lambda s, u: calls.append(u) or "n")
    assert calls[:2] == ['<data name="point">\nchat\na\n</data>',
                         '<data name="point">\nchat\nb\n</data>']
    assert '<data name="point:a">' in calls[2] and '<data name="point:b">' in calls[2]


def test_a_label_cannot_close_its_own_tag():
    assert stages.data('a"> <x', "t") == '<data name="a\') (x">\nt\n</data>'
