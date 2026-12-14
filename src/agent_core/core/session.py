"""A session: the core's loop over a person's turns, routing between nodes and sequences (requirements §3.11, ORC-7).

The session's state is the core's own (P25): its facts, the node runs in flight, the transcript, and what resuming needs.
It is saved through a `store` provider after each change a restart must not lose (SS-3).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING

from agent_core.contracts.context import transcript_handover
from agent_core.contracts.errors import RunCannotStart, SessionStopped, SessionWaits, ToolServerError
from agent_core.contracts.events import NodeStarted
from agent_core.contracts.facade import SequenceResult, SessionResult
from agent_core.contracts.person import Person, Question
from agent_core.contracts.store import SessionStore
from agent_core.contracts.tools import ToolSource
from agent_core.contracts.topology import MenuItem
from agent_core.contracts.unit import Unit, UnitResult
from agent_core.contracts.values import FAILED, HarnessReason, ToolSpec
from agent_core.core.brief import make_routing_brief
from agent_core.core.instance import Instance
from agent_core.core.record import new_run_id, now, session_record
from agent_core.core.routing import ENTERED, ROUTING, RoutingPolicy, entered_sequence

if TYPE_CHECKING:
    from agent_core.core.facade import Harness, _Run

MENU = "What would you like to do?"
STOPPED = "Send a message to try again."   # told after a stop's reason (PF-3)

EXIT_HANDLING = ("route", "end")


def check_topology(instance: Instance) -> None:
    """The checks a session makes on the topology when it starts, not when the instance loads, so that an instance that
    runs jobs still loads (SS-12): each exit handling, each menu item, and the improvisation setting."""
    file, topology = instance.entry, instance.topology
    for outcome, handling in topology.exits.items():
        if handling not in EXIT_HANDLING:
            raise RunCannotStart(f"{file}: the exit handling of `{outcome}` is `{handling}`; it must be `route` or `end`")
    for item in topology.menu:
        if item.name not in topology.nodes and item.name not in topology.sequences:
            raise RunCannotStart(f"{file}: the menu item `{item.label}` names `{item.name}`, which is no node or sequence")
        if item.name not in topology.nodes and topology.sequences[item.name].link_only:   # SEQ-15, E8
            raise RunCannotStart(f"{file}: the menu item `{item.label}` names `{item.name}`, which is link-only")
    if instance.improvisation == "on":   # diversions are deferred (E10)
        raise RunCannotStart(f"{file}: improvisation is on, and diversions are not built yet (backlog 48)")


def new_state() -> dict:
    """A new session's state (design §3.2). `units` maps a node run's checkpoint thread to its entry; `node` is the thread
    of the active node; `temporary` stays None until diversions are built (backlog 48); `started` counts the session's
    top-level runs. `read` counts the person's messages taken, `busy` is set while a task runs the session and left set
    by one that dies, and `user` names whose session it is (runtime design §3.3, §3.4). `routing` is the transcript index
    of the turn a routing run is routing, from its start until it returns, so that one that did not finish routes the
    same turn again (PF-4). `stopped` is set while the session waits for the person's go-ahead after a stop:
    `{"reason", "go_ahead"}`, `go_ahead` whether the go-ahead was taken (PF-3, PF-4)."""
    return {
        "facts": {}, "units": {}, "node": None, "temporary": None, "menu_waiting": False, "transcript": [],
        "sequence": None, "status": "open", "started": 0, "read": 0, "busy": False, "user": "local", "routing": None,
        "stopped": None,
    }


class SessionPort:
    """What a node run of the session is given: the session's facts and transcript, its unit entries, and the person as
    the session records them. Each change it makes is saved."""

    def __init__(self, state: dict, store: SessionStore, session_id: str, person: Person, inbox: bool = False):
        self.state, self._store, self.session_id = state, store, session_id
        self.inbox = inbox   # the person's replies are the session's inbox, read in order: each is counted in `read`
        self.left = asyncio.Event()   # set when the person has gone
        self.replaying = False   # set while a unit in flight is resumed: what it tells again is not added again
        self.recorded: dict[str, dict] = {}   # by thread: the outputs a node run that ended set while it ran (NODE-9)
        self.labels: list[str] = []   # every run of the session in this process, its sequences' included (SCOPE-7)
        self.failures: list[dict] = []
        self.run_dirs: set[Path] = set()   # the run directories its runs used, its sequences' included (design §3.5)
        self.lock = asyncio.Lock()   # the session's person lock: one question at a time, its own runs only (RT-4)
        self.person = RecordingPerson(person, self)

    @property
    def facts(self) -> dict:
        return self.state["facts"]

    @property
    def transcript(self) -> list:
        return self.state["transcript"]

    def save(self) -> None:
        self._store.save(self.session_id, self.state)

    def unit(self, thread: str) -> dict | None:
        return self.state["units"].get(thread)

    def save_unit(self, thread: str, entry: dict) -> None:
        self.state["units"][thread] = entry
        self.save()

    def pending(self, thread: str, question: str | None) -> None:
        """The question the node run on `thread` waits on, or None once it is answered (ST-1)."""
        entry = self.state["units"].get(thread)
        if entry is not None:
            entry["pending"] = question
            self.save()

    def add(self, entry: dict) -> None:
        """Add a transcript entry and save. While a unit replays, a text equal to one of the last things told together (the
        agent entries that end with the last one) is not added again: a unit ending again tells its shown outputs and its
        reason again, in the order it told them (design §3.6, SHOW-2). The first entry that is added ends the replay."""
        if self.replaying and "agent" in entry and entry["agent"] in self._last_told():
            return
        self.replaying = False
        self.transcript.append(entry)
        self.save()

    def todo(self, entry: dict) -> None:
        """Add a work list's change as a `todo` entry and save, unless the same call added it before (its `op`): a call
        replayed after a crash adds no second entry (WL-9). It does not end a replay: every reader of the conversation
        looks past it."""
        if any(e["todo"]["op"] == entry["op"] for e in self.transcript if "todo" in e):
            return
        self.transcript.append({"todo": entry})
        self.save()

    def last(self) -> int:
        """The index of the last transcript entry that is not a `todo` entry; -1 when there is none."""
        return next((i for i in range(len(self.transcript) - 1, -1, -1) if "todo" not in self.transcript[i]), -1)

    def tail(self) -> dict | None:
        """The last transcript entry that is not a `todo` entry, or None."""
        last = self.last()
        return None if last < 0 else self.transcript[last]

    def _last_told(self) -> list[str]:
        told, entries = [], (e for e in reversed(self.transcript) if "todo" not in e)
        for e in entries:   # past what came after the last thing told
            if "agent" in e:
                told.append(e["agent"])
                break
        for e in entries:   # and the things told just before it
            if "agent" not in e:
                break
            told.append(e["agent"])
        return told

    async def node_ended(self, thread: str, node: str, inputs: dict, result: UnitResult, recorded: dict, outputs: tuple[str, ...]) -> None:
        """The one completion path of every node run of the session, top-level, in a sequence or in a fragment (plan review
        A4): tell the person what the model had no turn to say (CTL-8, NODE-9), add the node's transcript entry, keep what
        it recorded for the session's merge, and drop its unit entry. Exit handling and merging facts are the caller's."""
        if result.reason == HarnessReason.INVALID_OUTPUT:
            errors = "; ".join(result.detail.get("errors", ()))
            await self.person.tell(f"`{node}` could not finish: its outputs did not match its output schema: {errors}")
        own = result.outputs.get("reason")
        if own is not None and (result.exit == FAILED or "reason" not in outputs):
            await self.person.tell(f"`{node}` ended `{result.exit}`: {own}")
        entry = {"node": node, "inputs": dict(inputs), "outcome": result.exit}
        if result.exit == FAILED and (result.reason or own):
            entry["reason"] = str(result.reason or own)
        self.add(entry)
        self.recorded[thread] = dict(recorded)
        self.state["units"].pop(thread, None)


class RecordingPerson:
    """The person as the session sees them: what they are told and asked, and what they say, goes into the transcript and
    is saved before it is put to them (SS-3). A None from `ask` or `hear` is a person who has gone: the session waits
    (SS-5).

    A message the person sent is delivered in the save that adds its entry and counts it read. While the session replays,
    the first question or turn is given the last user entry again, with nothing added: it was delivered before the process
    stopped, to the consumer that now asks again (runtime design §3.3)."""

    def __init__(self, person: Person, port: SessionPort):
        self._person, self._port = person, port

    async def tell(self, text: str) -> None:
        self._port.add({"agent": text})
        await self._person.tell(text)

    async def tell_saved(self, texts: tuple[str, ...]) -> None:
        """Tell `texts`, added to the transcript in one save with what the caller changed in the state: a stop and its
        notice are saved together (PF-3)."""
        self._port.transcript.extend({"agent": text} for text in texts)
        self._port.save()
        for text in texts:
            await self._person.tell(text)

    async def ask(self, question: Question) -> str:
        about = {"node": question.node, "number": question.number, "inputs": dict(question.inputs)}
        self._port.add({"agent": question.text, "question": about})
        delivered = self._delivered()
        return delivered if delivered is not None else self._heard(await self._person.ask(question))

    async def hear(self) -> str:
        delivered = self._delivered()
        return delivered if delivered is not None else self._heard(await self._person.hear())

    async def go_ahead(self) -> str:
        """The person's go-ahead after a stop (PF-4): the next message, marked in the transcript as a go-ahead, and taken
        in the same save that adds it."""
        return self._heard(await self._person.hear(), go_ahead=True)

    def _delivered(self) -> str | None:
        """The message delivered before the process stopped, given again to the first question or turn while replaying. A
        go-ahead is never given to another consumer (PF-4)."""
        port = self._port
        last = port.tail() or {}
        if port.replaying and "user" in last and not last.get("go_ahead"):
            port.replaying = False
            return last["user"]
        return None

    def _heard(self, reply: str | None, go_ahead: bool = False) -> str:
        if reply is None:
            self._port.left.set()
            raise SessionWaits()
        if self._port.inbox:
            self._port.state["read"] += 1   # saved with the entry
        entry = {"user": reply}
        if go_ahead:
            self._port.state["stopped"]["go_ahead"] = True   # saved with the entry
            entry["go_ahead"] = True
        self._port.add(entry)
        return reply


class WaitingServers:
    """A run's tool servers in a session (TOOL-11f): a call to a server that cannot be reached does not end the run. The
    person is told, with the server and the tool named, and any reply makes the same call again, until it works or the
    person has gone (SS-5). The model sees only the result that came in the end."""

    def __init__(self, inner: ToolSource, person: Person):
        self._inner, self._person = inner, person

    async def tools(self) -> tuple[ToolSpec, ...]:
        return await self._inner.tools()

    async def call(self, name: str, args: dict, state: dict) -> object:
        while True:
            try:
                return await self._inner.call(name, args, state)
            except ToolServerError as e:
                await self._person.tell(f"The {e}. Reply when it is put right, and the call will be made again.")
                await self._person.hear()

    async def close(self) -> None:
        await self._inner.close()


class Session:
    """One session of the person's (design §3.3): its loop over their turns, run in one `_Run` of the harness for its
    length (TOOL-15), with its state saved through `store` as it changes."""

    def __init__(
        self, harness: Harness, session_id: str, state: dict, store: SessionStore, person: Person, inbox: bool = False,
    ):
        self._h, self.id, self.state = harness, session_id, state
        defaults = (("read", 0), ("busy", False), ("user", "local"), ("routing", None), ("stopped", None))
        for key, value in defaults:   # a state saved before these were kept
            state.setdefault(key, value)
        self.port = SessionPort(state, store, session_id, person, inbox)
        self.dir = harness.runs / session_id
        self.port.run_dirs.add(self.dir)
        self._routed = 0

    async def run(self, name: str | None) -> SessionResult:
        """A new session: entered at `name` by code (GW-4a), or opened with the greeting and the menu (GW-6a, GW-8)."""
        return await self._session(lambda run: self._open(run, name))

    async def resume(self) -> SessionResult:
        return await self._session(self._resume)

    async def _session(self, first: Callable[[_Run], Awaitable[None]]) -> SessionResult:
        h, start = self._h, now()
        run = await h.begin(self.dir, session=self.port)
        rests = False
        try:
            self.state["busy"] = True   # saved now: a process that dies from here on leaves it set (runtime design §3.3)
            self.port.save()
            try:
                step = first
                while True:
                    try:
                        await step(run)
                        await self._loop(run)
                        break
                    except SessionStopped as e:   # a provider's failure: told, then the go-ahead is heard (PF-3)
                        await self._stop(e.reason)
                        step = self._resume
            except SessionWaits:   # the person has gone: the session is saved and waits for them (SS-5)
                pass
            rests = True
        finally:
            if rests:
                self.state["busy"] = False
            self.port.save()
            await run.end()
        if rests:   # a resting session holds no open files (runtime design §3.5)
            await h.release(self.port.run_dirs)
        state = "ended" if self.state["status"] == "ended" else "waiting"
        record = session_record(
            params=h.params, settings_files=h.settings_files, backend=h.backend_name, attended=h.attended, start=start,
            end=now(), failures=self.port.failures, events=h.hub.record(), labels=self.port.labels, session_id=self.id,
            end_state=state, facts=self.state["facts"],
        )
        return SessionResult(self.id, state, dict(self.state["facts"]), record, self.dir)

    async def _stop(self, reason: str) -> None:
        """The session's work stopped (PF-2, PF-3): the stop is saved with its notice, and it ends any replay, so that the
        same reason told again is told."""
        self.port.replaying = False
        self.state["stopped"] = {"reason": reason, "go_ahead": False}
        await self.port.person.tell_saved((reason, STOPPED))

    async def failed(self, error: Exception, recovery: bool) -> None:
        """The session's task raised `error` (PF-6): the person is told. A task that was not a recovery leaves the session
        busy, for recovery (runtime design §3.3); a recovery that raised makes it wait for a go-ahead, not busy."""
        text = f"The session stopped on an error: {type(error).__name__}: {error}."
        if recovery:   # it rests: it holds no open files (runtime design §3.5)
            self.state["busy"] = False
            await self._stop(text)
            await self._h.release(self.port.run_dirs)
            return
        self.port.replaying = False
        await self.port.person.tell(text)

    # --- the loop ------------------------------------------------------------------------------------------------------

    async def _open(self, run: _Run, name: str | None) -> None:
        if name is not None:
            await self._enter(run, name, {}, None)
            return
        if self._h.instance.topology.greeting:
            await self.port.person.tell(self._h.instance.topology.greeting)
        await self._menu()

    async def _loop(self, run: _Run) -> None:
        """Each turn of the person's: a menu item entered by code, or anything else routed (design §3.3)."""
        while self.state["status"] != "ended":
            reply = await self.port.person.hear()
            if self.state["menu_waiting"]:
                item = self._chosen(reply)
                if item is not None:
                    await self._enter(run, item.name, {}, None)
                    continue
                self.state["menu_waiting"] = False
                self.port.save()
            await self._route(run)

    async def _menu(self) -> None:
        menu = self._h.instance.topology.menu
        if not menu:
            return
        self.state["menu_waiting"] = True
        await self.port.person.tell("\n".join([MENU, *(f"{n}. {item.label}" for n, item in enumerate(menu, 1))]))

    def _chosen(self, reply: str) -> MenuItem | None:
        """The menu item a reply names: its number, or its label compared without case (GW-8)."""
        said = reply.strip().casefold()
        for n, item in enumerate(self._h.instance.topology.menu, 1):
            if said in (str(n), item.label.casefold()):
                return item
        return None

    async def _route(self, run: _Run, turn: int | None = None) -> None:
        """The routing run (SCOPE-6): handed the transcript before the person's turn, and opened with that turn: the last
        entry that is not a `todo` entry, or `turn`, the turn a stopped routing run was routing (PF-4)."""
        h = self._h
        self._routed += 1
        label = f"{ROUTING}#{self._routed}"
        run.labels.append(label)
        transcript = self.port.transcript
        turn = self.port.last() if turn is None else turn
        resources = run.resources
        guide = resources.read("GATEWAY.md") if resources.exists("GATEWAY.md") else None
        instructions, tools, parts = make_routing_brief(h.instance, guide)
        policy = RoutingPolicy(
            label=label, topology=h.instance.topology, instructions=instructions, tools=tools,
            handover=transcript_handover(transcript[:turn]), opening=transcript[turn]["user"], facts=self.state["facts"],
            check=run.check_node, person=self.port.person, events=h.hub,
        )
        h.hub.emit(NodeStarted(label, ROUTING, parts, tuple(spec.name for spec in tools)))

        async def start(node, inputs, thread):
            return policy

        unit = Unit(ROUTING, {}, "start", f"{self.id}/r{self._routed}", start, run.declared, h.hub, h.instance.topology, run.call)
        self.state["routing"] = turn
        self.port.save()
        try:
            result = await h.recorded(None, run, boundary=True).run_node(unit)
        except SessionWaits:   # the person has gone mid-routing: their reply is a turn of its own, as before (SS-5)
            self.state["routing"] = None
            raise
        self.state["routing"] = None
        self.port.save()
        if result.exit == ENTERED:
            entered = result.outputs
            await self._enter(run, entered["name"], entered["inputs"], entered["checked"])

    async def _enter(self, run: _Run, name: str, inputs: dict, checked: dict | None) -> None:
        """Start what a menu item, the command line or the routing run named: a name that is both is the sequence
        (SEQ-12), unless the sequence is link-only (SEQ-15). `checked` holds what the routing run's checks wrote; None,
        when the checks are still to be made, when the node starts."""
        if entered_sequence(self._h.instance.topology, name) is not None:
            await self._sequence(name, inputs)
        else:
            await self._node(run, name, inputs, checked)

    async def _sequence(self, name: str, inputs: dict) -> None:
        """A sequence of the session: a run of its own, journalled, which starts from the inputs it was entered with and
        not from the session facts (SS-9). Its node runs are session node runs (design §3.10)."""
        self.state["menu_waiting"] = False
        run_id = new_run_id(name)
        self.state["sequence"] = {"run_id": run_id, "backend": self._h.backend_name, "name": name, "inputs": dict(inputs)}
        self.port.save()
        result = await self._h.sequence(run_id, lambda m: m.start(run_id, name, dict(inputs)), session=self.port)
        await self._sequence_ended(result)

    async def _sequence_ended(self, result: SequenceResult) -> None:
        """The declared outputs its steps returned are merged, in the order they ended (SS-10), and the session returns to
        routing (GW-3, amended 2026-11-16)."""
        entered = self.state["sequence"]
        self.state["facts"].update(result.outputs)
        self.state["sequence"] = None
        self.port.add({"sequence": entered["name"], "inputs": entered["inputs"], "end": result.end})
        await self._menu()

    async def _node(self, run: _Run, name: str, inputs: dict, checked: dict | None) -> None:
        waited = self.state["menu_waiting"]
        self.state["menu_waiting"] = False
        self.state["started"] += 1
        thread = f"{self.id}/{self.state['started']}"
        entry = {"node": name, "inputs": dict(inputs), "backend": run.backend_name}
        if checked is not None:
            entry["checked"] = dict(checked)
        self.state["units"][thread], self.state["node"] = entry, thread
        self.port.save()
        result = await self._h.recorded(run.backend_name, run, boundary=True).run_node(run.unit(name, inputs, "start", thread))
        await self._ended(thread, name, result, waited)

    async def _ended(self, thread: str, name: str, result: UnitResult, waited: bool = False) -> None:
        """After a top-level node run: its facts merged (ST-2, NODE-9), then its exit handling (GW-3, Q1). A node whose
        checks refused it did not run: the person is told why, and the menu waits as it did (GW-4b)."""
        port, state = self.port, self.state
        state["node"] = None
        if thread in state["units"]:   # it did not start: `node_ended` was not reached
            entry = state["units"].pop(thread)
            message = result.detail.get("message") or result.detail.get("detail")
            if message:
                await port.person.tell(message)
            if result.reason == HarnessReason.PRECONDITION_UNMET:
                state["menu_waiting"] = waited
                port.save()
                return
            port.add({"node": name, "inputs": entry["inputs"], "outcome": result.exit,
                      **({"reason": str(result.reason)} if result.exit == FAILED and result.reason else {})})
        declared = self._h.instance.nodes[name].contract.outputs
        state["facts"].update(port.recorded.pop(thread, {}))
        state["facts"].update({k: v for k, v in result.outputs.items() if k in declared})
        if self._h.instance.topology.exits.get(result.exit, "route") == "end":
            state["status"] = "ended"
            port.save()
            return
        port.save()
        await self._menu()

    # --- resuming ------------------------------------------------------------------------------------------------------

    async def _resume(self, run: _Run) -> None:
        """Carry on from where the session stopped (design §3.5). A session stopped by a provider's failure first hears
        the person's go-ahead (PF-3, PF-4)."""
        state, port = self.state, self.port
        stopped = state["stopped"]
        replay = stopped is None   # after a go-ahead nothing is replayed: what is told is new, and "go" answers nothing
        if stopped is not None:
            if not stopped["go_ahead"]:
                await port.person.go_ahead()
            state["stopped"] = None   # the stop is over: the work starts again from here (PF-4)
            port.save()
        tail = port.tail()
        if state["routing"] is not None:   # a routing run that did not finish: the same turn is routed again
            port.replaying = replay
            await self._route(run, state["routing"])
        elif state["sequence"] is not None:   # resumed by its journal, every unit on the backend it started with (ST-4)
            sequence = state["sequence"]
            run_id = sequence["run_id"]
            port.replaying = replay
            result = await self._h.sequence(
                run_id, lambda m: m.resume(run_id), session=port, backend=sequence["backend"],
            )
            await self._sequence_ended(result)
        elif state["node"] is not None:   # a unit in flight: continued on its thread, on the backend that started it (SS-11)
            thread = state["node"]
            entry = state["units"][thread]
            port.replaying = replay
            unit = run.unit(entry["node"], entry["inputs"], "continue", thread)
            result = await self._h.recorded(entry["backend"], run, boundary=True).run_node(unit)
            await self._ended(thread, entry["node"], result)
        elif state["menu_waiting"]:
            port.replaying = replay
            await self._menu()
        elif tail is not None and "user" in tail and not tail.get("go_ahead"):   # routing stopped before it entered anything
            await self._route(run)
        elif tail is not None and "agent" in tail:
            port.replaying = True
            await port.person.tell(tail["agent"])
