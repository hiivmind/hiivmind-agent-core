import dataclasses
import json
from pathlib import Path

import pytest

from agent_core.contracts.values import ToolSpec
from agent_core.core.brief import make_brief, make_routing_brief
from agent_core.core.policy import VERBS, verb_spec
from support import FolderSource, load

JOB_VERBS = ["exit", "ask", "state_set", "state_get", "load"]

GOLDENS = Path(__file__).parent / "goldens"

FUNCTION = ToolSpec("lookup", "Look a key up.", {"type": "object"})
SERVER = ToolSpec("tools__lookup", "Look a key up.", {"type": "object"})


def brief(instance, name="plain", *, values=None, tools=None, inputs=None):
    return make_brief(
        instance, instance.nodes[name], inputs=inputs or {}, session={}, values={} if values is None else values,
        settings=None, resources=FolderSource(instance.root), tools={"tools__lookup": SERVER} if tools is None else tools,
    )


def test_a_jobs_instructions_are_those_of_270b974(instance):                               # CD-4
    assert brief(instance)[0] == (GOLDENS / "plain_instructions.txt").read_text()


def test_a_jobs_verb_schemas_are_those_of_270b974(instance):                               # CD-4
    assert [dataclasses.asdict(t) for t in brief(instance)[1]] == json.loads((GOLDENS / "job_verbs.json").read_text())


def test_the_job_verbs_are_the_declared_ones_offered_in_a_job(instance):                   # CD-1, CD-3
    _, tools, _ = brief(instance)
    assert [t.name for t in tools] == JOB_VERBS
    declared = {v.name: v for v in VERBS}
    assert all(t == verb_spec(declared[t.name]) for t in tools)


def test_the_rendered_engine_lists_each_offered_verb_and_no_other(instance):              # CD-3
    text, _, _ = brief(instance)
    assert "- `exit(outcome, outputs)`: finish the node" in text
    assert "- `ask` and `exit` must each be the only call in a response." in text
    assert "`enter(" not in text


def test_the_todo_lines_are_sent_only_when_todo_is_offered(instance):                     # WL-1, WL-10
    plain = instance.nodes["plain"]
    resources = FolderSource(instance.root)
    kept, _, _ = make_brief(instance, dataclasses.replace(plain, todo=True), inputs={}, session={}, values={},
                            settings=None, resources=resources, tools={})
    text, _, _ = brief(instance)
    lines = ("- `TODO.set` / `TODO.add` / `TODO.update`: call `todo`", "keep it with `todo`, never with `state_set`")
    assert all(line in kept for line in lines) and not any(line in text for line in lines)
    routing, _, _ = make_routing_brief(instance, None)
    assert not any("<!-- todo -->" in t or "<!-- /todo -->" in t for t in (kept, text, routing))


def test_the_brief_offers_the_job_verbs_then_the_nodes_tools(instance, broken):           # NODE-6a
    broken.frontmatter("consult", **{"allowed-tools": "[lookup]"})   # a function tool: declared, keyed and offered as `lookup`
    _, tools, _ = brief(load(broken.root), "consult", tools={"lookup": FUNCTION})
    assert [t.name for t in tools] == [*JOB_VERBS, "lookup"]
    _, tools, _ = brief(instance)
    assert [t.name for t in tools] == JOB_VERBS


def test_a_server_tool_is_declared_keyed_and_offered_under_one_name(instance):
    _, tools, _ = brief(instance, "consult", tools={"tools__lookup": SERVER})
    assert [t.name for t in tools] == [*JOB_VERBS, "tools__lookup"]


def test_the_brief_names_where_each_part_came_from(instance):                             # CTX-6
    text, _, parts = brief(instance)
    assert [p for p, _ in parts] == [
        "engine: rules", "engine: inside a node", "procedure conventions", "policy", "node file: nodes/plain.md",
    ]
    assert all(n > 0 for _, n in parts)


def test_the_node_part_begins_with_its_name_line_and_outcomes(instance):
    text, _, parts = brief(instance)
    node_part = text[text.index("# Procedure of the node that is running:"):]
    outcomes = ", ".join(instance.nodes["plain"].contract.outcomes)
    assert node_part.startswith(f"# Procedure of the node that is running: `plain`\nThe outcomes of this node are: {outcomes}.\n\n# Plain")
    assert parts[-1][1] == len(node_part)


def test_the_brief_is_filled_once(instance, broken):                                       # TPL-4
    values = {"progress": "3 of 8"}
    broken.append("nodes/plain.md", "\nProgress: {{node.progress}}.\n")
    inst = load(broken.root)
    text, _, _ = brief(inst, values=values)
    values["progress"] = "8 of 8"
    assert "Progress: 3 of 8." in text and "8 of 8" not in text


def test_a_declared_tool_no_tool_set_offers_raises(instance):
    with pytest.raises(ValueError, match=r"`consult` declares the tool `tools__lookup`, which no tool source offers"):
        brief(instance, "consult", tools={})


def _routing_brief(broken_sequences, *replacements):
    text = (broken_sequences.root / "topology.yaml").read_text()
    for old, new in replacements:
        assert old in text
        text = text.replace(old, new, 1)
    broken_sequences("topology.yaml", text)
    instructions, _, _ = make_routing_brief(load(broken_sequences.root), None)
    return instructions.split("# The sequences you may start", 1)


def test_the_routing_brief_lists_parameters_and_leaves_out_link_only_sequences(broken_sequences):   # SEQ-14, SEQ-15
    nodes, sequences = _routing_brief(
        broken_sequences,
        ("    start: update-sources\n", "    start: update-sources\n    link-only: true\n"),
    )
    assert "- `graph`: Work on the concept graph. Parameters: `action` (what to do with the graph; show by default)" in sequences
    assert "- `status`: Say whether the corpus needs a refresh. Parameters: none" in sequences
    assert "`refresh`" not in sequences


def test_a_node_named_like_a_link_only_sequence_is_listed(broken_sequences):   # SEQ-12, SEQ-15
    nodes, sequences = _routing_brief(
        broken_sequences, ("    description: Migrate a v1 index.\n", "    description: Migrate a v1 index.\n    link-only: true\n")
    )
    assert "- `migrate`:" in nodes and "`migrate`" not in sequences
