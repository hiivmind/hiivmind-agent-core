"""F25 work lists: a node's todo list, kept with the `todo` verb by a node whose front matter has `todo: true`."""

import pytest

from agent_core.contracts.events import NodeEnded, NodeStarted, ToolReturned, WorkListChanged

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
