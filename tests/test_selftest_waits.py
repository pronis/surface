"""The page check's `until` skips None as "not answered yet", so a wait for None always runs its full limit."""
import ast
from pathlib import Path

COCKPIT = Path(__file__).resolve().parent.parent / "cockpit"


def waits_for_none(source: str) -> tuple[int, list[int]]:
    """How many `until` calls the source has, and the lines of those whose test is `value is None`."""
    calls = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call) and len(n.args) > 1
             and getattr(n.func, "id", getattr(n.func, "attr", "")) == "until"]
    return len(calls), [c.lineno for c in calls if isinstance(want := c.args[1], ast.Lambda)
                        and isinstance(test := want.body, ast.Compare) and isinstance(test.left, ast.Name)
                        and test.left.id == want.args.args[0].arg and isinstance(test.ops[0], (ast.Is, ast.Eq))
                        and getattr(test.comparators[0], "value", 0) is None]


def test_no_page_check_waits_for_none_with_until():
    assert waits_for_none("until(f, lambda c: c is None, 5)\nst.until(f, lambda v: v['a'] is None)") == (2, [1])
    seen = 0
    for file in COCKPIT.glob("selftest*.py"):
        count, wrong = waits_for_none(file.read_text())
        seen += count
        assert not wrong, f"{file.name} lines {wrong}: use until_none, until sits out its whole limit"
    assert seen > 100
