import subprocess
import sys

import pytest

from agent_core.core.registry import provider
from agent_core.stores.file import FileStore


def test_the_file_store_is_found_by_name():   # SS-4
    assert provider("store", "file") is FileStore


def test_a_saved_session_loads_as_it_was_saved(tmp_path):   # SS-3
    store = FileStore(tmp_path)
    saved = {"facts": {"a": [1, 2]}, "transcript": [{"user": "hi"}], "status": "open"}
    store.save("session-1", saved)
    loaded = store.load("session-1")
    assert loaded == saved
    loaded["facts"]["a"].append(3)
    assert saved["facts"]["a"] == [1, 2] and store.load("session-1") == saved
    assert (tmp_path / "session-1" / "session.json").is_file()


def test_a_session_never_saved_loads_as_none(tmp_path):
    assert FileStore(tmp_path).load("session-unknown") is None


def test_a_save_that_cannot_be_serialised_leaves_the_last_saved_state(tmp_path):
    store = FileStore(tmp_path)
    store.save("s", {"facts": {"a": 1}})
    with pytest.raises(TypeError):
        store.save("s", {"facts": {"a": object()}})
    assert store.load("s") == {"facts": {"a": 1}}   # the file is replaced only by a whole new one


def test_append_returns_each_message_index_and_messages_reads_from_a_start(tmp_path):   # RT-2
    store = FileStore(tmp_path)
    assert [store.append("s", text) for text in ("a", "b", "c")] == [0, 1, 2]
    assert store.messages("s", 1) == ["b", "c"]
    assert FileStore(tmp_path).messages("s", 0) == ["a", "b", "c"]   # durable: another store, as after a restart


def test_a_session_with_no_inbox_has_no_messages(tmp_path):
    assert FileStore(tmp_path).messages("s", 0) == []


def test_a_last_line_cut_off_by_a_crash_is_not_a_message(tmp_path):
    store = FileStore(tmp_path)
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "inbox.jsonl").write_text('{"text": "a"}\n{"text": "b')   # a crash mid-append: never acknowledged
    assert store.messages("s", 0) == ["a"]
    assert store.append("s", "c") == 1
    assert store.messages("s", 0) == ["a", "c"]


def test_a_last_line_whole_but_not_ended_is_not_a_message(tmp_path):   # final review 6: cut just before its newline
    store = FileStore(tmp_path)
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "inbox.jsonl").write_text('{"text": "a"}\n{"text": "b"}')
    assert store.messages("s", 0) == ["a"]
    assert store.append("s", "c") == 1
    assert store.messages("s", 0) == ["a", "c"]


def test_sessions_lists_the_ids_with_a_saved_state(tmp_path):
    store = FileStore(tmp_path)
    store.save("session-b", {})
    store.save("session-a", {})
    (tmp_path / "run-x").mkdir()   # a sequence's run directory, no session in it
    store.append("session-c", "hi")   # an inbox with no state yet
    assert store.sessions() == ["session-a", "session-b"]
    assert FileStore(tmp_path / "none").sessions() == []


HOLD = """
import fcntl, sys
f = open(sys.argv[1], "a")
fcntl.flock(f, fcntl.LOCK_EX)
print("held", flush=True)
sys.stdin.read()
"""


def test_a_claim_held_by_another_process_is_refused(tmp_path):   # R1
    store = FileStore(tmp_path)
    store.save("s", {})
    other = subprocess.Popen([sys.executable, "-c", HOLD, str(tmp_path / "s" / "claim.lock")],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert other.stdout.readline() == "held\n"
        assert store.claim("s") is False
    finally:
        other.stdin.close()
        other.wait(timeout=10)
    assert store.claim("s") is True
    assert store.claim("s") is True   # already held by this process
    store.release("s")
    other = subprocess.Popen([sys.executable, "-c", HOLD, str(tmp_path / "s" / "claim.lock")],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert other.stdout.readline() == "held\n"   # released: another process can take it
    finally:
        other.stdin.close()
        other.wait(timeout=10)
