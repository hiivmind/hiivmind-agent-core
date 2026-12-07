"""Configuration is read through mountainash-settings, never from the process environment directly (SET-16)."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCES = [ROOT / "src", *sorted((ROOT / "packages").glob("*/src"))]

# The only reads of the environment that are not configuration: the environment a run gives its tool servers (RP-1), and
# the tool server's own run and shell.
ALLOWED = {
    ("agent_core/core/facade.py", "environ"),
    ("agent_tools/shell_server.py", "environ"),
}


def reads(path: Path) -> list[tuple[str, int]]:
    """Each `os.environ` or `os.getenv` in the file: the attribute and its line."""
    found = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "os" and node.attr in ("environ", "getenv"):
            found.append((node.attr, node.lineno))
    return found


def test_configuration_is_read_only_through_the_library():
    stray = []
    for source in SOURCES:
        for path in sorted(source.rglob("*.py")):
            relative = path.relative_to(source).as_posix()
            stray += [f"{relative}:{line} os.{attr}" for attr, line in reads(path) if (relative, attr) not in ALLOWED]
    assert stray == []
