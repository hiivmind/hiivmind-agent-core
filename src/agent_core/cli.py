"""The command line, a client of the facade (FAC-4).

`agent-core job <instance.yaml> <sequence>` (JOB-14). Exit 0: the sequence ended `done` or `stopped`; 1: it ended
`failed` or the run raised; 2: the run could not start (JOB-17).

`agent-core run <instance.yaml> [NAME]` opens a session at the terminal, and `--resume SESSION_ID` carries one on
(RUN-1): each line typed is put in the session's inbox, and the transcript is printed as it grows (runtime design §3.4,
RT-7). Sessions a process left busy are carried on first (Q1). Exit 0: the session ended, or is saved and waits; 1: it
raised, or its record cannot be written; 2: it could not start.
"""

import argparse
import asyncio
import sys
import threading
from collections.abc import Callable, Sequence
from pathlib import Path

import agent_core


def _param(text: str) -> tuple[str, str]:
    key, equals, value = text.partition("=")
    if not equals or not key:
        raise argparse.ArgumentTypeError(f"`{text}` is not KEY=VALUE")
    return key, value


def _rerun_from(text: str) -> tuple[str, int]:
    run_id, colon, step = text.rpartition(":")
    if not colon or not run_id or not step.isdigit():
        raise argparse.ArgumentTypeError(f"`{text}` is not RUN_ID:STEP")
    return run_id, int(step)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agent-core")
    commands = parser.add_subparsers(dest="command", required=True)
    job = commands.add_parser("job", help="run a sequence of an instance")
    job.add_argument("instance", type=Path, help="the instance.yaml")
    job.add_argument("name", help="a sequence of the topology")
    job.add_argument("--settings", action="append", default=[], type=Path, metavar="FILE", help="a settings file; repeatable")
    job.add_argument("--param", action="append", default=[], type=_param, metavar="KEY=VALUE", help="a setting; repeatable")
    job.add_argument("--no-ask", action="store_true", help="a question ends the node run even when a person is at the terminal")
    job.add_argument("--backend", help="the backend, instead of the instance's")
    job.add_argument("--run-dir", type=Path, help="default: <instance directory>/runs/<run id>/")
    job.add_argument("--input", action="append", default=[], type=_param, metavar="KEY=VALUE", help="a fact the sequence starts with; repeatable")
    again = job.add_mutually_exclusive_group()
    again.add_argument("--resume", metavar="RUN_ID", help="continue the sequence run RUN_ID from the steps that finished")
    again.add_argument("--rerun-from", type=_rerun_from, metavar="RUN_ID:STEP", help="a new run: RUN_ID's steps before STEP are replayed, the rest run")
    run = commands.add_parser("run", help="open a session with the person at the terminal")
    run.add_argument("instance", type=Path, help="the instance.yaml")
    run.add_argument("name", nargs="?", help="a node or a sequence to start in; default: the greeting and the menu")
    run.add_argument("--settings", action="append", default=[], type=Path, metavar="FILE", help="a settings file; repeatable")
    run.add_argument("--param", action="append", default=[], type=_param, metavar="KEY=VALUE", help="a setting; repeatable")
    run.add_argument("--backend", help="the backend, instead of the instance's")
    run.add_argument("--resume", metavar="SESSION_ID", help="carry on the session SESSION_ID where it stopped")
    return parser


async def _job(args: argparse.Namespace) -> int:
    attended = sys.stdin is not None and sys.stdin.isatty() and not args.no_ask  # JOB-6
    run_dir = args.run_dir.resolve() if args.run_dir is not None else None
    runs = run_dir.parent if run_dir is not None else None
    run_id = args.resume or (run_dir.name if run_dir is not None else agent_core.new_run_id(args.name))
    try:
        async with agent_core.open(
            args.instance, backend=args.backend, settings=args.settings, params=dict(args.param),
            person="terminal" if attended else "printer", runs=runs, resume=args.resume,   # SHOW-2: shown outputs printed
        ) as harness:
            if harness.todo_display != "off":   # each change of a node's todo list, as it comes (WL-9)
                harness.events.listen(_show_changes(harness.todo_display))
            if args.rerun_from:
                print(f"run {run_id} (from {args.rerun_from[0]}, step {args.rerun_from[1]})", flush=True)
                result = await harness.sequences.rerun(*args.rerun_from, new_run_id=run_id, name=args.name, run_dir=run_dir)
            else:
                print(f"run {run_id}", flush=True)
                if args.resume:
                    result = await harness.sequences.resume(args.resume, name=args.name, run_dir=run_dir)
                else:
                    result = await harness.sequences.run(args.name, dict(args.input), run_id=run_id)
    except agent_core.RunCannotStart as e:
        print(f"error: {e}", flush=True)
        return 2
    if result.end == "failed":
        print(f"error: sequence `{args.name}` ended failed: {result.summary}", flush=True)
    elif isinstance(result.summary, str):
        print(result.summary, flush=True)
    try:  # the record is written whole or not at all, and a value it cannot hold is named (Q7)
        (result.run_dir / "record.json").write_text(result.record.to_json())
    except (TypeError, OSError) as e:
        print(f"error: the run record of `{result.run_id}` cannot be written: {e}", flush=True)
        return 1
    return 1 if result.end == "failed" else 0


def _show_changes(level: str) -> Callable[[object], None]:
    """A listener that prints each change of a todo list at `level`, as it comes."""

    def show(event: object) -> None:
        if isinstance(event, agent_core.WorkListChanged):
            for line in agent_core.displayed(vars(event), level):
                print(line, flush=True)

    return show


class _Shown:
    """What the person has been shown of a session's transcript: what the agent said, each question with its unit's label,
    each change of a todo list at the `TODO_DISPLAY` level, and `> ` when the session waits for them. What they typed is on
    their terminal already."""

    def __init__(self, sessions, session_id: str, after: int, level: str = "off"):
        self._sessions, self._id, self.after, self._level = sessions, session_id, after, level
        self.prompted = False

    def show(self) -> str:
        """Print what was added since the last call; the session's status."""
        entries, status = self._sessions.read(self._id, self.after)
        self.after += len(entries)
        for entry in entries:
            if "question" in entry:
                about = entry["question"]
                self._print(f"[{agent_core.Question(entry['agent'], **about).label}] {entry['agent']}")
            elif "agent" in entry:
                self._print(entry["agent"])
            elif "todo" in entry:
                for line in agent_core.displayed(entry["todo"], self._level):
                    self._print(line)
        if status == "listening":
            self.prompt()
        return status

    def prompt(self) -> None:
        if not self.prompted:
            print("> ", end="", flush=True)
            self.prompted = True

    def _print(self, text: str) -> None:
        print(text, flush=True)
        self.prompted = False

    async def follow(self) -> None:
        while True:
            self.show()
            await asyncio.sleep(0.1)


def _typed(loop: asyncio.AbstractEventLoop, lines: asyncio.Queue) -> None:
    """Each line typed, then None at the end of input. A thread of its own that does not keep the process alive: a
    session that ends does not wait for the next line."""
    for line in iter(sys.stdin.readline, ""):
        loop.call_soon_threadsafe(lines.put_nowait, line.removesuffix("\n"))
    loop.call_soon_threadsafe(lines.put_nowait, None)


async def _terminal(sessions, session_id: str, after: int, level: str = "off"):
    """Put each line typed in the session's inbox while printing what it says, until the input ends or the session does;
    then every session in the process is told its person has gone, and rests (runtime design §3.3): the session's result,
    or None when no task ran it in this process. What a session raised is raised."""
    shown, lines = _Shown(sessions, session_id, after, level), asyncio.Queue()
    threading.Thread(target=_typed, args=(asyncio.get_running_loop(), lines), daemon=True).start()
    status = None
    while (now := shown.show()) != "ended":
        if now == "resting" and status != "resting":
            await sessions.settle(session_id)   # raises what its task raised, if it did not rest of itself
        status = now
        try:
            line = await asyncio.wait_for(lines.get(), 0.1)
        except TimeoutError:
            continue
        if line is None:
            break
        shown.prompted = False   # the line typed ended the prompt's line
        sessions.send(session_id, line)
    printer = asyncio.ensure_future(shown.follow())
    try:
        result = await sessions.settle(session_id)
        await sessions.settle()
    finally:
        printer.cancel()
    shown.show()
    if result is not None and result.state == "waiting":
        shown.prompt()   # it waits for the person, whose input has ended
    if shown.prompted:
        print(flush=True)
    return result


async def _run(args: argparse.Namespace) -> int:
    session_id = args.resume or agent_core.new_run_id("session")
    try:
        async with agent_core.open(
            args.instance, backend=args.backend, settings=args.settings, params=dict(args.param), person="terminal",
            resume=args.resume,
        ) as harness:
            sessions = harness.sessions
            sessions.recover()
            print(f"session {session_id}", flush=True)
            after = 0
            if args.resume:
                entries, _ = sessions.read(session_id)   # refused: no session
                sessions.open(session_id=session_id)   # refused: it has ended; keeps the settings given now (SET-13)
                said = [n for n, entry in enumerate(entries) if "user" in entry]
                after = said[-1] + 1 if said else 0   # what was said since the person last spoke
            else:
                sessions.open(args.name, session_id=session_id)
            result = await _terminal(sessions, session_id, after, harness.todo_display)
    except agent_core.RunCannotStart as e:
        print(f"error: {e}", flush=True)
        return 2
    if result is None or result.state == "waiting":
        print(f"session {session_id} saved; resume with: agent-core run {args.instance} --resume {session_id}", flush=True)
    if result is None:   # nothing ran: its record is the last run's
        return 0
    try:  # as a job's record is written (RP-6, Q7)
        (result.session_dir / "record.json").write_text(result.record.to_json())
    except (TypeError, OSError) as e:
        print(f"error: the record of session `{session_id}` cannot be written: {e}", flush=True)
        return 1
    return 0


async def _command(args: argparse.Namespace) -> int:
    """The command, and then what the process kept for its runs is ended, whatever the command raised (RT-1)."""
    try:
        return await (_run(args) if args.command == "run" else _job(args))
    finally:
        agent_core.shutdown()


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    return asyncio.run(_command(args))


if __name__ == "__main__":
    sys.exit(main())
