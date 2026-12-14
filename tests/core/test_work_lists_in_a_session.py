"""A node's todo list in a session (WL-9): each change is a `todo` transcript entry, which hand-over and replay look past.
LangGraph, with the conformance script model."""

import asyncio
import json
import shutil
import sys
import time
from pathlib import Path

import pytest

CONFORMANCE = Path(__file__).resolve().parents[1] / "conformance"
sys.path.insert(0, str(CONFORMANCE))
import script_model  # noqa: E402, F401  (registers the `script` model provider)

import agent_core  # noqa: E402
from agent_core.contracts.context import transcript_handover  # noqa: E402
from agent_core.contracts.events import ModelRequested, NodeStarted, ToolReturned  # noqa: E402
from agent_core.contracts.values import Message  # noqa: E402
from agent_core.core.session import new_state  # noqa: E402
from agent_core.stores.file import FileStore  # noqa: E402

SESSION = "session-20261214T000000Z-0b58f1"
THREAD = f"{SESSION}/1"
SET = {"op": "set", "items": [{"id": "a", "content": "A"}]}
ITEM = {"id": "a", "content": "A", "status": "pending"}
EXIT_NOTE = [["exit", {"outcome": "done", "outputs": {"note": "n"}}]]
ASK = [["ask", {"question": "Which colour?"}]]
EXIT_COLOUR = [["exit", {"outcome": "done", "outputs": {"colour": "red"}}]]


def entry(node, op):
    counts = {"pending": 1, "in_progress": 0, "done": 0, "failed": 0, "skipped": 0}
    return {"todo": {"list": "todo", "node": node, "counts": counts, "changed": [ITEM], "items": [ITEM], "op": op}}


@pytest.fixture
def instance(tmp_path):
    """The conformance instance with `record` and `ask` opted in to a todo list."""
    root = tmp_path / "instance"
    shutil.copytree(CONFORMANCE / "instance", root, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("record", "ask"):
        node = root / "nodes" / f"{name}.md"
        node.write_text(node.read_text().replace("allowed-tools: []\n", "allowed-tools: []\ntodo: true\n", 1))
    return root


@pytest.fixture
async def opened(tmp_path, instance):
    harnesses = []
    empty = tmp_path / "no-scripts"
    empty.mkdir(exist_ok=True)

    def make(scripts, idle=0.05):
        directory = tmp_path / f"scripts-{len(harnesses)}"
        directory.mkdir()
        for node, steps in scripts.items():
            (directory / f"{node}.json").write_text(json.dumps(steps))
        settings = {"SCRIPTS": str(empty), "MODEL": f"script:{directory}", "MAX_RETRIES": "0"}
        harness = agent_core.open(instance / "instance.yaml", backend="langgraph", runs=tmp_path / "runs", params=settings, idle=idle)
        harnesses.append(harness)
        return harness

    yield make
    for harness in harnesses:
        await harness.close()


async def until(check, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.01)


def saved(tmp_path, **changes):
    state = new_state()
    state.update(changes)
    FileStore(tmp_path / "runs").save(SESSION, state)


def stored(tmp_path):
    return FileStore(tmp_path / "runs").load(SESSION)


async def test_a_todo_change_adds_one_transcript_entry_the_handover_leaves_out(opened):
    h = opened({"@routing": [[["enter", {"node": "record", "inputs": {}}]]], "record": [[["todo", SET]], EXIT_NOTE]})
    session_id = h.sessions.open()
    h.sessions.send(session_id, "record it")
    await until(lambda: h.sessions.read(session_id)[1] == "resting")
    transcript = h.sessions.read(session_id)[0]
    [todo] = [e["todo"] for e in transcript if "todo" in e]
    assert (todo["node"], todo["list"], todo["items"], todo["op"].rsplit("/", 1)[1]) == ("record", "todo", [ITEM], "record-1-0")
    handed = transcript_handover(transcript)
    assert len(handed) == len(transcript) - 1 and not any("A" == m.text or "todo" in m.text for m in handed)


async def test_replay_looks_past_a_todo_entry(opened, tmp_path):   # Review Focus 1
    question = {"node": "ask", "number": 1, "inputs": {}}
    told = [{"user": "ask me"}, {"agent": "Here is why."}, entry("ask", f"{THREAD}/ask-1-0"),
            {"agent": "Which colour?", "question": question}, {"user": "red"}]
    saved(tmp_path, busy=True, transcript=told, node=THREAD, started=1, read=2,
          units={THREAD: {"node": "ask", "inputs": {}, "backend": "langgraph"}})
    h = opened({"ask": [{"text": "Here is why.", "calls": [["todo", SET]]}, ASK, EXIT_COLOUR]})
    assert h.sessions.recover() == [SESSION]
    await h.sessions.settle()
    state = stored(tmp_path)
    asked = [e.text for e in h.events.record() if isinstance(e, ToolReturned) and e.call.name == "ask"]
    assert state["transcript"][:5] == told   # nothing told again, and the saved answer taken without a new message
    assert (asked, state["facts"], state["read"]) == (["red"], {"colour": "red"}, 2)


async def test_a_replayed_todo_call_adds_no_second_entry(opened, tmp_path):   # Review Focus 2
    saved(tmp_path, busy=True, transcript=[{"user": "record it"}, entry("record", f"{THREAD}/record-1-0")], node=THREAD,
          started=1, read=1, units={THREAD: {"node": "record", "inputs": {}, "backend": "langgraph"}})
    h = opened({"record": [[["todo", SET]], EXIT_NOTE]})   # the same call, its result never checkpointed, runs again
    assert h.sessions.recover() == [SESSION]
    await h.sessions.settle()
    transcript = stored(tmp_path)["transcript"]
    assert [e["todo"]["op"] for e in transcript if "todo" in e] == [f"{THREAD}/record-1-0"]
    assert transcript[-1] == {"node": "record", "inputs": {}, "outcome": "done"}


async def test_a_session_resumed_after_a_todo_entry_routes_the_turn_before_it(opened, tmp_path):
    saved(tmp_path, busy=True, transcript=[{"user": "record it"}, entry("record", f"{SESSION}/0/record-1-0")], read=1)
    h = opened({"@routing": [[["enter", {"node": "record", "inputs": {}}]]], "record": [EXIT_NOTE]})
    assert h.sessions.recover() == [SESSION]
    await h.sessions.settle()
    openings = []
    started = False
    for e in h.events.record():
        if isinstance(e, NodeStarted):
            started = e.node == "@routing"
        elif started and isinstance(e, ModelRequested):
            openings.append([p for p in e.parts if p.kind == "conversation"][0].messages[0])
            started = False
    assert openings == [Message("user", "record it")]


async def test_a_transcript_of_only_todo_entries_is_summarised_without_a_model_call():   # final review 4
    from agent_core.context.summary import SummaryStrategy
    from agent_core.contracts.context import HandoverRequest
    from agent_core.contracts.topology import NodeContract

    async def summarise(instructions, text):
        raise AssertionError("no model call for a conversation that is empty")

    request = HandoverRequest((entry("record", "t/1"),), {}, "record", {}, NodeContract("record", (), ("note",), ("done",)), summarise)
    assert await SummaryStrategy().build(request) == ()
