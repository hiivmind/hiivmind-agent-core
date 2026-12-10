"""Where a session's state is kept between units and across processes (ST-4, P25), with its inbox and the claim of the
process that runs it (design §3.3). Standard library only."""

from typing import Protocol


class SessionStore(Protocol):
    def load(self, session_id: str) -> dict | None: ...   # None: the store holds no session of that id
    def save(self, session_id: str, state: dict) -> None: ...   # the whole state, replacing the last saved one
    def sessions(self) -> list[str]: ...   # the ids with a saved state, sorted
    def append(self, session_id: str, text: str) -> int: ...   # the message's index from 0, durable when it returns
    def messages(self, session_id: str, start: int) -> list[str]: ...   # the messages from index `start` on
    def claim(self, session_id: str) -> bool: ...   # False: another process holds the session
    def release(self, session_id: str) -> None: ...   # what this process claimed; a process that ends holds nothing
