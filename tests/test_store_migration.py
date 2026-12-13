"""window.pronisStore moves a saved `hai.<x>` key to `pronis.<x>` on first read."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

CHECK = Path(__file__).parent / "support" / "store_check.mjs"


@pytest.fixture(scope="module")
def result():
    node = shutil.which("node")
    assert node, "node is required (the avatar and cockpit gates use it too)"
    done = subprocess.run([node, str(CHECK)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_old_key_is_returned_moved_and_removed(result):
    assert result["old_only"] == {"got": "dusk", "now": {"pronis.phase": "dusk"}}


def test_dotted_suffix_moves_too(result):
    assert result["dotted"] == {"got": "t1", "now": {"pronis.terminal.tab": "t1"}}


def test_new_key_wins_and_old_is_dropped(result):
    assert result["both"] == {"got": "dawn", "now": {"pronis.phase": "dawn"}}


def test_neither_key_reads_null_and_writes_nothing(result):
    assert result["neither"] == {"got": None, "now": {}}


def test_writers_write_only_the_new_key(result):
    assert result["write"] == {"pronis.layout": "{}"}


def test_blocked_storage_never_throws(result):
    assert result["blocked"] == {"got": None, "set": False}


def test_removing_the_new_key_also_removes_a_saved_old_one(result):
    assert result["removed"] == {"got": None, "now": {}}
