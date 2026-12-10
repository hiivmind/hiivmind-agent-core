"""Sessions driven by messages (runtime design §3.3): each message is put in the session's inbox, and a task per busy
session runs it, resting when no message comes."""

import asyncio
import json
import sys
import threading
import time
from pathlib import Path

import pytest

CONFORMANCE = Path(__file__).resolve().parents[1] / "conformance"
sys.path.insert(0, str(CONFORMANCE))
import script_model  # noqa: E402, F401  (registers the `script` model provider)

import agent_core  # noqa: E402
from agent_core.contracts.errors import RunCannotStart  # noqa: E402
from agent_core.core.session import new_state  # noqa: E402
from agent_core.stores.file import FileStore  # noqa: E402

ASK = [["ask", {"question": "Which colour?"}]]
EXIT_COLOUR = [["exit", {"outcome": "done", "outputs": {"colour": "red"}}]]
EXIT_NOTE = [["exit", {"outcome": "done", "outputs": {"note": "n"}}]]
LOOKUP = [[["lookup_revision", {}]], [["exit", {"outcome": "done", "outputs": {}}]]]


def enter(node, inputs=None):
    return [["enter", {"node": node, "inputs": inputs or {}}]]


@pytest.fixture
async def opened(tmp_path):
    """`opened(scripts, idle=5)`: a harness on the conformance instance, the scripted backend, runs in the test's own
    directory; no person is given, as a front end gives none."""
    harnesses = []

    def make(scripts, idle=5.0):
        directory = tmp_path / f"scripts-{len(harnesses)}"
        directory.mkdir()
        for node, steps in scripts.items():
            (directory / f"{node}.json").write_text(json.dumps(steps))
        harness = agent_core.open(CONFORMANCE / "instance" / "instance.yaml", backend="scripted", runs=tmp_path / "runs",
                                  params={"SCRIPTS": str(directory)}, idle=idle)
        harnesses.append(harness)
        return harness

    yield make
    for harness in harnesses:
        await harness.close()


async def until(check, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.01)


def said(h, session_id):
    return [e["user"] for e in h.sessions.read(session_id)[0] if "user" in e]


def status(h, session_id):
    return h.sessions.read(session_id)[1]


async def test_two_messages_sent_at_once_are_handled_in_order(opened):   # E4, RT-3
    h = opened({"@routing": [enter("record")], "record": [EXIT_NOTE]})   # each routing run plays its script from the start
    session_id = h.sessions.open()
    assert [h.sessions.send(session_id, "one"), h.sessions.send(session_id, "two")] == [0, 1]
    await until(lambda: status(h, session_id) == "listening" and len(h.sessions.read(session_id)[0]) == 4)
    result = await h.sessions.settle(session_id)
    assert h.sessions.read(session_id)[0] == [
        {"user": "one"}, {"node": "record", "inputs": {}, "outcome": "done"},
        {"user": "two"}, {"node": "record", "inputs": {}, "outcome": "done"},
    ]
    assert (result.state, result.facts) == ("waiting", {"note": "n"})


async def test_an_answer_to_a_rested_question_starts_a_task_that_resumes_the_session(opened):   # E7, PAUSE-2
    h = opened({"ask": [ASK, EXIT_COLOUR]}, idle=0.05)
    session_id = h.sessions.open("ask")
    await until(lambda: status(h, session_id) == "resting")
    assert [e["agent"] for e in h.sessions.read(session_id)[0]] == ["Which colour?"]
    assert h.sessions.send(session_id, "red") == 0
    result = await h.sessions.settle(session_id)
    assert result.facts == {"colour": "red"}
    entries = h.sessions.read(session_id)[0]
    assert [e for e in entries if "question" in e] == [
        {"agent": "Which colour?", "question": {"node": "ask", "number": 1, "inputs": {}}},
    ]
    assert said(h, session_id) == ["red"]


async def test_a_message_while_the_session_rests_is_not_stranded(opened, monkeypatch):   # Review Focus 3
    from agent_core.core.inbox import InboxPerson

    h = opened({"@routing": [enter("record")], "record": [EXIT_NOTE]}, idle=0.05)
    hear, late = InboxPerson.hear, []

    async def hear_then_one_arrives(self):
        reply = await hear(self)
        if reply is None and not late:   # the idle wait is over and the task has not ended: a message comes now
            late.append(h.sessions.send(session_id, "late"))
        return reply

    monkeypatch.setattr(InboxPerson, "hear", hear_then_one_arrives)
    session_id = h.sessions.open()
    await until(lambda: late and status(h, session_id) == "resting")
    assert said(h, session_id) == ["late"]
    assert h.sessions.read(session_id)[0][-1] == {"node": "record", "inputs": {}, "outcome": "done"}


async def test_messages_sent_while_listening_are_each_handled_once(opened):   # one task per session
    h = opened({"@routing": [enter("record")], "record": [EXIT_NOTE]})
    session_id = h.sessions.open()
    await until(lambda: status(h, session_id) == "listening")
    h.sessions.send(session_id, "a")
    h.sessions.send(session_id, "b")
    await h.sessions.settle(session_id)
    entries = h.sessions.read(session_id)[0]
    assert said(h, session_id) == ["a", "b"]
    assert [e["node"] for e in entries if "node" in e] == ["record", "record"]


async def test_a_session_sent_a_message_is_no_longer_listening(opened):   # a front end prompts only while it waits
    h = opened({})
    session_id = h.sessions.open()
    await until(lambda: status(h, session_id) == "listening")
    h.sessions.send(session_id, "hello")
    assert status(h, session_id) == "working"


async def test_two_sessions_run_at_once(opened):   # RT-3
    h = opened({"@routing": [enter("lookup", {"name": "alpha"})], "lookup": LOOKUP, "ask": [ASK, EXIT_COLOUR]})
    release = threading.Event()

    def held(state, name: str | None = None) -> dict:
        """Look up the revision of a name: held until the test lets it go."""
        release.wait(10)
        state["revision"] = "r1"
        return {"name": state["name"], "revision": "r1"}

    h.tools.register(held, "lookup_revision")
    a = h.sessions.open()
    h.sessions.send(a, "look up alpha")
    try:
        b = h.sessions.open("ask")
        await until(lambda: status(h, b) == "listening")
        h.sessions.send(b, "red")
        await until(lambda: any(e.get("node") == "ask" for e in h.sessions.read(b)[0]))
        assert status(h, a) == "working"   # still held in its tool
    finally:
        release.set()
    assert (await h.sessions.settle(a)).facts == {"revision": "r1"}
    assert (await h.sessions.settle(b)).facts == {"colour": "red"}


async def test_send_refuses_an_unknown_or_ended_session_and_appends_nothing(opened, tmp_path):
    h = opened({})
    with pytest.raises(RunCannotStart) as refused:
        h.sessions.send("session-unknown", "hi")
    assert str(refused.value) == "no session session-unknown"
    store = FileStore(tmp_path / "runs")
    assert store.sessions() == [] and store.messages("session-unknown", 0) == []
    ended = new_state()
    ended["status"] = "ended"
    store.save("session-ended", ended)
    with pytest.raises(RunCannotStart) as refused:
        h.sessions.send("session-ended", "hi")
    assert str(refused.value) == "session session-ended has ended"
    assert store.messages("session-ended", 0) == [] and status(h, "session-ended") == "ended"
    with pytest.raises(RunCannotStart, match="no session session-unknown"):
        h.sessions.read("session-unknown")


async def test_read_reports_listening_then_resting_after_the_idle_time(opened):
    h = opened({}, idle=0.2)
    session_id = h.sessions.open()
    await until(lambda: status(h, session_id) == "listening")
    await until(lambda: status(h, session_id) == "resting")
    assert FileStore(h.runs).load(session_id)["busy"] is False


async def test_settle_lets_every_session_rest_without_waiting_out_the_idle_time(opened):
    h = opened({}, idle=300)
    first, second = h.sessions.open(), h.sessions.open()
    await until(lambda: status(h, first) == status(h, second) == "listening")
    assert await asyncio.wait_for(h.sessions.settle(), 5) is None
    assert status(h, first) == status(h, second) == "resting"


# --- recovery when a process starts (runtime design §3.3, Q1) ------------------------------------------------------

SESSION = "session-20261211T000000Z-0ec0e7"


def saved(runs, **changes):
    state = new_state()
    state.update(changes)
    FileStore(runs).save(SESSION, state)
    return state


async def test_a_busy_session_with_a_node_in_flight_is_carried_on(opened, tmp_path):   # E3
    thread = f"{SESSION}/1"
    saved(tmp_path / "runs", busy=True, transcript=[{"user": "record it"}], node=thread, started=1,
          units={thread: {"node": "record", "inputs": {}, "backend": "scripted"}})
    h = opened({"record": [EXIT_NOTE]})
    assert h.sessions.recover() == [SESSION]
    result = await h.sessions.settle(SESSION)
    assert result.facts == {"note": "n"}
    assert h.sessions.read(SESSION)[0][-1] == {"node": "record", "inputs": {}, "outcome": "done"}
    assert FileStore(tmp_path / "runs").load(SESSION)["busy"] is False


async def test_a_resting_session_with_an_unread_message_is_resumed(opened, tmp_path):   # RT-2
    saved(tmp_path / "runs")
    FileStore(tmp_path / "runs").append(SESSION, "record it")   # acknowledged, and the process stopped before it was read
    h = opened({"@routing": [enter("record")], "record": [EXIT_NOTE]})
    assert h.sessions.recover() == [SESSION]
    await h.sessions.settle(SESSION)
    assert said(h, SESSION) == ["record it"]


HOLD = """
import fcntl, sys
f = open(sys.argv[1], "a")
fcntl.flock(f, fcntl.LOCK_EX)
print("held", flush=True)
sys.stdin.read()
"""


async def test_a_session_claimed_by_another_process_is_left_alone(opened, tmp_path):   # Review Focus 1, R1
    import subprocess

    saved(tmp_path / "runs", busy=True, transcript=[{"user": "record it"}])
    other = subprocess.Popen([sys.executable, "-c", HOLD, str(tmp_path / "runs" / SESSION / "claim.lock")],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert other.stdout.readline() == "held\n"
        h = opened({})
        assert h.sessions.recover() == []
        with pytest.raises(RunCannotStart) as refused:
            h.sessions.send(SESSION, "hello")
        assert str(refused.value) == f"session {SESSION} is open in another process"
        assert FileStore(tmp_path / "runs").messages(SESSION, 0) == []
    finally:
        other.stdin.close()
        other.wait(timeout=10)


async def test_an_ended_or_resting_session_is_not_recovered(opened, tmp_path):
    saved(tmp_path / "runs", status="ended", busy=True)
    FileStore(tmp_path / "runs").save("session-resting", new_state())
    h = opened({})
    assert h.sessions.recover() == []
    assert status(h, SESSION) == "ended" and status(h, "session-resting") == "resting"
