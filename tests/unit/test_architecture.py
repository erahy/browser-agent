"""docs/architecture.md against the code: its module table, and the ways a run can end."""

import ast
import re
from collections.abc import Iterable
from graphlib import TopologicalSorter
from pathlib import Path
from typing import get_args

from browser_agent.agent.loop import RunStatus

REPO = Path(__file__).resolve().parents[2]
PACKAGE = REPO / "src" / "browser_agent"
TEXT = (REPO / "docs" / "architecture.md").read_text(encoding="utf-8")


def section(heading: str) -> str:
    return TEXT.split(f"\n## {heading}\n")[1].split("\n## ")[0]


def imported_names(nodes: Iterable[ast.AST]) -> set[str]:
    """The full names of what the import statements among ``nodes`` import."""
    names: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0, "a relative import, which this test does not follow"
            names |= {f"{node.module}.{alias.name}" for alias in node.names}
        elif isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
    return names


def module_graph(*, at_import_time: bool) -> dict[str, set[str]]:
    """The top-level modules each one imports: anywhere, or only when it is itself imported."""
    graph: dict[str, set[str]] = {}
    for path in PACKAGE.rglob("*.py"):
        module = path.relative_to(PACKAGE).parts[0].removesuffix(".py")
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = imported_names(tree.body if at_import_time else ast.walk(tree))
        uses = {name.split(".")[1] for name in names if name.startswith("browser_agent.")}
        graph.setdefault(module, set()).update(uses - {module})
    # The package itself and the `python -m` entry point are not modules of the design.
    return {name: uses for name, uses in graph.items() if name not in ("__init__", "__main__")}


def test_the_module_table_is_the_import_graph() -> None:
    rows = re.findall(r"^\| `(\w+)` \| [^|]+ \| ([^|]+) \|", section("Modules"), re.MULTILINE)
    documented = {module: set(re.findall(r"`(\w+)`", uses)) for module, uses in rows}
    assert documented == module_graph(at_import_time=False)


def test_only_the_agent_s_use_of_tracing_would_close_a_cycle() -> None:
    at_import_time = module_graph(at_import_time=True)
    TopologicalSorter(at_import_time).prepare()
    anywhere = module_graph(at_import_time=False)
    later = {name: uses - at_import_time[name] for name, uses in anywhere.items()}
    assert {name: uses for name, uses in later.items() if uses} == {"agent": {"tracing"}}


def test_only_three_modules_and_a_setting_s_type_use_playwright() -> None:
    users = {
        path.relative_to(PACKAGE).parts[0].removesuffix(".py")
        for path in PACKAGE.rglob("*.py")
        if any(
            name.startswith("playwright")
            for name in imported_names(ast.walk(ast.parse(path.read_text(encoding="utf-8"))))
        )
    }
    assert users == {"browser", "observation", "actions", "config"}


def test_the_diagram_and_the_table_name_every_way_a_run_ends() -> None:
    statuses = sorted(get_args(RunStatus))
    assert sorted(re.findall(r'\(\["(\w+)"\]\)', section("The loop"))) == statuses
    rows = re.findall(r"^\| `(\w+)` \|", section("How a run ends"), re.MULTILINE)
    assert sorted(rows) == statuses
