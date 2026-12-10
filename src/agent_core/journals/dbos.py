"""The `dbos` journal: the walk of a sequence run is one DBOS workflow and each step a DBOS step (design §4.7).

DBOS is one per process (runtime design §3.1, RT-1). The first sequence a process runs launches it: under an executor id
of its own, so that starting a process never recovers a run it does not name (RESUME-4), and listening only to a queue of
its own, so that a run it resumes or re-runs is run here, with this process's settings and tools, and by no other
process sharing the journal. It stays launched until `DbosJournal.shutdown()`, which `agent_core.shutdown()` calls when
the process ends: destroying it sooner shuts the thread pool the event loop's default executor uses.

DBOS is launched from the loop the first sequence runs on, and runs a resumed or re-run workflow on that loop, where the
run's tools and drivers live (tests/journals/test_dbos.py checks it).
"""

import importlib.metadata
import secrets
from collections.abc import Awaitable, Callable
from pathlib import Path

from dbos import DBOS, SetWorkflowID

from agent_core.contracts.errors import RunCannotStart
from agent_core.contracts.journal import Walk
from agent_core.contracts.registry import register
from agent_core.contracts.walk import WalkResult

_PROCESS: dict = {}   # once launched: the journal `file`, the `app` and the `queue` of this process's DBOS
_WALKS: dict[str, Walk] = {}   # by run id: DBOS records a workflow's arguments, so the workflow finds its walk here


def _awaited(call: Callable[[], Awaitable[object]]) -> Callable[[], Awaitable[object]]:
    """A coroutine function, so that DBOS awaits `call()` and records its result, not a coroutine."""

    async def awaited() -> object:
        return await call()

    return awaited


class _Reserved:
    def __init__(self, reservation):
        self._reservation = reservation

    async def run(self, name: str, call: Callable[[], Awaitable[object]]) -> object:
        return await self._reservation.run_async({"name": name}, _awaited(call))


class _Steps:
    async def step(self, name: str, call: Callable[[], Awaitable[object]]) -> object:
        return await DBOS.run_step_async({"name": name}, _awaited(call))

    def reserve(self, count: int) -> list[_Reserved]:
        return [_Reserved(DBOS.reserve_step()) for _ in range(count)]


@DBOS.workflow()
async def _sequence(name: str, facts: dict) -> WalkResult:
    return await _WALKS[DBOS.workflow_id](_Steps(), name, facts)


def _version() -> str:
    return importlib.metadata.version("agent-core")


async def _launched(file: Path, app: str) -> str:
    """This process's DBOS, launched on `file` for `app` if it is not yet, and its queue registered if it is not yet; the
    queue's name. A process has one DBOS, so a journal file or an app other than the ones it was launched for cannot start
    a run (plan R1). A registration that failed is made again by the next run: DBOS runs only registered queues."""
    if _PROCESS:
        if (_PROCESS["file"], _PROCESS["app"]) != (file, app):
            raise RunCannotStart(
                f"this process's journal is {_PROCESS['file']} for `{_PROCESS['app']}`; this harness's is {file} for `{app}`"
            )
    else:
        own = secrets.token_hex(6)
        queue = f"agent-core-{own}"
        DBOS(config={
            "name": app,
            "system_database_url": f"sqlite:///{file}",
            "executor_id": f"{app}~{own}",
            "application_version": _version(),
            "log_level": "WARNING",
        })
        DBOS.listen_queues([queue])   # before the launch, as DBOS takes it; the queue is registered after
        DBOS.launch()
        _PROCESS.update(file=file, app=app, queue=queue, registered=False)
    if not _PROCESS["registered"]:
        await DBOS.register_queue_async(_PROCESS["queue"])
        _PROCESS["registered"] = True
    return _PROCESS["queue"]


@register("journal", "dbos")
class DbosJournal:
    """Keeps each step's result in the SQLite file `journal_file`, so that a crashed run can be resumed by its id. One
    per harness; the DBOS it uses is the process's."""

    def __init__(self, journal_file: Path | str, app_name: str):
        self._file, self._app = Path(journal_file).resolve(), app_name

    async def _run(
        self, run_id: str, walk: Walk, go: Callable[[str], Awaitable[WalkResult]], queued: bool = False
    ) -> WalkResult:
        queue = await _launched(self._file, self._app)
        _WALKS[run_id] = walk
        try:
            return await go(queue)
        except BaseException:
            if queued:   # a run left on the queue would run without its walk and fail for good: cancelled, it can be resumed
                await DBOS.cancel_workflow_async(run_id)
            raise
        finally:
            _WALKS.pop(run_id, None)

    async def start(self, run_id: str, walk: Walk, name: str, facts: dict) -> WalkResult:
        async def go(queue: str) -> WalkResult:
            with SetWorkflowID(run_id):
                return await _sequence(name, facts)

        return await self._run(run_id, walk, go)

    async def resume(self, run_id: str, walk: Walk) -> WalkResult:
        async def go(queue: str) -> WalkResult:
            handle = await DBOS.resume_workflow_async(run_id, queue_name=queue)
            return await handle.get_result()

        return await self._run(run_id, walk, go, queued=True)

    async def rerun(self, run_id: str, from_run: str, step: int, walk: Walk) -> WalkResult:
        async def go(queue: str) -> WalkResult:
            with SetWorkflowID(run_id):
                handle = await DBOS.fork_workflow_async(from_run, step, application_version=_version(), queue_name=queue)
            return await handle.get_result()

        return await self._run(run_id, walk, go, queued=True)

    async def sequence(self, run_id: str) -> str | None:
        if not _PROCESS:
            return None
        found = await DBOS.list_workflows_async(workflow_ids=[run_id])
        if not found:
            return None
        args = found[0].input["args"]   # the workflow's own arguments: (sequence name, facts)
        return args[0] if args else None

    async def close(self) -> None:
        """The harness is done with the journal. The process's DBOS stays launched (RT-1)."""

    @classmethod
    def shutdown(cls) -> None:
        """Destroy this process's DBOS, if it was launched: when the process ends, or after a test."""
        if _PROCESS:
            _PROCESS.clear()
            DBOS.destroy()
