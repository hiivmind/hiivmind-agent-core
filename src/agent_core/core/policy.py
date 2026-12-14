"""Core policy: what one node run may do, written once for every backend (CTL-1 to CTL-7).

`NodePolicy` implements `contracts.policy.Policy`. It holds no state between calls: it reads the `state` it is given and
returns what changed as a `StateUpdate`.
"""

import copy
import dataclasses
import json
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, Field, ValidationError, WithJsonSchema

from agent_core.contracts.errors import ToolError
from agent_core.contracts.events import EventSink, NodeEnded, WorkListChanged
from agent_core.contracts.person import Person, Question
from agent_core.contracts.policy import CallResult, Ending, NodeState, Review, StateUpdate
from agent_core.contracts.worklist import Item, Status, counts, handed_on, lines
from agent_core.contracts.resources import ResourceSource
from agent_core.contracts.tools import ToolSource
from agent_core.contracts.unit import UnitResult
from agent_core.contracts.values import DONE, FAILED, HarnessReason, Message, ModelResponse, ToolCall, ToolSpec
from agent_core.core.checks import StateView, written
from agent_core.core.functions import tool_schema
from agent_core.core.instance import NodeDef
from agent_core.core.threads import in_thread

if TYPE_CHECKING:
    from agent_core.core.functions import FunctionTool
    from agent_core.core.session import SessionPort

CORRECTIONS = 1  # JOB-7b: outputs that fail the schema are returned once for correction

_Object = Annotated[dict, WithJsonSchema({"type": "object"})]


def _text(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value)


def _view(state: NodeState) -> StateView:
    """Session facts, then working values, then inputs; a later one hides an earlier of the same name (TOOL-12)."""
    seen = {**state["session"], **state["values"], **state["inputs"]}
    return StateView(copy.deepcopy(seen))


def joined(names: Iterable[str]) -> str:
    """The names sorted and in backticks: "`ask` and `exit`", or "`ask`, `enter` and `exit`"."""
    quoted = [f"`{n}`" for n in sorted(names)]
    return quoted[0] if len(quoted) == 1 else f"{', '.join(quoted[:-1])} and {quoted[-1]}"


def together(names: Iterable[str]) -> str:
    """The refusal of a response that holds an alone verb beside another call (VERB-6a, VERB-6b)."""
    return (
        f"refused: {joined(names)} must be the only call in a response. "
        "None of the calls in this response ran. Send them again, separately."
    )


def review_calls(calls: Sequence[ToolCall], offered: frozenset[str], ended: bool) -> Review:
    """The response rules, written once for a node run and the routing run (P22): after the run has ended nothing runs
    (CTL-7); an alone verb beside another call refuses them all (VERB-6a, VERB-6b); a call not offered is refused
    (NODE-6b); two `todo` calls are both refused, for each would change the list as it was before the response (CTL-5)."""
    if ended:
        return Review({c.id: "not run: the node run has ended" for c in calls})
    if len(calls) > 1 and any(c.name in _BY_NAME and _BY_NAME[c.name].alone for c in calls):
        refusal = together(v.name for v in VERBS if v.alone and v.name in offered)
        return Review({c.id: refusal for c in calls})
    refused = {c.id: f"refused: `{c.name}` is not declared by the node that is running" for c in calls if c.name not in offered}
    todos = [c for c in calls if c.name == "todo" and c.id not in refused]
    if len(todos) > 1:
        refused.update({c.id: "error: send one todo call per response" for c in todos})
    return Review(refused)


def argument_errors(name: str, error: ValidationError) -> str:
    """A verb's arguments that do not validate, as the call's result: the model's to correct (Q3)."""
    why = "; ".join(f"{'.'.join(map(str, err['loc'])) or 'arguments'}: {err['msg']}" for err in error.errors())
    return f"error: `{name}`: {why}"


class NodePolicy:
    def __init__(
        self,
        definition: NodeDef,
        *,
        number: int,  # the node run's number in the harness: its label is `<node>#<number>`
        instructions: str,
        tools: tuple[ToolSpec, ...],
        handover: tuple[Message, ...],
        opening: str,
        functions: "Mapping[str, FunctionTool]",
        servers: ToolSource,
        person: Person,
        resources: ResourceSource,
        settings: object | None,
        events: EventSink,
        start: NodeState,
        session: "SessionPort | None" = None,
        thread: str = "",
    ):
        self.definition = definition
        self.node = definition.contract.name
        self.number = number
        self.label = f"{self.node}#{number}"
        self.instructions = instructions
        self.tools = tools
        self.handover = handover
        self.opening = opening
        self._offered = frozenset(spec.name for spec in tools)
        self._functions = functions
        self._servers = servers
        self._person = person
        self._resources = resources
        self._settings = settings
        self._events = events
        self._start = start
        self._session, self._thread = session, thread

    def initial(self) -> NodeState:
        return copy.deepcopy(self._start)

    # --- a response ------------------------------------------------------------------------------------------

    def review(self, response: ModelResponse, state: NodeState) -> Review:
        """Refuse before any call of the response runs (VERB-6a, VERB-6b, NODE-6b, CTL-7)."""
        return review_calls(response.calls, self._offered, state["ending"] is not None)

    async def responded(self, response: ModelResponse, state: NodeState) -> str | None:
        """A response arrived. Nobody is there to reply in a job: a stop without a call ends the run (JOB-12). In a session
        its text is told to the person as it arrives (SS-8), and a stop without a call is answered by the person's reply
        (KIT-10)."""
        if self._session is None:
            return None
        if response.text:
            await self._person.tell(response.text)
        if response.calls:
            return None
        return await self._person.hear()

    # --- a call ----------------------------------------------------------------------------------------------

    async def call(self, call: ToolCall, state: NodeState) -> CallResult:
        name, args = call.name, call.args
        verb = _BY_NAME.get(name)
        if verb is not None and verb.body is not None:
            if verb.checked:
                try:
                    args = verb.args.model_validate(args).model_dump()
                except ValidationError as e:  # the model's to correct, as a wrong outcome is (Q3)
                    return CallResult(argument_errors(name, e), error=True)
            return await verb.body(self, args, state, call.id)
        if name in self._functions:
            return await self._function(self._functions[name], args, state)
        return await self._server(name, args)

    def _update(self, writes: list[tuple[str, object]]) -> StateUpdate | None:
        """Split writes by where each name belongs: an input, a declared output (also a session fact), or a value."""
        if not writes:
            return None
        contract = self.definition.contract
        inputs, outputs, session, values = {}, {}, {}, {}
        for key, value in writes:
            if key in contract.inputs:
                inputs[key] = value
            elif key in contract.outputs:
                outputs[key] = session[key] = value
            else:
                values[key] = value
        return StateUpdate(inputs=inputs, values=values, outputs=outputs, session=session)

    async def _function(self, tool: "FunctionTool", args: dict, state: NodeState) -> CallResult:
        seen = _view(state)
        before = copy.deepcopy(dict(seen))
        given = {"settings": self._settings, "state": seen}
        try:   # in a thread, so that a slow function stalls only this unit (RT-4)
            value = await in_thread(tool.fn, **args, **{n: given[n] for n in tool.filled})
        except Exception as e:  # nothing it wrote is kept (TOOL-12, TOOL-11a)
            return CallResult(f"error: {tool.name} raised {type(e).__name__}: {e}", error=True)
        text = _text(value)
        writes = written(before, seen)
        if writes:  # a value the function changed reaches the model in the result of the call that changed it
            text += "\n\n(recorded by this call: " + ", ".join(f"{k} = {json.dumps(v)}" for k, v in writes) + ")"
        return CallResult(text, update=self._update(writes))

    async def _server(self, name: str, args: dict) -> CallResult:
        try:
            value = await self._servers.call(name, args, {})  # ToolServerError is the run's, not the model's (TOOL-11e)
        except ToolError as e:  # a server said the call failed: the model gets the server's own message
            return CallResult(f"error: {e}", error=True)
        return CallResult(_text(value))

    # --- the end of the run ----------------------------------------------------------------------------------

    async def finish(self, state: NodeState, said: str) -> UnitResult:
        ending = state["ending"]
        if ending is None:  # the model stopped without an exit (JOB-12)
            result = UnitResult(FAILED, {}, reason=HarnessReason.NO_EXIT, detail={"said": said})
        else:
            result = UnitResult(
                ending["outcome"], ending["outputs"], reason=ending.get("reason"), detail=ending.get("detail") or {}
            )
        todos = state.get("todos")   # the list it ends with, a list restored from a checkpoint included (WL-9)
        if self.definition.todo_to is not None:   # every run that started hands its list on, the code's copy winning (WL-5)
            result = dataclasses.replace(result, outputs={**result.outputs, self.definition.todo_to: handed_on(todos or [])})
        self._events.emit(NodeEnded(self.label, self.node, result.exit, result.reason, tuple(todos) if todos else None))
        if ending is not None and self.definition.shows:   # SHOW-2: by code, one message, before the node's entry
            produced = {**state["outputs"], **result.outputs}   # what it recorded, and what its exit gave, the exit winning
            shown = [str(produced[name]) for name in self.definition.shows if name in produced]
            if shown:
                await self._person.tell("\n\n".join(shown))
        if self._session is not None:   # what it recorded while it ran, never an output its exit was refused (NODE-9)
            contract = self.definition.contract
            await self._session.node_ended(
                self._thread, self.node, dict(self._start["inputs"]), result, dict(state["outputs"]), contract.outputs,
            )
        return result


class QuietPolicy:
    """A run with no tools whose result is what the model said, told to nobody: a summary (design §3.7)."""

    tools: tuple[ToolSpec, ...] = ()
    handover: tuple[Message, ...] = ()

    def __init__(self, *, label: str, node: str, instructions: str, opening: str, events: EventSink):
        self.label, self.node, self.instructions, self.opening, self._events = label, node, instructions, opening, events

    def initial(self) -> NodeState:
        return NodeState(inputs={}, values={}, outputs={}, session={}, rejections=0, ending=None)

    def review(self, response: ModelResponse, state: NodeState) -> Review:
        return review_calls(response.calls, frozenset(), state["ending"] is not None)

    async def call(self, call: ToolCall, state: NodeState) -> CallResult:
        return CallResult("not run: this run has no tools", error=True)

    async def responded(self, response: ModelResponse, state: NodeState) -> str | None:
        return None

    async def finish(self, state: NodeState, said: str) -> UnitResult:
        self._events.emit(NodeEnded(self.label, self.node, DONE, None))
        return UnitResult(DONE, {"summary": said})


# --- the verbs ------------------------------------------------------------------------------------------------


async def _ask(policy: NodePolicy, args: dict, state: NodeState, call: str) -> CallResult:
    question = args["question"]
    if policy._session is not None:   # saved before it is put, so that a restart asks it again (ST-1)
        policy._session.pending(policy._thread, question)
    answer = await policy._person.ask(Question(question, policy.node, policy.number, dict(policy._start["inputs"])))
    if policy._session is not None:
        policy._session.pending(policy._thread, None)
    if answer is None:  # nobody is there: the job ends and says what it needed (JOB-6)
        ending = Ending(FAILED, {}, reason=HarnessReason.NEEDS_INPUT, detail={"question": question})
        return CallResult("not answered: nobody is there", error=True, update=StateUpdate(ending=ending))
    return CallResult(answer)


async def _state_set(policy: NodePolicy, args: dict, state: NodeState, call: str) -> CallResult:
    key, value = args["key"], args["value"]
    return CallResult(f"recorded {key} = {json.dumps(value)}", update=policy._update([(key, value)]))


async def _state_get(policy: NodePolicy, args: dict, state: NodeState, call: str) -> CallResult:
    seen = _view(state)
    return CallResult(json.dumps(seen[args["key"]]) if args["key"] in seen else "not set")


async def _load(policy: NodePolicy, args: dict, state: NodeState, call: str) -> CallResult:
    try:
        return CallResult(policy._resources.read(args["path"]))
    except (OSError, ValueError) as e:
        return CallResult(f"error: {e}", error=True)


def _changed(op: str, given: list[dict], items: list[Item]) -> list[Item] | str:
    """The list after the call, or what is wrong with the call (design §3.3)."""
    if op == "update":
        new = [copy.deepcopy(item) for item in items]
        where = {item["id"]: n for n, item in enumerate(new)}
        for each in given:
            if each["id"] not in where:
                return f"the todo list has no item `{each['id']}`"
            new[where[each["id"]]].update({k: v for k, v in each.items() if k != "id" and v is not None})  # type: ignore[typeddict-item]
    else:
        fresh: list[Item] = []
        for each in given:
            if each["content"] is None:
                return f"the item `{each['id']}` needs `content`"
            item = Item(id=each["id"], content=each["content"], status=each["status"] or "pending")
            item.update({k: each[k] for k in ("note", "data") if each[k] is not None})  # type: ignore[typeddict-item]
            fresh.append(item)
        held = {item["id"] for item in items}
        if op == "add" and (already := next((i["id"] for i in fresh if i["id"] in held), None)) is not None:
            return f"the todo list already has an item `{already}`"
        new = fresh if op == "set" else [*copy.deepcopy(items), *fresh]
        seen: set[str] = set()   # an `update` changes no id, so only these can repeat one
        for item in new:
            if item["id"] in seen:
                return f"the item id `{item['id']}` is given twice"
            seen.add(item["id"])
    if sum(item["status"] == "in_progress" for item in new) > 1:
        return "only one item may be in progress at a time"
    return new


async def _todo(policy: NodePolicy, args: dict, state: NodeState, call: str) -> CallResult:
    """Change the node's todo list. A change is emitted with its op, `<thread>/<call id>`, and in a session it is also a
    `todo` transcript entry (WL-9)."""
    before = state.get("todos") or []
    new = _changed(args["op"], args["items"], before)
    if isinstance(new, str):
        return CallResult(f"error: {new}; nothing changed", error=True)
    if new != before:
        given = {each["id"] for each in args["items"]}
        change = WorkListChanged(
            policy.label, policy.node, "todo", counts(new), tuple(i for i in new if i["id"] in given), tuple(new),
            f"{policy._thread}/{call}",
        )
        policy._events.emit(change)
        if policy._session is not None:
            policy._session.todo({
                "list": change.list, "node": change.node, "counts": change.counts, "changed": list(change.changed),
                "items": list(change.items), "op": change.op,
            })
    return CallResult(lines(new), update=StateUpdate(todos=new))


async def _exit(policy: NodePolicy, args: dict, state: NodeState, call: str) -> CallResult:
    outcome, outputs = args.get("outcome"), args.get("outputs") or {}
    definition = policy.definition
    contract = definition.contract
    if outcome not in contract.outcomes:
        return CallResult(
            f"`{outcome}` is not an outcome of `{contract.name}`; its outcomes are: {', '.join(contract.outcomes)}",
            error=True,
        )
    if isinstance(outputs, dict):
        given = {**state["outputs"], **outputs}  # what was recorded while the node ran, then what EXIT carries (JOB-7a)
        check = definition.outputs_on_done if outcome == DONE else definition.outputs_otherwise
        errors = [f"{'/'.join(map(str, e.path)) or 'outputs'}: {e.message}" for e in check.iter_errors(given)]
    else:
        given, errors = {}, [f"outputs: {outputs!r} is not of type 'object'"]
    if errors and state["rejections"] >= CORRECTIONS:
        ending = Ending(FAILED, {}, reason=HarnessReason.INVALID_OUTPUT, detail={"errors": errors})
        return CallResult(f"the outputs do not match the node's output schema: {errors}.", error=True,
                          update=StateUpdate(ending=ending))
    if errors:
        return CallResult(
            f"the outputs do not match the node's output schema: {errors}. Correct them and EXIT again.",
            error=True,
            update=StateUpdate(rejected=True),
        )
    return CallResult(f"exited with `{outcome}`", update=StateUpdate(ending=Ending(outcome, given)))


class EnterArgs(BaseModel):
    node: str
    inputs: _Object = Field(default_factory=dict)


class ExitArgs(BaseModel):
    outcome: str
    outputs: _Object = Field(default_factory=dict)


class AskArgs(BaseModel):
    question: str


class StateSetArgs(BaseModel):
    key: str
    value: Any


class StateGetArgs(BaseModel):
    key: str


class LoadArgs(BaseModel):
    path: str


class TodoItemArgs(BaseModel):
    id: str
    content: str | None = None
    status: Status | None = None
    note: str | None = None
    data: _Object | None = None


class TodoArgs(BaseModel):
    op: Literal["set", "add", "update"]
    items: list[TodoItemArgs]


@dataclass(frozen=True)
class Verb:
    """A verb of the harness, declared once: its tool spec, its line in the engine document and its body (CD-1)."""

    name: str
    args: type[BaseModel]
    description: str  # the tool's description
    meaning: str  # its line in the engine document
    alone: bool  # must be the only call in a response (VERB-6)
    in_job: bool  # offered to a job's node
    checked: bool  # its arguments are validated before the body runs; `exit` checks its own (CD-7)
    body: Callable[[NodePolicy, dict, NodeState, str], Awaitable[CallResult]] | None  # its last argument is the call's id; None: the routing run's (core/routing.py)


VERBS: tuple[Verb, ...] = (
    Verb("enter", EnterArgs, "Start a node or a sequence of this instance, with the inputs it declares.",
         "start a node or a sequence of this instance, with the inputs it declares.",
         alone=True, in_job=False, checked=True, body=None),
    Verb("exit", ExitArgs, "End the node that is running with one of its outcomes and the outputs it declares.",
         "finish the node that is running, with one of its outcomes and the outputs it declares.",
         alone=True, in_job=True, checked=False, body=_exit),
    Verb("ask", AskArgs, "Ask the person a question and wait for the answer.",
         "ask the person and wait. The tool result is the person's reply. "
         "If nobody is there to answer, the run ends and says what it needed.",
         alone=True, in_job=True, checked=True, body=_ask),
    Verb("state_set", StateSetArgs, "Record a value under a name. Whatever is recorded stays for the rest of the node run.",
         "record a fact under a name.",
         alone=False, in_job=True, checked=True, body=_state_set),
    Verb("state_get", StateGetArgs, "Read a recorded value by name.",
         "read a recorded fact. The result is the value, or `not set`.",
         alone=False, in_job=True, checked=True, body=_state_get),
    Verb("todo", TodoArgs,
         "Keep your work list: `set` it, `add` items, or `update` items by id. The result is the list.",
         "keep your work list: the items this node works through, and how far each has got. The result is the list.",
         alone=False, in_job=True, checked=True, body=_todo),
    Verb("load", LoadArgs, "Read a file of the instance and return its text.",
         "read a file of the instance and get its text.",
         alone=False, in_job=True, checked=True, body=_load),
)
_BY_NAME = {v.name: v for v in VERBS}


def verb_spec(verb: Verb) -> ToolSpec:
    return ToolSpec(verb.name, verb.description, tool_schema(verb.args))
