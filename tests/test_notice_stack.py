"""An Activity row counts every notice it stands for, the same text sent again included."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

CHECK = Path(__file__).parent / "support" / "notice_stack_check.mjs"


@pytest.fixture(scope="module")
def result():
    node = shutil.which("node")
    assert node, "node is required (the avatar and cockpit gates use it too)"
    done = subprocess.run([node, str(CHECK)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_five_identical_reports_read_times_five(result):
    row = result["same_text"]
    assert row["count"] == 5
    assert row["bodies"] == ["A friend sent a chat as a problem report. It is kept for up to 72 hours."]
    assert row["keys"] == [1, 2, 3, 4, 5]


def test_a_repeated_message_counts_but_shows_once(result):
    assert result["messenger"] == {"bodies": ["Lea: there?", "Lea: hi"], "keys": [1, 2, 3], "count": 3}


def test_an_update_under_its_ref_replaces_and_is_not_counted(result):
    assert result["ref_update"] == {"bodies": ["run done"], "keys": [1, 2], "count": 1}
