"""mork.flags must end on every truncated .msf, and still read a whole one."""

import subprocess
import sys
from pathlib import Path

from pronis_surface import mork

MSF = (
    "// <!-- <mdb:mork:z v=\"1.4\"/> -->\n"
    "< <(a=c)> (80=message-id)(81=flags)(82=ns:msg:db:row:scope:msgs:all) >\n"
    "<(4E6=abc@host)(4E7=1)>\n"
    "{1:^82 {(k^82:c)(s=9)}\n"
    "[-5A:^82(^80^4E6)(^81=1)(^81^4E7)]\n"
    "[5B(^80=def@host)(^81=9)]}\n"
)


def test_whole_file_is_read(tmp_path: Path) -> None:
    p = tmp_path / "INBOX.msf"
    p.write_text(MSF)
    assert mork.flags(p) == {"abc@host": 1, "def@host": 9}


def test_every_truncation_ends(tmp_path: Path) -> None:
    # One child runs every prefix: a loop that never ends fails by timeout.
    code = (
        "import sys, pathlib\n"
        "from pronis_surface import mork\n"
        "text = pathlib.Path(sys.argv[1]).read_text()\n"
        "p = pathlib.Path(sys.argv[2])\n"
        "for k in range(len(text) + 1):\n"
        "    p.write_text(text[:k]); mork.flags(p)\n"
    )
    src = tmp_path / "whole.msf"
    src.write_text(MSF)
    done = subprocess.run(
        [sys.executable, "-c", code, str(src), str(tmp_path / "cut.msf")],
        timeout=30, capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr
