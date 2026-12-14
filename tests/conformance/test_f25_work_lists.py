"""F25 work lists: a node's todo list, kept with the `todo` verb by a node whose front matter has `todo: true`."""

import pytest

from agent_core.contracts.events import ModelRequested, NodeEnded, NodeStarted, ToolReturned, WorkListChanged

EXIT = [["exit", {"outcome": "done", "outputs": {"note": "n"}}]]
THREE = {"op": "set", "items": [{"id": "a", "content": "A"}, {"id": "b", "content": "B"}, {"id": "c", "content": "C"}]}
AS_BEFORE = """todo list (0 of 3 done):
[pending] a: A
[pending] b: B
[pending] c: C"""


@pytest.fixture
def with_todo(copied):
    """The conformance instance with `record` opted in to a todo list."""
    node = copied / "nodes" / "record.md"
    node.write_text(node.read_text().replace("allowed-tools: []\n", "allowed-tools: []\ntodo: true\n", 1))
    return copied


def todo_results(h) -> list[str]:
    return [e.text for e in h.events.record() if isinstance(e, ToolReturned) and e.call.name == "todo"]


@pytest.mark.feature("F25")
async def test_set_then_update_returns_the_list_each_time(harness, with_todo):
    h = harness({"record": [
        [["todo", THREE]],
        [["todo", {"op": "update", "items": [{"id": "a", "status": "done"}]}]],
        EXIT,
    ]}, instance=with_todo)
    await h.nodes.run("record")
    assert todo_results(h) == [AS_BEFORE, "todo list (1 of 3 done):\n[done] a: A\n[pending] b: B\n[pending] c: C"]


@pytest.mark.feature("F25")
async def test_add_appends_and_refuses_an_id_already_there(harness, with_todo):
    h = harness({"record": [
        [["todo", {"op": "set", "items": [{"id": "a", "content": "A"}]}]],
        [["todo", {"op": "add", "items": [{"id": "b", "content": "B", "note": "found later"}]}]],
        [["todo", {"op": "add", "items": [{"id": "a", "content": "again"}]}]],
        EXIT,
    ]}, instance=with_todo)
    await h.nodes.run("record")
    added = "todo list (0 of 2 done):\n[pending] a: A\n[pending] b: B — found later"
    assert todo_results(h)[1:] == [added, "error: the todo list already has an item `a`; nothing changed"]


MALFORMED = {
    "an unknown id": {"op": "update", "items": [{"id": "z", "status": "done"}]},
    "a status outside the five": {"op": "update", "items": [{"id": "a", "status": "finished"}]},
    "a second in progress": {"op": "update", "items": [{"id": "a", "status": "in_progress"}, {"id": "b", "status": "in_progress"}]},
    "add with an id already present": {"op": "add", "items": [{"id": "b", "content": "B again"}]},
    "set with duplicate ids": {"op": "set", "items": [{"id": "x", "content": "X"}, {"id": "x", "content": "Y"}]},
}


@pytest.mark.feature("F25")
@pytest.mark.parametrize("case", MALFORMED)
async def test_a_malformed_call_leaves_the_list_unchanged(harness, with_todo, case):
    h = harness({"record": [
        [["todo", THREE]],
        [["todo", MALFORMED[case]]],
        [["todo", {"op": "update", "items": [{"id": "a"}]}]],
        EXIT,
    ]}, instance=with_todo)
    await h.nodes.run("record")
    _, refused, after = todo_results(h)
    assert refused.startswith("error: ") and after == AS_BEFORE


@pytest.mark.feature("F25")
async def test_two_todo_calls_in_one_response_are_both_refused(harness, with_todo):   # CTL-5
    h = harness({"record": [
        [["todo", THREE]],
        [["todo", {"op": "update", "items": [{"id": "a", "status": "done"}]}],
         ["todo", {"op": "update", "items": [{"id": "b", "status": "done"}]}]],
        [["todo", {"op": "update", "items": [{"id": "a"}]}]],
        EXIT,
    ]}, instance=with_todo)
    await h.nodes.run("record")
    assert todo_results(h)[1:] == ["error: send one todo call per response"] * 2 + [AS_BEFORE]


@pytest.mark.feature("F25")
async def test_a_node_without_todo_is_not_offered_it(harness):
    h = harness({"record": [[["todo", THREE]], EXIT]})
    await h.nodes.run("record")
    [started] = [e for e in h.events.record() if isinstance(e, NodeStarted)]
    assert "todo" not in started.tools
    assert todo_results(h) == ["refused: `todo` is not declared by the node that is running"]


@pytest.mark.feature("F25")
async def test_the_list_is_not_a_fact(harness, with_todo):
    h = harness({"record": [
        [["todo", THREE]],
        [["state_get", {"key": "todos"}]],
        EXIT,
    ]}, instance=with_todo)
    outcome = await h.nodes.run("record")
    got = [e.text for e in h.events.record() if isinstance(e, ToolReturned) and e.call.name == "state_get"]
    assert got == ["not set"] and outcome.outputs == {"note": "n"}


@pytest.mark.feature("F25")
async def test_each_change_emits_one_event_with_its_changed_items(harness, with_todo):   # WL-9
    h = harness({"record": [
        [["todo", THREE]],
        [["todo", {"op": "add", "items": [{"id": "a", "content": "again"}]}]],
        [["todo", {"op": "update", "items": [{"id": "b", "status": "in_progress"}]}]],
        EXIT,
    ]}, instance=with_todo)
    outcome = await h.nodes.run("record")
    events = h.events.record()
    changes = [e for e in events if isinstance(e, WorkListChanged)]
    calls = [e.call.id for e in events if isinstance(e, ToolReturned) and e.call.name == "todo" and not e.error]
    assert [(e.label, e.node, e.list) for e in changes] == [("record#1", "record", "todo")] * 2
    assert [[i["id"] for i in e.changed] for e in changes] == [["a", "b", "c"], ["b"]]
    assert changes[1].changed[0]["status"] == "in_progress" and changes[1].counts["in_progress"] == 1
    assert [e.op.rsplit("/", 1)[1] for e in changes] == calls
    assert outcome.notes[0].todos == changes[1].items   # the record keeps the node run's last list


@pytest.mark.feature("F25")
async def test_a_node_run_ends_with_its_list(harness, with_todo):   # final review 2
    h = harness({"record": [[["todo", THREE]], EXIT]}, instance=with_todo)
    await h.nodes.run("record")
    [ended] = [e for e in h.events.record() if isinstance(e, NodeEnded)]
    assert [i["id"] for i in ended.todos] == ["a", "b", "c"]


# --- phase 2: a work list handed between nodes (WL-5) ---------------------------------------------------------------

RECORD_FILES = """---
name: record
description: Record a note and hand a list of files on.
inputs:
  files: {type: work-list, description: the files to record}
outputs:
  note: {type: string, description: the note recorded}
  files: {type: work-list, description: the files recorded}
exits: [done, failed]
allowed-tools: []
---
# Record

Files: {{input.files}}.

## Steps

1. EXIT `done`.
"""
TWO = [{"id": "a", "content": "A", "status": "pending"}, {"id": "b", "content": "B", "status": "pending"}]


@pytest.fixture
def with_files(copied):
    (copied / "nodes" / "record.md").write_text(RECORD_FILES)
    return copied


def failed_exits(h) -> list[str]:
    return [e.text for e in h.events.record() if isinstance(e, ToolReturned) and e.call.name == "exit"]


@pytest.mark.feature("F25")
async def test_an_exit_with_a_malformed_work_list_output_is_returned_for_correction(harness, with_files):
    h = harness({"record": [
        [["exit", {"outcome": "done", "outputs": {"note": "n", "files": [{"id": "a"}]}}]],
        [["exit", {"outcome": "done", "outputs": {"note": "n", "files": TWO}}]],
    ]}, instance=with_files)
    outcome = await h.nodes.run("record", {"files": TWO})
    refused, _ = failed_exits(h)
    assert "files" in refused and outcome.exit == "done"


NOT_LISTS = {
    "a string": "a.md, b.md",
    "two items of one id": [TWO[0], TWO[0]],
    "an item without content": [{"id": "a", "status": "pending"}],
    "a status outside the five": [{"id": "a", "content": "A", "status": "finished"}],
}


@pytest.mark.feature("F25")
@pytest.mark.parametrize("case", NOT_LISTS)
async def test_a_malformed_work_list_input_fails_the_node_before_a_model_call(harness, with_files, case):
    h = harness({"record": [[["exit", {"outcome": "done", "outputs": {"note": "n", "files": TWO}}]]]}, instance=with_files)
    outcome = await h.nodes.run("record", {"files": NOT_LISTS[case]})
    assert (outcome.exit, outcome.reason) == ("failed", "invalid_input")
    assert "`files`" in outcome.detail["message"]
    assert not [e for e in h.events.record() if isinstance(e, ModelRequested)]


@pytest.mark.feature("F25")
async def test_a_work_list_input_is_filled_as_its_lines(harness, with_files):
    h = harness({"record": [[["exit", {"outcome": "done", "outputs": {"note": "n", "files": TWO}}]]]}, instance=with_files)
    await h.nodes.run("record", {"files": TWO})
    [first, *_] = [e for e in h.events.record() if isinstance(e, ModelRequested)]
    [instructions] = [p for p in first.parts if p.kind == "instructions"]
    assert "Files: todo list (0 of 2 done):\n[pending] a: A\n[pending] b: B." in instructions.text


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
SEQUENCE = """sequences:
  find_then_work:
    description: Find the files, then work through them.
    start: find
    transitions:
      find: {done: work, failed: end}
      work: {done: end, skipped: end, stopped: end, failed: end}
"""


@pytest.fixture
def finder_and_worker(copied):
    (copied / "nodes" / "find.md").write_text(FIND)
    (copied / "nodes" / "work.md").write_text(WORK)
    topology = copied / "topology.yaml"
    text = topology.read_text().replace(
        "nodes:\n", "nodes:\n  - {name: find, path: nodes/find.md}\n  - {name: work, path: nodes/work.md}\n", 1,
    ).replace("sequences:\n", SEQUENCE, 1)
    topology.write_text(text)
    return copied


def item(id, status="pending", **more):
    return {"id": id, "content": id.upper(), "status": status, **more}


@pytest.mark.feature("F25")
async def test_a_node_starts_its_list_from_its_input(harness, finder_and_worker):
    h = harness({"work": [
        [["todo", {"op": "update", "items": [{"id": "b", "status": "in_progress"}]}]],
        [["exit", {"outcome": "done", "outputs": {}}]],
    ]}, instance=finder_and_worker)
    await h.nodes.run("work", {"files": [item("a", "done"), item("b")]})
    assert todo_results(h) == ["todo list (1 of 2 done):\n[done] a: A\n[in progress] b: B"]


HALF_WAY = [
    [["todo", {"op": "update", "items": [{"id": "a", "status": "done"}]}]],
    [["todo", {"op": "update", "items": [{"id": "b", "status": "in_progress", "note": "half"}]}]],
]
AS_ENDED = [item("a", "done"), item("b", note="half")]


@pytest.mark.feature("F25")
@pytest.mark.parametrize("outcome", ["done", "skipped", "stopped", "failed"])
async def test_the_list_is_handed_on_at_every_outcome(harness, finder_and_worker, outcome):
    h = harness({"work": [*HALF_WAY, [["exit", {"outcome": outcome, "outputs": {}}]]]}, instance=finder_and_worker)
    ended = await h.nodes.run("work", {"files": [item("a"), item("b")]})
    assert (ended.exit, ended.outputs["files"]) == (outcome, AS_ENDED)


@pytest.mark.feature("F25")
async def test_a_run_without_an_exit_hands_its_list_on(harness, finder_and_worker):
    h = harness({"work": HALF_WAY}, instance=finder_and_worker)
    ended = await h.nodes.run("work", {"files": [item("a"), item("b")]})
    assert (ended.exit, ended.reason, ended.outputs["files"]) == ("failed", "no_exit", AS_ENDED)


@pytest.mark.feature("F25")
async def test_an_unanswered_question_hands_the_list_on(harness, finder_and_worker):
    h = harness({"work": [*HALF_WAY, [["ask", {"question": "Go on?"}]]]}, instance=finder_and_worker)
    ended = await h.nodes.run("work", {"files": [item("a"), item("b")]})
    assert (ended.exit, ended.reason, ended.outputs["files"]) == ("failed", "needs_input", AS_ENDED)


@pytest.mark.feature("F25")
async def test_the_code_wins_over_a_model_given_list(harness, finder_and_worker):
    h = harness({"work": [*HALF_WAY, [["exit", {"outcome": "done", "outputs": {"files": []}}]]]}, instance=finder_and_worker)
    ended = await h.nodes.run("work", {"files": [item("a"), item("b")]})
    assert ended.outputs["files"] == AS_ENDED


@pytest.mark.feature("F25")
async def test_a_later_run_carries_on_with_what_is_left(harness, finder_and_worker):   # E3
    first = harness({"work": [HALF_WAY[0], [["exit", {"outcome": "stopped", "outputs": {}}]]]}, instance=finder_and_worker)
    stopped = await first.nodes.run("work", {"files": [item("a"), item("b"), item("c")]})
    again = harness({"work": [[["todo", {"op": "update", "items": [{"id": "b", "status": "in_progress"}]}]],
                              [["exit", {"outcome": "done", "outputs": {}}]]]}, instance=finder_and_worker)
    await again.nodes.run("work", {"files": stopped.outputs["files"]})
    assert todo_results(again)[0].startswith("todo list (1 of 3 done):\n[done] a: A\n[in progress] b: B")


@pytest.mark.feature("F25")
async def test_a_run_that_never_started_hands_nothing_on(harness, finder_and_worker):
    h = harness({"work": [[["exit", {"outcome": "done", "outputs": {}}]]]}, instance=finder_and_worker)
    ended = await h.nodes.run("work", {"files": "not a list"})
    assert (ended.exit, ended.reason, ended.outputs) == ("failed", "invalid_input", {})


@pytest.mark.feature("F25")
async def test_a_sequence_hands_the_list_from_finder_to_worker(harness, finder_and_worker):
    h = harness({
        "find": [[["exit", {"outcome": "done", "outputs": {"files": [item("a"), item("b")]}}]]],
        "work": [[["todo", {"op": "update", "items": [{"id": "a", "status": "done"}]}]], [["exit", {"outcome": "done", "outputs": {}}]]],
    }, instance=finder_and_worker)
    result = await h.sequences.run("find_then_work", {})
    assert result.end == "done" and result.facts["files"] == [item("a", "done"), item("b")]
