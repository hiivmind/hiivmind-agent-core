"""A provider's failure in a session (backlog 54, PF-2 to PF-5): the session's work stops where it is, the person is told
why, and the session rests until a message, which is only the go-ahead. LangGraph, with the conformance script model."""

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
from agent_core.contracts.events import ModelRequested  # noqa: E402
from agent_core.core.session import new_state  # noqa: E402
from agent_core.stores.file import FileStore  # noqa: E402

INSTANCE = CONFORMANCE / "instance"
REFUSED = "the provider refused: scripted refusal that will not pass"
PROMPT = "Send a message to try again."
SESSION = "session-20261213T000000Z-0b54f0"
EXIT_NOTE = [["exit", {"outcome": "done", "outputs": {"note": "n"}}]]
EXIT = [["exit", {"outcome": "done", "outputs": {}}]]
EXIT_TOTAL = [["exit", {"outcome": "done", "outputs": {"total": 1}}]]
ASK = [["ask", {"question": "Which colour?"}]]
EXIT_COLOUR = [["exit", {"outcome": "done", "outputs": {"colour": "red"}}]]
REFUSE = {"raise": "will not pass"}


def enter(name, inputs=None):
    return [["enter", {"node": name, "inputs": inputs or {}}]]


ROUTED_ONCE_REFUSED = {"@routing": [{"raise": "will not pass", "once": True}, enter("record")], "record": [EXIT_NOTE]}


@pytest.fixture
async def opened(tmp_path):
    """`opened(scripts, idle=0.05, person=None, instance=INSTANCE, **params)`: a harness on LangGraph with the script
    model, its runs in the test's own directory, the backend's retries off unless a test gives `MAX_RETRIES`."""
    harnesses = []
    empty = tmp_path / "no-scripts"
    empty.mkdir(exist_ok=True)

    def make(scripts, idle=0.05, person=None, instance=INSTANCE, **params):
        directory = tmp_path / f"scripts-{len(harnesses)}"
        directory.mkdir()
        for node, steps in scripts.items():
            (directory / f"{node}.json").write_text(json.dumps(steps))
        settings = {"SCRIPTS": str(empty), "MODEL": f"script:{directory}", "MAX_RETRIES": "0", **params}
        harness = agent_core.open(instance / "instance.yaml", backend="langgraph", runs=tmp_path / "runs", params=settings,
                                  idle=idle, person=person)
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


def status(h, session_id):
    return h.sessions.read(session_id)[1]


def transcript(h, session_id):
    return h.sessions.read(session_id)[0]


def stored(tmp_path, session_id=SESSION):
    return FileStore(tmp_path / "runs").load(session_id)


def saved(tmp_path, **changes):
    state = new_state()
    state.update(changes)
    FileStore(tmp_path / "runs").save(SESSION, state)
    return state


async def rested(h, message, session_id=None):
    """A new session sent `message`, once it rests: its id."""
    session_id = session_id or h.sessions.open()
    h.sessions.send(session_id, message)
    await until(lambda: status(h, session_id) == "resting")
    return session_id


# --- the stop (Task 2) -------------------------------------------------------------------------------------------------

async def test_a_refused_routing_run_tells_why_and_rests_not_busy(opened, tmp_path):   # E1, PF-3, PF-5
    h = opened(ROUTED_ONCE_REFUSED)
    session_id = await rested(h, "record it")
    assert transcript(h, session_id) == [{"user": "record it"}, {"agent": REFUSED}, {"agent": PROMPT}]
    state = stored(tmp_path, session_id)
    assert state["busy"] is False
    assert state["stopped"] == {"reason": REFUSED, "turn": 0, "go_ahead": False}
    result = await h.sessions.settle(session_id)
    assert result.state == "waiting"
    assert {"node": "@routing", "error": f"ProviderRefused: {REFUSED}"} in result.record.failures


async def test_a_stopped_session_is_not_recovered_without_a_message(opened, tmp_path):   # PF-3
    first = opened(ROUTED_ONCE_REFUSED)
    await rested(first, "record it")
    await first.close()
    assert opened(ROUTED_ONCE_REFUSED).sessions.recover() == []


async def test_a_session_killed_after_its_stop_was_saved_hears_and_calls_no_model(opened, tmp_path):   # Review Focus 2, E3
    saved(tmp_path, busy=True, transcript=[{"user": "record it"}, {"agent": REFUSED}],
          stopped={"reason": REFUSED, "turn": 0, "go_ahead": False})
    h = opened(ROUTED_ONCE_REFUSED)
    assert h.sessions.recover() == [SESSION]
    await h.sessions.settle()
    assert not [e for e in h.events.record() if isinstance(e, ModelRequested)]
    assert stored(tmp_path)["busy"] is False


async def test_a_refused_node_stops_and_keeps_its_checkpoint(opened, tmp_path):   # PF-2
    lookup = [[["lookup_revision", {}]], REFUSE, EXIT]
    h = opened({"@routing": [enter("lookup", {"name": "alpha"})], "lookup": lookup})
    session_id = await rested(h, "look up alpha")
    state = stored(tmp_path, session_id)
    assert state["node"] in state["units"]
    assert not [e for e in state["transcript"] if e.get("node") == "lookup"]
    assert state["transcript"][-2:] == [{"agent": REFUSED}, {"agent": PROMPT}]


async def test_a_refused_step_stops_the_sequence_unrecorded(opened, tmp_path):   # PF-2, E2
    scripts = {
        "@routing": [enter("lookup_then_count", {"name": "alpha"})],
        "lookup": [[["lookup_revision", {}]], EXIT], "count": [REFUSE, EXIT_TOTAL],
    }
    h = opened(scripts)
    session_id = await rested(h, "look up alpha and count it")
    state = stored(tmp_path, session_id)
    assert state["sequence"] is not None
    assert not [e for e in state["transcript"] if "sequence" in e]
    assert state["transcript"][-2:] == [{"agent": REFUSED}, {"agent": PROMPT}]


async def test_a_provider_that_is_down_stops_the_session_as_a_refusal_does(opened, tmp_path):   # E7
    h = opened({"@routing": [enter("record")], "record": [{"raise": "passes"}, EXIT_NOTE]})
    session_id = await rested(h, "record it")
    assert transcript(h, session_id)[-2:] == [{"agent": "ScriptRefusal: scripted refusal that passes"}, {"agent": PROMPT}]


async def test_a_summary_refused_in_a_fragments_item_fails_the_item_and_does_not_stop_the_session(opened, tmp_path):   # Review Focus 3
    copy = tmp_path / "instance"
    shutil.copytree(INSTANCE, copy, ignore=shutil.ignore_patterns("__pycache__"))
    lookup = copy / "nodes" / "lookup.md"
    lookup.write_text(lookup.read_text().replace("allowed-tools: [lookup_revision]\n", "allowed-tools: [lookup_revision]\ncontext: summary\n", 1))
    scripts = {"@routing": [enter("pairs", {"names": ["alpha", "beta"]})], "@summary": [REFUSE] * 4}
    h = opened(scripts, instance=copy)
    session_id = await rested(h, "pair alpha and beta")
    state = stored(tmp_path, session_id)
    assert state["stopped"] is None and state["sequence"] is None
    assert [e["sequence"] for e in state["transcript"] if "sequence" in e] == ["pairs"]


async def test_a_state_saved_before_stops_resumes_as_before(opened, tmp_path):   # Review Focus 5
    thread = f"{SESSION}/1"
    state = saved(tmp_path, busy=True, transcript=[{"user": "record it"}], node=thread, started=1,
                  units={thread: {"node": "record", "inputs": {}, "backend": "langgraph"}})
    del state["stopped"]
    FileStore(tmp_path / "runs").save(SESSION, state)
    h = opened({"record": [EXIT_NOTE]})
    assert h.sessions.recover() == [SESSION]
    await h.sessions.settle()
    assert stored(tmp_path)["facts"] == {"note": "n"}
