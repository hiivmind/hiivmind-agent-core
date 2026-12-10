"""The routing run of a session (SCOPE-6, ORC-7): a unit whose one tool is `enter`, built and run by the core.

Its response rules are a node run's (`review_calls`, P22). `enter` names a node or a sequence, the sequence first (SEQ-12)
unless it is link-only (SEQ-15); a sequence's inputs are checked against its parameters (SEQ-14), a node's against its
inputs (NODE-8a), and a node's declared checks made with the session facts (NODE-13); a refusal is the call's result.
When they pass, the run ends `entered`, and the session starts what it named with what the checks wrote.
"""

import copy
from collections.abc import Mapping

from pydantic import ValidationError

from agent_core.contracts.events import EventSink, NodeEnded
from agent_core.contracts.person import Person
from agent_core.contracts.policy import CallResult, Ending, NodeState, Review, StateUpdate
from agent_core.contracts.topology import Link, SequenceDef, Topology
from agent_core.contracts.unit import UnitResult
from agent_core.contracts.values import FAILED, HarnessReason, Message, ModelResponse, ToolCall, ToolSpec
from agent_core.core.checks import CheckError, undeclared_inputs, unknown_inputs
from agent_core.core.policy import EnterArgs, argument_errors, review_calls
from agent_core.core.templates import TemplateError

ROUTING = "@routing"
ENTERED = "entered"


def offered(topology: Topology) -> list[str]:
    """The sequences a session offers: every one that is not link-only (SEQ-15)."""
    return [name for name, sequence in topology.sequences.items() if not sequence.link_only]


def entered_sequence(topology: Topology, name: str) -> SequenceDef | None:
    """The sequence a session's `name` enters: the sequence before the node of its name (SEQ-12), unless it is link-only
    and a node has its name (SEQ-15)."""
    sequence = topology.sequences.get(name)
    return None if sequence is None or (sequence.link_only and name in topology.nodes) else sequence


def link_only(topology: Topology, name: str) -> str:
    """The refusal of a link-only sequence (SEQ-15, E4), naming the sequences that link to it."""
    linking = [
        f"`{sequence.name}`" for sequence in topology.sequences.values()
        if any(target == Link(name) for row in sequence.transitions.values() for target in row.values())
    ]
    if not linking:
        return f"`{name}` is reached only by a link, and no sequence links to it"
    return f"`{name}` is reached only from {' or '.join(linking)}; enter that"


def unknown_name(topology: Topology, name: str) -> str:
    """The refusal of a name that is neither a node nor a sequence (E4, GW-4c)."""
    return (
        f"no node or sequence `{name}`; the nodes are: {', '.join(topology.nodes) or 'none'}; "
        f"the sequences are: {', '.join(offered(topology)) or 'none'}"
    )


class RoutingPolicy:
    """`check(node, inputs, facts)` makes a node's declared checks, as `_Run.check_node` does."""

    node = ROUTING

    def __init__(
        self,
        *,
        label: str,
        topology: Topology,
        instructions: str,
        tools: tuple[ToolSpec, ...],
        handover: tuple[Message, ...],
        opening: str,
        facts: Mapping,
        check,
        person: Person,
        events: EventSink,
    ):
        self.label, self.instructions, self.tools, self.handover, self.opening = label, instructions, tools, handover, opening
        self._topology, self._facts, self._check, self._person, self._events = topology, dict(facts), check, person, events
        self._offered = frozenset(spec.name for spec in tools)

    def initial(self) -> NodeState:
        return NodeState(inputs={}, values={}, outputs={}, session=copy.deepcopy(self._facts), rejections=0, ending=None)

    def review(self, response: ModelResponse, state: NodeState) -> Review:
        return review_calls(response.calls, self._offered, state["ending"] is not None)

    async def responded(self, response: ModelResponse, state: NodeState) -> str | None:
        """As a session node's: the text is told, and a stop without a call is answered by the person (KIT-10)."""
        if response.text:
            await self._person.tell(response.text)
        if response.calls:
            return None
        return await self._person.hear()

    async def call(self, call: ToolCall, state: NodeState) -> CallResult:
        try:
            args = EnterArgs.model_validate(call.args).model_dump()
        except ValidationError as e:
            return CallResult(argument_errors(call.name, e), error=True)
        name, inputs = args["node"], args["inputs"]
        if (sequence := entered_sequence(self._topology, name)) is not None:   # SEQ-12, SEQ-15
            refusal = link_only(self._topology, name) if sequence.link_only else undeclared_inputs(sequence, inputs)
            if refusal is not None:   # SEQ-14, SEQ-15: refused, and the run goes on
                return CallResult(refusal, error=True)
            return self._entered("sequence", name, inputs, {})
        if name not in self._topology.nodes:
            return CallResult(unknown_name(self._topology, name), error=True)
        if (refusal := unknown_inputs(self._topology.nodes[name], inputs)) is not None:   # NODE-8a
            return CallResult(refusal, error=True)
        try:
            unmet, writes = await self._check(name, inputs, state["session"])
        except (TemplateError, CheckError) as e:   # a check that cannot be run is the model's to read (NODE-12)
            return CallResult(f"error: {e}", error=True)
        if unmet is not None:   # NODE-13: the check's message, and the run goes on
            return CallResult(unmet["message"], error=True)
        return self._entered("node", name, inputs, writes)

    @staticmethod
    def _entered(kind: str, name: str, inputs: dict, checked: dict) -> CallResult:
        ending = Ending(ENTERED, {"kind": kind, "name": name, "inputs": dict(inputs), "checked": dict(checked)})
        return CallResult(f"entered the {kind} `{name}`", update=StateUpdate(ending=ending))

    async def finish(self, state: NodeState, said: str) -> UnitResult:
        ending = state["ending"]
        if ending is None:
            result = UnitResult(FAILED, {}, reason=HarnessReason.NO_EXIT, detail={"said": said})
        else:
            result = UnitResult(ending["outcome"], ending["outputs"])
        self._events.emit(NodeEnded(self.label, ROUTING, result.exit, result.reason))
        return result
