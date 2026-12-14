"""`agent-core job` on the fixture instance: start-up mistakes, the exit codes, the run directory, a person at the terminal."""

import json
import os
import re
import subprocess
import sys

import pytest
from cli_support import ALPHA, ASK, ASK_ONE, FIXTURES, PLAIN, REPO, Jobs, read_record

from agent_core.cli import main


@pytest.fixture
def job(tmp_path):
    """`job(name, ...)` runs the command in a subprocess on the fixture instance, with `config/alpha.yaml` as settings
    (the instance needs `CORPUS_REPO`) and the `plain_run` and `ask_one` sequences added."""
    jobs = Jobs(tmp_path, "instance")

    def run(name="plain_run", *, scripts=None, settings=(ALPHA,), with_lines="", **options):
        return jobs(name, scripts={"plain": PLAIN, "asker": ASK, **(scripts or {})}, settings=settings,
                    with_lines=ASK_ONE + with_lines, **options)

    run.jobs = jobs
    return run




def one_line(ran, message):
    """The run could not start: exit 2, `message` the last line printed (a run id may come first), no record."""
    assert ran.code == 2 and ran.out.splitlines()[-1] == message and ran.record == {}


@pytest.mark.parametrize("args,instance_with,message", [
    (["--backend", "nope"], None, "error: no backend `nope`; backends are: langgraph, scripted"),
    ([], "missing: functions:no_such_function",
     'error: instance.yaml: tool "missing": cannot import functions:no_such_function: '
     "ImportError: the module has no function `no_such_function`"),
    ([], "tools__shell: functions:count_words",
     'error: instance.yaml: two tools are named "tools__shell": function functions:count_words and server "tools"')])
def test_a_run_that_cannot_start_exits_two_with_one_line(job, args, instance_with, message):    # TOOL-16, REG-2, JOB-17
    one_line(job(args=args, with_tool=instance_with), message)


def test_missing_settings_exit_two_and_name_the_field_not_a_value(job):                         # SET-3
    one_line(job(settings=()), "error: settings: missing or invalid: CORPUS_REPO")


def test_a_tool_server_that_cannot_be_started_exits_two(job):                                   # R11
    ran = job(replace=("web: {command: python,", "web: {command: no-such-command-xyz,"))
    one_line(ran, 'error: tool server "web" could not be started: no such command "no-such-command-xyz"')


def test_a_name_that_is_not_a_sequence_exits_2_listing_the_sequences(job):                      # JOB-14
    ran = job("no_such_sequence")
    one_line(ran, "error: no sequence `no_such_sequence`; the sequences are: ask_one, plain_run")


def test_a_job_given_an_undeclared_input_says_so_and_exits_2(job):                              # SEQ-14, E5
    one_line(job("ask_one", args=["--input", "form=polars"]), "error: sequence `ask_one` takes no input `form`; it takes: who")


FROZEN = (   # the run id is made in core/record.py (RP-7): its clock is the one frozen
    "import sys; from datetime import datetime, timezone; import agent_core.core.record as record; import agent_core.cli as cli\n"
    "class Frozen:\n    @staticmethod\n    def now(tz=None):\n        return datetime(2026, 11, 14, 1, 2, 3, tzinfo=timezone.utc)\n"
    "record.datetime = Frozen\nsys.exit(cli.main(sys.argv[1:]))\n"
)


def command_in_a_process(tmp_path, args, *, jobs=None, cwd=REPO, name="plain_run", program="import sys; from agent_core.cli import main; sys.exit(main(sys.argv[1:]))"):
    """`main(args)` in a process of its own, on a copy of the fixture instance with the `plain` script; returns the
    finished process and the instance's `instance.yaml`."""
    jobs = jobs or Jobs(tmp_path, "instance")
    yaml = jobs.instance(with_lines=ASK_ONE)
    environment = {**os.environ, "AGENT_CORE_SCRIPTED_SCRIPTS": str(jobs.scripts("x", {"plain": PLAIN}))}
    done = subprocess.run(
        [sys.executable, "-c", program, "job", str(yaml), name, "--settings", str(ALPHA), *args],
        capture_output=True, text=True, cwd=cwd, env=environment, stdin=subprocess.DEVNULL, timeout=300,
    )
    return done, yaml


def test_the_run_directory_defaults_to_runs_name_the_utc_start_and_a_suffix_in_the_instance(tmp_path):
    done, yaml = command_in_a_process(tmp_path, [])
    assert done.returncode == 0, done.stdout + done.stderr
    [made] = (yaml.parent / "runs").glob("plain_run-*")
    assert re.fullmatch(r"plain_run-\d{8}T\d{6}Z-[0-9a-f]{6}", made.name) and (made / "record.json").is_file()
    assert done.stdout == f"run {made.name}\n"                                                  # RESUME-1: printed first


def test_main_returns_the_exit_code_and_takes_the_arguments_of_the_command(tmp_path):
    run = tmp_path / "run"
    done, _ = command_in_a_process(tmp_path, [
        "--param", "CORPUS_NAME=zeta", "--param", "BRANCH_PREFIX=x=y", "--run-dir", str(run), "--backend", "scripted", "--no-ask"])
    record = read_record(run)
    assert done.returncode == 0 and done.stdout == "run run\n"
    assert record["params"] == {"CORPUS_NAME": "zeta", "BRANCH_PREFIX": "x=y"} and record["backend"] == "scripted"
    assert record["attended"] is False and record["run_id"] == "run" and record["end_state"] == "done"


@pytest.mark.parametrize("directory,run_id,record", [(".", "here", "here"), ("sub/run", "run", "here/sub/run")])
def test_a_relative_run_directory_is_resolved_before_its_id_and_parent_are_taken(tmp_path, directory, run_id, record):
    here = tmp_path / "here"
    here.mkdir()
    done, _ = command_in_a_process(tmp_path, ["--run-dir", directory], cwd=here)
    assert done.returncode == 0 and done.stdout == f"run {run_id}\n", done.stdout + done.stderr
    assert read_record(tmp_path / record)["run_id"] == run_id
    assert not list(here.glob("plain_run-*"))                                                   # no second, generated id


def test_a_resumed_step_writes_its_files_into_the_run_directory_asked_for(tmp_path):
    jobs = Jobs(tmp_path, "sequences", FIXTURES / "sequences" / "scripts" / "ok")
    crashed = jobs("refresh", env={"SEQ_CRASH": "verify"})
    assert crashed.code == 3
    output = tmp_path / "output"
    # the fixture's tool is a function: it writes where the environment says, which the test sets to the run's (Q5)
    done = jobs("refresh", args=["--resume", "run", "--run-dir", str(output)], env={"AGENT_CORE_RUN_DIR": str(output)})
    assert done.code == 0 and done.out.startswith("run run\n"), done.out
    assert read_record(output)["run_id"] == "run"
    resumed = [json.loads(line) for line in (output / "calls.jsonl").read_text().splitlines()]   # a tool of the resumed step wrote it
    assert [call["node"] for call in resumed] == ["verify", "publish"]   # the steps the resume ran, and none that finished
    assert [json.loads(line)["node"] for line in (crashed.run_dir / "calls.jsonl").read_text().splitlines()][-1] == "verify"   # the crash's own


@pytest.mark.parametrize("again", [["--resume", "first"], ["--rerun-from", "first:1"], []])
def test_a_name_that_is_not_a_sequence_exits_2_in_every_mode(tmp_path, again):
    jobs = Jobs(tmp_path, "instance")
    done, _ = command_in_a_process(tmp_path, ["--run-dir", str(tmp_path / "first")], jobs=jobs)
    assert done.returncode == 0
    done, _ = command_in_a_process(tmp_path, [*again, "--run-dir", str(tmp_path / "next")], jobs=jobs, name="nope")
    assert done.returncode == 2 and done.stdout.splitlines()[-1] == "error: no sequence `nope`; the sequences are: ask_one, plain_run"
    assert not (tmp_path / "next" / "record.json").exists()


def test_a_param_without_a_value_is_a_usage_error():
    with pytest.raises(SystemExit) as e:
        main(["job", str(FIXTURES / "instance" / "instance.yaml"), "plain_run", "--param", "CORPUS_NAME"])
    assert e.value.code == 2


def test_two_jobs_started_in_the_same_second_do_not_share_a_run_directory(tmp_path):   # review 14
    jobs = Jobs(tmp_path, "instance")
    for _ in range(2):
        done, yaml = command_in_a_process(tmp_path, [], jobs=jobs, program=FROZEN)
        assert done.returncode == 0, done.stdout + done.stderr
    assert len(list((yaml.parent / "runs").glob("plain_run-20261114T010203Z-*"))) == 2


# --- a person at a terminal -------------------------------------------------------------------------------------------


def at_a_terminal(job, *, typed, args=(), files=None):
    """Run `ask_one` with a pseudo-terminal as standard input, typing `typed` into it; its output and its record."""
    import pty

    command, environment, run_dir = job.jobs.command(
        "ask_one", args=["--input", "who=polars", *args], settings=(ALPHA,), with_lines=ASK_ONE,
        scripts={"plain": PLAIN, "asker": ASK}, files=files,
    )
    master, slave = pty.openpty()
    child = subprocess.Popen(
        command, stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=REPO, env=environment
    )
    os.close(slave)
    os.write(master, (typed + "\n").encode())   # typed ahead: the terminal holds it until the run reads
    try:
        out, _ = child.communicate(timeout=300)
    finally:
        os.close(master)
    return out, read_record(run_dir)


def test_a_question_at_a_terminal_is_put_with_its_label_and_answered(job):                      # JOB-6, criterion 20
    out, record = at_a_terminal(job, typed="red")
    assert "[asker#1 polars] Which colour?" in out and record["failures"] == []
    assert record["attended"] is True and (record["end_state"], record["facts"]["colour"]) == ("done", "red")


def test_no_ask_returns_needs_input_even_at_a_terminal(job):
    out, record = at_a_terminal(job, typed="red", args=["--no-ask"])
    assert "[asker#1" not in out                                                               # nothing was put to the terminal
    assert record["attended"] is False and [f["reason"] for f in record["failures"]] == ["needs_input"]
    assert record["failures"][0]["question"] == "Which colour?"


def shown(node: str, output: str) -> dict:
    """The fixture's node file, declaring `shows: [output]`, as `files` takes it."""
    text = (FIXTURES / "instance" / "nodes" / f"{node}.md").read_text()
    return {f"nodes/{node}.md": text.replace("\n---\n", f"\nshows: [{output}]\n---\n", 1)}


def test_an_unattended_job_prints_its_shown_outputs(job):                                       # SHOW-2, E3
    ran = job(files=shown("plain", "done_work"))
    assert ran.code == 0 and ran.out.splitlines()[1:] == ["plain-work"]
    assert ran.record["attended"] is False


def test_an_attended_job_prints_a_shown_output_once(job):                                       # SHOW-2
    out, record = at_a_terminal(job, typed="blue", files=shown("asker", "colour"))
    assert out.count("red") == 1 and out.endswith("red\n") and record["attended"] is True   # after the prompt `> `


# --- the instance's own files, and a start-up mistake -----------------------------------------------------------------

SIBLINGS = {
    "tools/sources.py": "KINDS = ['docs', 'api']\n",
    "tools/status.py": "from .sources import KINDS\n\n\ndef status(state):\n    \"\"\"Say which kinds there are.\"\"\"\n"
                       "    state['done_work'] = ','.join(KINDS)\n    return {'kinds': KINDS}\n",
}
KINDS_NODE = "---\nname: plain\ndescription: Say the kinds.\ninputs: {}\noutputs:\n  done_work: {type: string, description: the kinds}\n" \
             "exits: [done, failed]\nallowed-tools: [status]\n---\n# Plain\n\n## Steps\n\n1. CALL `status`.\n2. EXIT `done`.\n"


def test_an_instances_files_import_each_other_relatively_through_the_command(job, tmp_path):        # review 1, E9
    script = [[["status", {}]], [["exit", {"outcome": "done", "outputs": {"done_work": "docs,api"}}]]]
    command, environment, run_dir = job.jobs.command(
        "plain_run", settings=(ALPHA,), scripts={"plain": script}, with_tool="status: tools.status:status",
        with_lines=ASK_ONE, files={**SIBLINGS, "nodes/plain.md": KINDS_NODE},
    )
    done = subprocess.run(command, capture_output=True, text=True, cwd=tmp_path, env=environment, stdin=subprocess.DEVNULL, timeout=300)
    assert done.returncode == 0 and done.stdout == "run run\n", done.stdout + done.stderr
    assert read_record(run_dir)["facts"]["done_work"] == "docs,api"


def test_an_absolute_sibling_import_does_not_load(job):                                           # E9, RP-3
    absolute = {**SIBLINGS, "tools/status.py": SIBLINGS["tools/status.py"].replace("from .sources", "from tools.sources")}
    ran = job(with_tool="status: tools.status:status", files=absolute)
    assert ran.code == 2 and ran.out == (
        'error: instance.yaml: tool "status": cannot import tools.status:status: '
        "ModuleNotFoundError: No module named 'tools'\n"
    )


def test_a_tool_file_that_fails_to_import_says_why_and_exits_two(job):                          # review 1, 3
    ran = job(with_tool="status: tools.status:status", files={"tools/status.py": "from .nothing import X\n"})
    assert ran.code == 2 and ran.out.count("\n") == 1
    assert ran.out.startswith('error: instance.yaml: tool "status": cannot import tools.status:status: ModuleNotFoundError')
    assert "tools.nothing" in ran.out


def test_a_tool_file_with_a_syntax_error_names_the_tool_and_exits_two(job):                     # review 3
    ran = job(with_tool="status: tools.status:status", files={"tools/status.py": "def status(:\n"})
    assert ran.code == 2 and ran.out.count("\n") == 1 and "Traceback" not in ran.out
    assert ran.out.startswith('error: instance.yaml: tool "status": cannot import tools.status:status: SyntaxError')


@pytest.mark.parametrize("name", ["PUSHH", "corpus_repo"])
def test_an_unknown_param_stops_the_run_before_it_starts(job, name):                            # review 2
    one_line(job(params={name: "false"}), f"error: settings: no setting named `{name}`")


def test_a_param_of_an_instance_without_settings_is_unknown(job):
    ran = job(settings=(), params={"PUSH": "false"}, replace=(
        "settings:\n  class: settings.SpikeSettings\n  files: [config/base.yaml]\n", ""))
    one_line(ran, "error: settings: no setting named `PUSH`")


def test_a_settings_file_that_does_not_exist_exits_two_with_one_line(job, tmp_path):            # review 3
    ran = job(settings=(tmp_path / "nope.yaml",))
    assert ran.code == 2 and ran.out.count("\n") == 1 and "Traceback" not in ran.out
    assert ran.out.startswith("error: settings: ") and "nope.yaml" in ran.out


def test_a_settings_file_that_is_not_yaml_exits_two_with_one_line(job, tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("a: [unclosed\nb: : :\n")
    ran = job(settings=(bad,))
    assert ran.code == 2 and ran.out.count("\n") == 1 and ran.out.startswith("error: settings: ")


@pytest.mark.parametrize("replacement,files,says", [
    ("settings.NoSuchClass", {}, "settings.class `settings.NoSuchClass`: "),
    ("nofile.SpikeSettings", {}, "settings.class `nofile.SpikeSettings`: FileNotFoundError"),
    ("settings.SpikeSettings", {"settings.py": "raise RuntimeError('boom')\n"}, "settings.class `settings.SpikeSettings`: RuntimeError: boom"),
])
def test_a_settings_class_that_cannot_be_loaded_exits_two_with_one_line(job, replacement, files, says):   # review 3
    ran = job(replace=("settings.SpikeSettings", replacement), files=files)
    assert ran.code == 2 and ran.out.count("\n") == 1 and "Traceback" not in ran.out
    assert ran.out.startswith("error: " + says), ran.out


def test_a_param_for_a_secret_setting_is_written_masked(job):                                   # review 7
    code, record = job(params={"GITHUB_TOKEN": "ghp_very_secret", "BRANCH_PREFIX": "mine"})
    assert code == 0 and record["params"] == {"GITHUB_TOKEN": "********", "BRANCH_PREFIX": "mine"}
    assert "ghp_very_secret" not in json.dumps(record)


# --- the run record ---------------------------------------------------------------------------------------------------

STAMPED = """
  stamped:
    description: Stamp the time, then run the plain node.
    checks:
      - {tool: stamp, message: "The stamp did not take."}
    start: plain
    transitions:
      plain: {done: end, failed: end}
"""
STAMPS = "from datetime import datetime, timezone\n\n\ndef stamp(state):\n    state['checked_at'] = datetime.now(timezone.utc)\n    return True\n"


def test_a_record_that_cannot_be_written_exits_one_and_says_why(job):                        # E10, Q7
    ran = job("stamped", with_tool="stamp: stamps:stamp", with_lines=STAMPED, files={"stamps.py": STAMPS})
    last = ran.out.splitlines()[-1]
    assert ran.code == 1 and last.startswith("error: the run record of `"), ran.out
    assert "facts: Object of type datetime is not JSON serializable" in last


def test_a_run_that_raised_still_writes_its_record_and_exits_one(job):                        # Review Focus 5
    ran = job(scripts={"plain": None})   # no script for `plain`: the backend raises when the node runs
    assert ran.code == 1 and ran.record["end_state"] == "failed"


# --- agent-core run: a session at the terminal -------------------------------------------------------------------------

CONFORMANCE = REPO / "tests" / "conformance" / "instance"
NODES = "lookup, ask, record, count"
SEQUENCES = "tallies, rosters, tolerates, lookup_then_count, pairs, singles"


@pytest.fixture
def session(tmp_path):
    """`session(*args, stdin="", scripts=None)` runs `agent-core run` on a copy of the conformance instance in a subprocess,
    with the scripted backend; the session's files are kept beside the copy. `session.instance` is the copy's file."""
    import shutil

    root = tmp_path / "instance"
    shutil.copytree(CONFORMANCE, root, ignore=shutil.ignore_patterns("__pycache__", "runs"))
    directory = tmp_path / "scripts"
    directory.mkdir()
    for node, steps in {"ask": ASK, "record": [[["exit", {"outcome": "done", "outputs": {"note": "n"}}]]]}.items():
        (directory / f"{node}.json").write_text(json.dumps(steps))
    environment = {**os.environ, "AGENT_CORE_SCRIPTED_SCRIPTS": str(directory), "AGENT_CORE_RUN_DIR": str(tmp_path)}

    def command(*args):
        return [sys.executable, "-m", "agent_core.cli", "run", str(root / "instance.yaml"), *args]

    def run(*args, stdin=""):
        return subprocess.run(command(*args), input=stdin, capture_output=True, text=True, cwd=REPO, env=environment, timeout=300)

    def start(*args):
        """The command with its standard input left open."""
        return subprocess.Popen(command(*args), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, cwd=REPO, env=environment)

    run.instance, run.start, run.scripts = root / "instance.yaml", start, directory
    return run


def _id(done) -> str:
    first = done.stdout.splitlines()[0]
    assert re.fullmatch(r"session session-\d{8}T\d{6}Z-[0-9a-f]{6}", first), done.stdout
    return first.split()[1]


def test_run_a_node_that_asks(session):                                                       # E3, RUN-1
    done = session("ask", stdin="polars\n")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "[ask#1] Which colour?" in done.stdout
    session_id = _id(done)
    assert json.loads((session.instance.parent / "runs" / session_id / "record.json").read_text())["facts"] == {"colour": "red"}


def test_run_then_resume(session):                                                            # E6
    left = session("ask")
    session_id = _id(left)
    assert left.returncode == 0
    assert left.stdout.splitlines()[-1] == (
        f"session {session_id} saved; resume with: agent-core run {session.instance} --resume {session_id}"
    )
    resumed = session("--resume", session_id, stdin="red\n")
    assert resumed.returncode == 0 and resumed.stdout.splitlines()[0] == f"session {session_id}"
    assert "[ask#1] Which colour?" in resumed.stdout


def test_run_a_name_that_is_neither_a_node_nor_a_sequence(session):                           # GW-4c
    done = session("nope")
    assert done.returncode == 2
    assert done.stdout.splitlines()[-1] == f"error: no node or sequence `nope`; the nodes are: {NODES}; the sequences are: {SEQUENCES}"


def test_resume_an_ended_session(session):                                                   # E9
    topology = session.instance.parent / "topology.yaml"
    topology.write_text(topology.read_text().replace("  done: route", "  done: end"))
    ended = session("record")
    assert ended.returncode == 0
    session_id = _id(ended)
    again = session("--resume", session_id)
    assert again.returncode == 2 and again.stdout.splitlines()[-1] == f"error: session {session_id} has ended"


def test_a_named_node_whose_check_fails_is_told_and_the_session_goes_on(session):              # Review Focus 4, GW-4b
    done = session("lookup")
    assert done.returncode == 0, done.stdout + done.stderr
    told = done.stdout.splitlines()
    assert "The register does not hold not given." in told
    assert told[told.index("The register does not hold not given.") + 1].startswith("> ")   # then the person is heard


MENU = "menu:\n  - {label: Record, node: record}\n  - {label: Ask, node: ask}\n"


def with_menu(session):
    topology = session.instance.parent / "topology.yaml"
    topology.write_text(topology.read_text() + MENU)


def test_one_process_runs_two_requests_and_a_question(session):                                 # runtime design E1, RT-7
    with_menu(session)
    done = session(stdin="1\n2\nblue\n")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "[ask#2] Which colour?" in done.stdout.splitlines()   # the harness's second node run, after `record`
    record = json.loads((session.instance.parent / "runs" / _id(done) / "record.json").read_text())
    assert record["facts"] == {"note": "n", "colour": "red"} and record["attended"] is True


def test_typed_ahead_lines_are_each_handled(session):                                           # runtime design E4, RT-2, RT-3
    with_menu(session)
    done = session(stdin="1\n2\nblue\n")   # all three in the inbox before the session first listens
    assert done.returncode == 0, done.stdout + done.stderr
    directory = session.instance.parent / "runs" / _id(done)
    inbox = [json.loads(line)["text"] for line in (directory / "inbox.jsonl").read_text().splitlines()]
    state = json.loads((directory / "session.json").read_text())
    assert inbox == ["1", "2", "blue"]   # each line kept on disk as it was typed
    assert [e["user"] for e in state["transcript"] if "user" in e] == inbox and state["read"] == 3


def test_a_session_left_busy_is_carried_on_when_the_next_run_starts(session):                  # runtime design E3, Q1
    from agent_core.core.session import new_state

    busy = "session-20261211T000000Z-0b05ed"
    state = new_state()   # the process running it died inside `record`
    thread = f"{busy}/1"
    state.update(busy=True, transcript=[{"user": "record it"}], node=thread, started=1,
                 units={thread: {"node": "record", "inputs": {}, "backend": "scripted"}})
    directory = session.instance.parent / "runs" / busy
    directory.mkdir(parents=True)
    (directory / "session.json").write_text(json.dumps(state))
    done = session()   # a new session, with nothing typed
    assert done.returncode == 0, done.stdout + done.stderr
    after = json.loads((directory / "session.json").read_text())
    assert after["transcript"][-1] == {"node": "record", "inputs": {}, "outcome": "done"} and after["busy"] is False
    assert after["facts"] == {"note": "n"}


def test_resume_prints_what_was_said_since_the_person_last_spoke(session):                      # runtime design E7
    left = session("ask")
    session_id = _id(left)
    resumed = session("--resume", session_id, stdin="red\n")
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert resumed.stdout.splitlines()[:2] == [f"session {session_id}", "[ask#1] Which colour?"]
    assert resumed.stdout.count("Which colour?") == 1
    record = json.loads((session.instance.parent / "runs" / session_id / "record.json").read_text())
    assert record["facts"] == {"colour": "red"}


def test_a_session_that_raises_ends_the_command_while_input_is_still_open(session):           # final review 4
    child = session.start()   # no routing script: routing the first line raises
    try:
        child.stdin.write("hello\n")
        child.stdin.flush()
        child.wait(timeout=60)   # the person has not ended their input
    finally:
        child.kill()
        out, err = child.communicate()
    assert child.returncode == 1 and "FileNotFoundError" in err, out + err


def test_resume_keeps_the_settings_it_was_given(session):                                     # final review 9, SET-13
    left = session("ask")
    session_id = _id(left)
    resumed = session("--resume", session_id, "--param", f"SCRIPTS={session.scripts}", stdin="red\n")
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    kept = json.loads((session.instance.parent / "runs" / session_id / "settings.json").read_text())
    assert kept["params"] == {"SCRIPTS": str(session.scripts)}


# --- a provider's failure (backlog 54) ---------------------------------------------------------------------------------

SCRIPT_MODEL = (
    f"import sys; sys.path.insert(0, {str(REPO / 'tests' / 'conformance')!r}); import script_model  # noqa: F401\n"
    "from agent_core.cli import main\nsys.exit(main(sys.argv[1:]))\n"
)
REFUSED = "the provider refused: scripted refusal that will not pass"


@pytest.fixture
def langgraph_cli(tmp_path):
    """`langgraph_cli(command, *args, scripts, stdin="")` runs `agent-core <command>` on a copy of the conformance instance,
    in a process of its own that has the script model registered, on LangGraph with the backend's retries off. The
    scripts' directory is `langgraph_cli.scripts`, the instance's file `langgraph_cli.instance`."""
    import shutil

    root = tmp_path / "instance"
    shutil.copytree(CONFORMANCE, root, ignore=shutil.ignore_patterns("__pycache__", "runs"))
    directory, empty = tmp_path / "scripts", tmp_path / "no-scripts"
    directory.mkdir()
    empty.mkdir()
    environment = {
        **os.environ, "AGENT_CORE_LANGGRAPH_MODEL": f"script:{directory}", "AGENT_CORE_LANGGRAPH_MAX_RETRIES": "0",
        "AGENT_CORE_SCRIPTED_SCRIPTS": str(empty), "AGENT_CORE_RUN_DIR": str(tmp_path),
    }

    def run(command, *args, scripts=None, stdin=""):
        for node, steps in (scripts or {}).items():
            (directory / f"{node}.json").write_text(json.dumps(steps))
        line = [sys.executable, "-c", SCRIPT_MODEL, command, str(root / "instance.yaml"), *args, "--backend", "langgraph"]
        return subprocess.run(line, input=stdin, capture_output=True, text=True, cwd=REPO, env=environment, timeout=300)

    run.instance, run.scripts = root / "instance.yaml", directory
    return run


def test_a_refused_session_exits_zero_with_its_record_and_no_traceback(langgraph_cli):           # E1, PF-5
    routing = [{"raise": "will not pass", "once": True}, [["enter", {"node": "record", "inputs": {}}]]]
    scripts = {"@routing": routing, "record": [[["exit", {"outcome": "done", "outputs": {"note": "n"}}]]]}
    done = langgraph_cli("run", scripts=scripts, stdin="record it\n")
    assert done.returncode == 0 and "Traceback" not in done.stderr, done.stdout + done.stderr
    lines = done.stdout.splitlines()
    assert REFUSED in lines and "Send a message to try again." in lines
    assert "saved; resume with:" in done.stdout
    session_id = _id(done)
    record = json.loads((langgraph_cli.instance.parent / "runs" / session_id / "record.json").read_text())
    assert {"node": "@routing", "error": f"ProviderRefused: {REFUSED}"} in record["failures"]
    resumed = langgraph_cli("run", "--resume", session_id, stdin="go\n")
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    record = json.loads((langgraph_cli.instance.parent / "runs" / session_id / "record.json").read_text())
    assert record["facts"] == {"note": "n"}


def test_a_job_whose_step_is_refused_fails_with_the_reason_and_is_not_retried(langgraph_cli, tmp_path):   # E5, MOD-4, MOD-5
    scripts = {"lookup": [[["lookup_revision", {}]], [["exit", {"outcome": "done", "outputs": {}}]]], "count": [{"raise": "will not pass"}]}
    run_dir = tmp_path / "job"
    done = langgraph_cli("job", "lookup_then_count", "--input", "name=alpha", "--run-dir", str(run_dir), scripts=scripts)
    assert done.returncode == 1, done.stdout + done.stderr
    assert done.stdout.splitlines()[-1].startswith("error: sequence `lookup_then_count` ended failed:")
    record = json.loads((run_dir / "record.json").read_text())
    assert record["summary"] == f"ProviderRefused: {REFUSED}"
    assert sum(int(f.read_text()) for f in langgraph_cli.scripts.glob("count.*.progress.json")) == 1


# --- the work list shown (backlog 58, WL-9) ----------------------------------------------------------------------------

def _todo(langgraph_cli, node):
    path = langgraph_cli.instance.parent / "nodes" / f"{node}.md"
    text = path.read_text()
    path.write_text(re.sub(r"^(allowed-tools: .*)$", r"\1\ntodo: true", text, count=1, flags=re.MULTILINE))


TWO_DONE = [
    [["todo", {"op": "set", "items": [{"id": "a", "content": "A"}, {"id": "b", "content": "B"}]}]],
    [["todo", {"op": "update", "items": [{"id": "a", "status": "done"}]}]],
    [["todo", {"op": "update", "items": [{"id": "b", "status": "done"}]}]],
]
RECORDED = {"@routing": [[["enter", {"node": "record", "inputs": {}}]]],
            "record": [*TWO_DONE, [["exit", {"outcome": "done", "outputs": {"note": "n"}}]]]}


def test_run_prints_progress_lines_at_level_progress(langgraph_cli):
    _todo(langgraph_cli, "record")
    done = langgraph_cli("run", "--param", "TODO_DISPLAY=progress", scripts=RECORDED, stdin="record it\n")
    assert done.returncode == 0, done.stdout + done.stderr
    shown = [line.removeprefix("> ") for line in done.stdout.splitlines() if "of 2 done" in line]
    assert shown == ["record: 1 of 2 done (a)", "record: 2 of 2 done (b)"]


def test_run_prints_nothing_of_the_list_by_default(langgraph_cli):
    _todo(langgraph_cli, "record")
    done = langgraph_cli("run", scripts=RECORDED, stdin="record it\n")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "of 2 done" not in done.stdout and "[pending]" not in done.stdout


def test_job_prints_the_list_at_level_list(langgraph_cli, tmp_path):
    _todo(langgraph_cli, "count")
    scripts = {"lookup": [[["lookup_revision", {}]], [["exit", {"outcome": "done", "outputs": {}}]]],
               "count": [*TWO_DONE, [["exit", {"outcome": "done", "outputs": {"total": 1}}]]]}
    done = langgraph_cli("job", "lookup_then_count", "--input", "name=alpha", "--run-dir", str(tmp_path / "job"),
                         "--param", "TODO_DISPLAY=list", scripts=scripts)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "todo list (1 of 2 done):\n[done] a: A\n[pending] b: B\n" in done.stdout
    assert done.stdout.count("todo list (") == 3
