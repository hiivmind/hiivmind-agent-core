"""Example 2 of the architecture: a fragment killed inside a node resumes in that node, with its values (§4.4a).

A subprocess runs `agent-core job` on the conformance instance; the script of the fragment's second node ends the
process after a `state_set`. The resume is made in this process, so that the events of the resumed node can be read.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

CONFORMANCE = Path(__file__).resolve().parents[2] / "conformance"
sys.path.insert(0, str(CONFORMANCE))
import script_model  # noqa: E402, F401  (registers the `script` model provider)

import agent_core  # noqa: E402
from agent_core.contracts.events import NodeStarted, ToolReturned  # noqa: E402

INSTANCE = CONFORMANCE / "instance" / "instance.yaml"
RUN_ID = "singles-20261119T000000Z-abc123"
SCRIPTS = {
    "lookup": [[["lookup_revision", {}]], [["exit", {"outcome": "done", "outputs": {}}]]],
    "count": [
        [["state_set", {"key": "colour", "value": "red"}]],
        {"crash": True},
        [["state_get", {"key": "colour"}]],
        [["exit", {"outcome": "done", "outputs": {"total": 1}}]],
    ],
}
JOB = "import sys; sys.path.insert(0, sys.argv[1]); import script_model; from agent_core.cli import main; sys.exit(main(sys.argv[2:]))"


@pytest.fixture
def scripts(tmp_path, monkeypatch):
    directory = tmp_path / "scripts"
    directory.mkdir()
    for node, steps in SCRIPTS.items():
        (directory / f"{node}.json").write_text(json.dumps(steps))
    monkeypatch.setenv("AGENT_CORE_LANGGRAPH_MODEL", f"script:{directory}")
    return directory


async def test_a_fragment_resumes_inside_its_running_node_with_its_values(scripts, tmp_path):
    run = tmp_path / "runs" / RUN_ID
    died = subprocess.run(
        [sys.executable, "-c", JOB, str(CONFORMANCE), "job", str(INSTANCE), "singles", "--backend", "langgraph",
         "--run-dir", str(run), "--input", "name=alpha"],
        env=os.environ, capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL,
    )
    assert died.returncode != 0 and list(scripts.glob("count.*.progress.json")), died.stderr[-2000:]   # it ended in `count`
    assert (run / "checkpoints.sqlite").exists()

    async with agent_core.open(INSTANCE, backend="langgraph", runs=tmp_path / "runs", params={"MODEL": f"script:{scripts}"}) as harness:
        result = await harness.sequences.resume(RUN_ID)
        events = harness.events.record()
    assert (result.end, result.facts["total"]) == ("done", 1)
    assert [e.node for e in events if isinstance(e, NodeStarted)] == ["count"]   # `lookup` finished before the crash
    assert [e.text for e in events if isinstance(e, ToolReturned) and e.call.name == "state_get"] == ['"red"']   # the value came back
    [step] = result.steps   # the fragment is one macro step, with its inner steps listed
    assert (step["name"], step["outcome"], [s["name"] for s in step["steps"]]) == ("single", "done", ["lookup", "count"])


async def test_a_todo_list_survives_a_continue(tmp_path, monkeypatch):   # WL-3: the list rides the unit's checkpoint (F7)
    instance = tmp_path / "instance"
    shutil.copytree(INSTANCE.parent, instance, ignore=shutil.ignore_patterns("__pycache__"))
    node = instance / "nodes" / "count.md"
    node.write_text(node.read_text().replace("allowed-tools: [shell__run, crash_once]\n", "allowed-tools: [shell__run, crash_once]\ntodo: true\n", 1))
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    steps = {
        "lookup": SCRIPTS["lookup"],
        "count": [
            [["todo", {"op": "set", "items": [{"id": "a", "content": "A"}, {"id": "b", "content": "B"}]}]],
            [["todo", {"op": "update", "items": [{"id": "a", "status": "done"}]}]],
            {"crash": True},
            [["todo", {"op": "update", "items": [{"id": "b", "status": "in_progress"}]}]],
            [["exit", {"outcome": "done", "outputs": {"total": 1}}]],
        ],
    }
    for name, script in steps.items():
        (scripts / f"{name}.json").write_text(json.dumps(script))
    monkeypatch.setenv("AGENT_CORE_LANGGRAPH_MODEL", f"script:{scripts}")
    run = tmp_path / "runs" / RUN_ID
    died = subprocess.run(
        [sys.executable, "-c", JOB, str(CONFORMANCE), "job", str(instance / "instance.yaml"), "singles", "--backend", "langgraph",
         "--run-dir", str(run), "--input", "name=alpha"],
        env=os.environ, capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL,
    )
    assert died.returncode != 0 and list(scripts.glob("count.*.progress.json")), died.stderr[-2000:]

    async with agent_core.open(instance / "instance.yaml", backend="langgraph", runs=tmp_path / "runs",
                               params={"MODEL": f"script:{scripts}"}) as harness:
        result = await harness.sequences.resume(RUN_ID)
        events = harness.events.record()
    assert result.end == "done"
    [after] = [e.text for e in events if isinstance(e, ToolReturned) and e.call.name == "todo"]
    assert after == "todo list (1 of 2 done):\n[done] a: A\n[in progress] b: B"


SECOND_RUN = "import sys; sys.path.insert(0, sys.argv[1]); import script_model, elsewhere, asyncio; import agent_core.backends.langgraph.fragments as f; f.RETRY_PAUSE = 0; asyncio.run(elsewhere.main(*sys.argv[2:]))"


async def test_a_resume_continues_the_second_run_of_an_item_and_does_not_enter_the_first_again(tmp_path, monkeypatch):   # RTY-2, §4.4a
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    steps = {
        # the first run is refused; the second, on its own thread, passes over the refusal and dies; the resumed second run goes on
        "lookup": [{"raise": "passes", "once": True}, {"crash": True}, [["lookup_revision", {}]], [["exit", {"outcome": "done", "outputs": {}}]]],
        "count": [[["exit", {"outcome": "done", "outputs": {"total": 7}}]]],
    }
    for node, script in steps.items():
        (scripts / f"{node}.json").write_text(json.dumps(script))
    monkeypatch.setenv("AGENT_CORE_LANGGRAPH_MODEL", f"script:{scripts}")
    monkeypatch.setenv("AGENT_CORE_LANGGRAPH_MAX_RETRIES", "0")
    run_id = "pairs-20261119T000000Z-abc123"
    died = subprocess.run(
        [sys.executable, "-c", SECOND_RUN, str(CONFORMANCE), str(INSTANCE), "langgraph", str(tmp_path / "runs"), "pairs", run_id,
         json.dumps({"names": ["alpha"]})],
        env=os.environ, capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL,
    )
    assert died.returncode != 0 and len(list(scripts.glob("lookup.*.progress.json"))) == 2, died.stderr[-2000:]   # both runs reached the model

    resumed = {"MODEL": f"script:{scripts}", "MAX_RETRIES": "0"}   # params: settings capture the environment once
    async with agent_core.open(INSTANCE, backend="langgraph", runs=tmp_path / "runs", params=resumed) as harness:
        result = await harness.sequences.resume(run_id)
        events = harness.events.record()
    # entering the first run again would have played its crash step: its conversation has a refusal and a crash behind it
    assert (result.end, result.facts["revisions"], result.facts["revisions_failures"]) == ("done", [{"revision": "r1"}], [])
    assert [e.node for e in events if isinstance(e, NodeStarted)] == ["lookup", "count"]


WORK = """---
name: work
description: Work through the files.
inputs:
  files: {type: work-list, description: the files to work}
outputs:
  files: {type: work-list, description: the files as they ended}
exits: [done, failed]
allowed-tools: []
todo: {from: files, to: files}
---
# Work

1. TODO.update each file as it is worked, then EXIT.
"""
FIND = """---
name: find
description: Find the files.
inputs: {}
outputs:
  files: {type: work-list, description: the files found}
exits: [done, failed]
allowed-tools: []
---
# Find

1. EXIT `done` with output `files`.
"""
WORKS = """sequences:
  works:
    description: Find the files, then work through them.
    start: find
    transitions:
      find: {done: work, failed: end}
      work: {done: end, failed: end}
"""


async def test_a_continue_keeps_its_list_and_does_not_seed_it_again(tmp_path, monkeypatch):   # WL-5, Review Focus 1
    instance = tmp_path / "instance"
    shutil.copytree(INSTANCE.parent, instance, ignore=shutil.ignore_patterns("__pycache__"))
    (instance / "nodes" / "work.md").write_text(WORK)
    (instance / "nodes" / "find.md").write_text(FIND)
    topology = instance / "topology.yaml"
    topology.write_text(topology.read_text().replace("nodes:\n", "nodes:\n  - {name: work, path: nodes/work.md}\n  - {name: find, path: nodes/find.md}\n", 1)
                        .replace("sequences:\n", WORKS, 1))
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    files = [{"id": "a", "content": "A", "status": "pending"}, {"id": "b", "content": "B", "status": "pending"}]
    (scripts / "find.json").write_text(json.dumps([[["exit", {"outcome": "done", "outputs": {"files": files}}]]]))
    (scripts / "work.json").write_text(json.dumps([
        [["todo", {"op": "update", "items": [{"id": "a", "status": "done"}]}]],
        {"crash": True},
        [["todo", {"op": "update", "items": [{"id": "b", "status": "in_progress"}]}]],
        [["exit", {"outcome": "done", "outputs": {}}]],
    ]))
    monkeypatch.setenv("AGENT_CORE_LANGGRAPH_MODEL", f"script:{scripts}")
    run_id = "works-20261214T000000Z-abc123"
    died = subprocess.run(
        [sys.executable, "-c", JOB, str(CONFORMANCE), "job", str(instance / "instance.yaml"), "works", "--backend", "langgraph",
         "--run-dir", str(tmp_path / "runs" / run_id)],
        env=os.environ, capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL,
    )
    assert died.returncode != 0 and list(scripts.glob("work.*.progress.json")), died.stderr[-2000:]
    async with agent_core.open(instance / "instance.yaml", backend="langgraph", runs=tmp_path / "runs",
                               params={"MODEL": f"script:{scripts}"}) as harness:
        result = await harness.sequences.resume(run_id)
        events = harness.events.record()
    [after] = [e.text for e in events if isinstance(e, ToolReturned) and e.call.name == "todo"]
    assert after == "todo list (1 of 2 done):\n[done] a: A\n[in progress] b: B"
    assert result.facts["files"] == [{**files[0], "status": "done"}, files[1]]
