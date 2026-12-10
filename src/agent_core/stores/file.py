"""The `file` store: each session is `session.json` in its own directory, `<runs>/<session id>/` (SS-4), with its inbox
beside it, `inbox.jsonl`, and the lock a process holds while it runs the session, `claim.lock` (design §3.3, §3.5)."""

import fcntl
import json
import os
from pathlib import Path
from typing import IO

from agent_core.contracts.registry import register


@register("store", "file")
class FileStore:
    def __init__(self, runs: Path):
        self._runs = Path(runs)
        self._claims: dict[str, IO[str]] = {}   # session id → the open lock file this process holds

    def _file(self, session_id: str) -> Path:
        return self._runs / session_id / "session.json"

    def load(self, session_id: str) -> dict | None:
        file = self._file(session_id)
        return json.loads(file.read_text()) if file.is_file() else None

    def save(self, session_id: str, state: dict) -> None:
        """Written whole: to a file beside it, then renamed over it, so that a crash leaves the last saved state."""
        file = self._file(session_id)
        text = json.dumps(state, indent=2)   # before anything is written: a value JSON cannot hold changes nothing
        file.parent.mkdir(parents=True, exist_ok=True)
        temporary = file.with_name(f"{file.name}.tmp")
        temporary.write_text(text)
        os.replace(temporary, file)

    def sessions(self) -> list[str]:
        if not self._runs.is_dir():
            return []
        return sorted(entry.name for entry in self._runs.iterdir() if (entry / "session.json").is_file())

    def append(self, session_id: str, text: str) -> int:
        """The message's index, once it is on disk. A last line with no newline was cut off by a crash and never
        acknowledged, whether or not it parses: it is cut away first, so indices stay those that were acknowledged."""
        file = self._runs / session_id / "inbox.jsonl"
        file.parent.mkdir(parents=True, exist_ok=True)
        with open(file, "a+b") as inbox:
            fcntl.flock(inbox, fcntl.LOCK_EX)   # one writer at a time, across processes; released on close
            inbox.seek(0)
            content = inbox.read()
            whole = content[: content.rfind(b"\n") + 1]
            if len(whole) < len(content):
                inbox.truncate(len(whole))
            index = len(_messages(whole))
            inbox.write(json.dumps({"text": text}).encode() + b"\n")
            inbox.flush()
            os.fsync(inbox.fileno())
        return index

    def messages(self, session_id: str, start: int) -> list[str]:
        file = self._runs / session_id / "inbox.jsonl"
        return _messages(file.read_bytes())[start:] if file.is_file() else []

    def claim(self, session_id: str) -> bool:
        """True if this process holds the session, now or already; False if another does. The lock goes with the
        process, so one that dies holds nothing."""
        if session_id in self._claims:
            return True
        file = self._runs / session_id / "claim.lock"
        file.parent.mkdir(parents=True, exist_ok=True)
        lock = open(file, "a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            return False
        self._claims[session_id] = lock
        return True

    def release(self, session_id: str) -> None:
        lock = self._claims.pop(session_id, None)
        if lock is not None:
            lock.close()


def _messages(content: bytes) -> list[str]:
    """Each whole line's message; a line that does not parse, cut off by a crash, is none."""
    texts = []
    for line in content.split(b"\n")[:-1]:   # the part after the last newline is not a whole line
        try:
            texts.append(json.loads(line)["text"])
        except ValueError:
            continue
    return texts
