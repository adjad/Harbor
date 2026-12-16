"""The per-part lists of the Linux build (scripts/linux_part_lists.py), over tmp_path."""
from __future__ import annotations

import pytest

from scripts import linux_part_lists


def write(root, part, name, text):
    folder = root / "tests" / "linux" / part
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8")


def test_every_parts_file_is_read(tmp_path):
    write(tmp_path, "mail", "sockets.txt", "# a fake server on 127.0.0.1\ntests/test_invented_a.py\n\n")
    write(tmp_path, "voice", "sockets.txt", "tests/test_invented_b.py  # a real pipe\n")
    assert linux_part_lists.sockets(tmp_path) == {"tests/test_invented_a.py", "tests/test_invented_b.py"}
    write(tmp_path, "mail", "threads.txt", "harbor-invented: reads a file: never writes one\n")
    write(tmp_path, "voice", "threads.txt", "voice-invented: ends with its process\n")
    assert linux_part_lists.reasons("threads.txt", tmp_path) == {
        "harbor-invented": "reads a file: never writes one", "voice-invented": "ends with its process"}
    assert linux_part_lists.reasons("timers.txt", tmp_path) == {}


@pytest.mark.parametrize("line", ["harbor-invented", "harbor-invented:", ": no name"])
def test_a_thread_without_a_reason_is_refused(tmp_path, line):
    write(tmp_path, "mail", "threads.txt", line + "\n")
    with pytest.raises(ValueError, match="needs a name, a colon and the reason"):
        linux_part_lists.reasons("threads.txt", tmp_path)


def test_two_parts_cannot_give_one_thread_two_reasons(tmp_path):
    write(tmp_path, "mail", "threads.txt", "keyring-invented: asks for its state\n")
    write(tmp_path, "voice", "threads.txt", "keyring-invented: asks for its state\n")
    assert linux_part_lists.reasons("threads.txt", tmp_path) == {"keyring-invented": "asks for its state"}
    write(tmp_path, "voice", "threads.txt", "keyring-invented: something else\n")
    with pytest.raises(ValueError, match="another reason"):
        linux_part_lists.reasons("threads.txt", tmp_path)
