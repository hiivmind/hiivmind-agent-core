"""Sessions driven by messages (runtime design §3.3): the person a session task runs a session with reads the session's
inbox, and one task per busy session runs it until no message comes for the idle time, when the session rests."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from agent_core.contracts.facade import SessionResult
from agent_core.contracts.person import Question
from agent_core.contracts.store import SessionStore
from agent_core.core.session import Session

if TYPE_CHECKING:
    from agent_core.core.facade import Harness


class InboxPerson:
    """The person as a session task sees them: each question or turn takes the next message of the inbox, from `start`,
    waiting up to `idle` seconds for one; None when none comes, or none is left once the person has left. What they are
    told is kept in the transcript only."""

    def __init__(self, store: SessionStore, session_id: str, start: int, idle: float):
        self._store, self._id, self._next, self._idle = store, session_id, start, idle
        self._arrived = asyncio.Event()
        self.left = False
        self.listening = False   # waiting for a message

    async def tell(self, text: str) -> None:
        pass

    async def ask(self, question: Question) -> str | None:
        return await self._message()

    async def hear(self) -> str | None:
        return await self._message()

    def arrived(self) -> None:
        self.listening = False   # no longer waiting: a front end shows no prompt for the message just sent
        self._arrived.set()

    def leave(self) -> None:
        self.left = True
        self._arrived.set()

    async def _message(self) -> str | None:
        while True:
            self._arrived.clear()
            messages = self._store.messages(self._id, self._next)
            if messages:
                self._next += 1
                return messages[0]
            if self.left:
                return None
            self.listening = True
            try:
                await asyncio.wait_for(self._arrived.wait(), self._idle)
            except TimeoutError:
                return None
            finally:
                self.listening = False


class SessionTasks:
    """At most one task per session in this process. A task claims its session, runs it (from its start if it never ran,
    else resumed) until it rests or ends, and runs it again while unread messages remain; it releases the claim when it
    ends. A session that raises is told what it raised. It stays busy, for recovery (design §3.3), and `settle` raises
    what it raised; a recovery that raises waits for a go-ahead instead, and is not raised (PF-6)."""

    def __init__(self, harness: Harness, store: SessionStore):
        self._h, self._store = harness, store
        self._tasks: dict[str, asyncio.Task] = {}
        self._persons: dict[str, InboxPerson] = {}
        self._live: dict[str, dict] = {}   # the state a task's session holds, read while it runs
        self._ended: dict[str, SessionResult | Exception] = {}   # each session's last run in this process
        self._gone: set[str] = set()   # sessions whose person has left: each rests at its next turn with no message

    def running(self, session_id: str) -> bool:
        return session_id in self._tasks

    def state(self, session_id: str) -> dict | None:
        return self._live.get(session_id)

    def listening(self, session_id: str) -> bool:
        person = self._persons.get(session_id)
        return person is not None and person.listening

    def start(self, session_id: str, recovery: bool = False) -> None:
        """Start the session's task, or wake the one it has. `recovery`: `recover()` starts it for a session a process left
        busy; the task's first run is then a recovery (PF-6)."""
        if session_id in self._tasks:
            person = self._persons.get(session_id)
            if person is not None:
                person.arrived()
            return
        self._tasks[session_id] = asyncio.create_task(self._run(session_id, recovery), name=session_id)

    async def _run(self, session_id: str, recovery: bool) -> None:
        store = self._store
        try:
            if not store.claim(session_id):
                return   # another process runs it (R1)
            while True:
                state = store.load(session_id)
                assert state is not None   # a task is started only for a saved session
                never = not state["transcript"] and state["node"] is None and state["sequence"] is None
                person = InboxPerson(store, session_id, state.get("read", 0), self._h.idle)
                if session_id in self._gone:
                    person.leave()
                session = Session(self._h, session_id, state, store, person, inbox=True)
                self._persons[session_id], self._live[session_id] = person, session.state
                try:   # a session that never ran is entered where it was opened, even after a crash (final review 2)
                    result = await (session.run(state.get("enter")) if never else session.resume())
                except Exception as e:   # told; a recovery's is handled, not raised again (PF-6)
                    await session.failed(e, recovery)
                    if recovery:
                        self._ended.pop(session_id, None)
                    else:
                        self._ended[session_id] = e
                    return
                recovery = False   # a later run, for messages that came while it rested, is not a recovery
                self._ended[session_id] = result
                if result.state == "ended" or not store.messages(session_id, session.state["read"]):
                    return   # it rests; a message that came after its last wait was read on the line above
        finally:
            self._persons.pop(session_id, None)
            self._live.pop(session_id, None)
            self._tasks.pop(session_id, None)
            store.release(session_id)

    async def settle(self, session_id: str | None = None) -> SessionResult | None:
        """Tell every session (or the one named) that its person has gone, and wait for each to rest or end. The named
        session's last result is returned, and what it raised is raised; with none named, the first a task raised."""
        names = list(self._tasks) if session_id is None else [session_id]
        self._gone.update(names)
        try:
            for name in names:
                person = self._persons.get(name)
                if person is not None:
                    person.leave()
            waiting = [self._tasks[name] for name in names if name in self._tasks]
            await asyncio.gather(*waiting, return_exceptions=True)
        finally:
            self._gone.difference_update(names)
        if session_id is not None:
            ended = self._ended.get(session_id)
            if isinstance(ended, Exception):
                del self._ended[session_id]   # raised once
                raise ended
            return ended
        for name, ended in list(self._ended.items()):   # those that raised before this was called too
            if isinstance(ended, Exception):
                del self._ended[name]
                raise ended
        return None

    async def close(self) -> None:
        """Stop every task: each session is saved as it stands and stays busy, for recovery. A task stopped before it
        began still holds the claim `send` or `recover` took for it: each is released."""
        names, tasks = list(self._tasks), list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for name in names:
            self._store.release(name)
