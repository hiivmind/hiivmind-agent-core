"""The conformance suite: each test runs once for every backend the registry names, through the facade.

`harness(scripts, **options)` opens a harness on the conformance instance, on the backend the test is running for. A
backend is given its scripts through its own setting (`DELIVERY`), so a test says what the model does and not how a
backend is told. A test carries `@pytest.mark.feature("F<n>")`; for a backend whose matrix entry for that feature is
`divergent` the test is expected to fail, and for `not built` it is skipped. The hooks below tell the audit
(`tests/audit.py`) which tests passed.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from script_model import ScriptProvider  # registers the `script` model provider
from audit import DESELECTED, all_matrices, record

import agent_core
from agent_core.contracts.matrix import Feature
from agent_core.core.registry import BACKENDS

HERE = Path(__file__).resolve().parent
INSTANCE = HERE / "instance"


def deliver_scripted(scripts: dict[str, list], directory: Path, monkeypatch=None, **options) -> dict[str, str]:
    """The scripted backend plays `<node>.json` of the directory its setting SCRIPTS names. It has no options."""
    assert not options, f"the scripted backend has no delivery options: {sorted(options)}"
    directory.mkdir(parents=True, exist_ok=True)
    for node, steps in scripts.items():
        (directory / f"{node}.json").write_text(json.dumps(steps))
    return {"SCRIPTS": str(directory)}


def deliver_langgraph(scripts: dict[str, list], directory: Path, monkeypatch, model: str | None = None) -> dict[str, str]:
    """The LangGraph backend plays the scripts through the `script` model provider: `MODEL=script:<directory>`.
    The option `model` is a model setting of the test's own instead (`"naming:big-model-7"`): a provider the test
    registered then plays the scripts, and finds their directory in `ScriptProvider.directory`."""
    deliver_scripted(scripts, directory)
    if model is not None:
        monkeypatch.setattr(ScriptProvider, "directory", str(directory), raising=False)
    return {"MODEL": model or f"script:{directory}"}


DELIVERY = {"scripted": deliver_scripted, "langgraph": deliver_langgraph}   # backend name -> how its scripts reach it: the params its settings take
PREFIX = {"scripted": "AGENT_CORE_SCRIPTED_", "langgraph": "AGENT_CORE_LANGGRAPH_"}   # the same, as a process's environment


def pytest_generate_tests(metafunc):
    if "backend_name" in metafunc.fixturenames:
        metafunc.parametrize("backend_name", list(BACKENDS))


@pytest.fixture
def delivered(backend_name, tmp_path, monkeypatch):
    """`delivered(scripts, **options)`: give the backend these scripts; returns the params that tell it where they are.
    `options` are the backend's own delivery options (see its `deliver_*`). Params, not the environment: a harness's
    settings capture the environment once per process (SET-7a)."""
    given = 0

    def deliver(scripts: dict[str, list], **options) -> dict[str, str]:
        nonlocal given
        given += 1
        return DELIVERY[backend_name](scripts, tmp_path / f"scripts-{given}", monkeypatch, **options)

    return deliver


@pytest.fixture
async def harness(backend_name, delivered, tmp_path):
    """`harness(scripts, delivery=None, instance=None, **options)`: a harness on the conformance instance, or on the
    instance directory `instance` (a copy the test changed). `options` are those of `agent_core.open`; `runs` defaults to
    a directory of the test's own. `delivery` holds the backend's own delivery options, as `delivered` takes them."""
    opened = []

    def make(scripts: dict[str, list], delivery: dict | None = None, instance: Path | None = None, **options):
        params = {**delivered(scripts, **(delivery or {})), **options.pop("params", {})}
        options = {"backend": backend_name, "runs": tmp_path / "runs", "params": params, **options}
        opened.append(agent_core.open((instance or INSTANCE) / "instance.yaml", **options))
        return opened[-1]

    yield make
    for each in opened:
        await each.close()


@pytest.fixture
def copied(tmp_path):
    """A copy of the conformance instance in `tmp_path / "instance"`, for a test that changes one of its files."""
    root = tmp_path / "instance"
    shutil.copytree(INSTANCE, root, ignore=shutil.ignore_patterns("__pycache__"))
    return root


@pytest.fixture
def elsewhere(backend_name, delivered, tmp_path):
    """`elsewhere(scripts, sequence, run_id, facts)`: run a sequence in a process of its own, with these scripts, and
    wait for it to end; returns the finished `subprocess.CompletedProcess`. Its runs directory is the harness's."""

    def run(scripts: dict[str, list], sequence: str, run_id: str, facts: dict | None = None):
        environment = {PREFIX[backend_name] + key: value for key, value in delivered(scripts).items()}
        command = [
            sys.executable, str(HERE / "elsewhere.py"), str(INSTANCE / "instance.yaml"), backend_name,
            str(tmp_path / "runs"), sequence, run_id, json.dumps(facts or {}),
        ]
        return subprocess.run(command, env={**os.environ, **environment}, capture_output=True, text=True, timeout=300)

    return run


# --- the matrix decides what each test is expected to do ---------------------------------------------------------------

KEYS: dict[str, list[tuple[str, str]]] = {}   # node id -> the (backend, feature) pairs the test stands for


def _conformance(item) -> bool:
    return item.path.is_relative_to(HERE)


def _features(item) -> list[str]:
    return [feature for mark in item.iter_markers("feature") for feature in mark.args]


def pytest_collection_modifyitems(items):
    matrices = None
    for item in items:
        if not _conformance(item):
            continue
        matrices = matrices or all_matrices()
        backend = item.callspec.params["backend_name"]
        KEYS[item.nodeid] = [(backend, feature) for feature in _features(item)]
        for feature in _features(item):
            entry = matrices[backend][Feature(feature)]
            if entry.state == "divergent":
                item.add_marker(pytest.mark.xfail(strict=True, reason=entry.means))
            elif entry.state == "not built":
                item.add_marker(pytest.mark.skip(reason=entry.means))


def pytest_deselected(items):
    DESELECTED.extend(item.nodeid for item in items if _conformance(item))


def pytest_runtest_logreport(report):
    """A test counts as run only when each phase was good (see `audit.record`): a skip never counts."""
    keys = KEYS.get(report.nodeid)
    if keys is not None:
        record(report, keys)
