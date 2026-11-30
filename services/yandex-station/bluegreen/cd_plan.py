#!/usr/bin/env python3
"""Which host services a set of changed files requires restarting (the planning half of auto_cd.sh).

    cd_plan.py TREE_ROOT < changed-paths   # repo-relative paths, one per line; prints unit names, restart order

A unit is planned when a changed file is in the import closure of its entry file (`ENTRIES`), counted over the tree at TREE_ROOT, i.e.
the code the unit will run after the fast-forward. A changed data file next to the code (a json dictionary: nothing imports it by
name) plans every unit that runs that directory's code, because none of them can be ruled out cheaply. Tests, docs, benchmarks and
anything no unit imports plan nothing. Over-planning only costs a silent restart; under-planning would leave old code running.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

STATION = "services/yandex-station"
# unit -> (entry file, the directory its sibling imports resolve in)
ENTRIES = {
    "dashboard": (f"{STATION}/code/dashboard.py", f"{STATION}/code"),
    "clipfeed": (f"{STATION}/code/clipfeed.py", f"{STATION}/code"),
    "pm": (f"{STATION}/code/pm_cdp_server.py", f"{STATION}/code"),
    "lan-proxy": (f"{STATION}/code/quasar_lan_proxy.py", f"{STATION}/code"),
    "stt": (f"{STATION}/code/stt_wyoming.py", f"{STATION}/code"),
    "adapter": (f"{STATION}/code/adapter.py", f"{STATION}/code"),
    "failover": (f"{STATION}/bluegreen/failover.py", f"{STATION}/bluegreen"),
}
ORDER = tuple(ENTRIES)   # the watchdog last, so it never sees a half-restarted stack
# What a data file in code/ (a dictionary, the compiled grammar) reaches: the services that read them. Not the bridges (pm, lan-proxy, ha-cli):
# a host where one of them is down on purpose must not block every dictionary fix.
DATA_READERS = ("dashboard", "clipfeed", "stt", "adapter")
# A changed unit file or drop-in restarts its service even when the code did not change.
SYSTEMD_UNITS = {"aisis-station-adapter": "adapter", "aisis-station-stt": "stt", "aisis-station-pm": "pm", "aisis-station-lan-proxy": "lan-proxy",
                 "aisis-failover": "failover", "aisis-clipfeed": "clipfeed", "aisis-dashboard": "dashboard"}
DATA_SUFFIX_EXEMPT = {".md", ".txt", ".pyc", ".jsonl"}


def _imports(path: Path) -> list[tuple[int, str]]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError, OSError):
        return []
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(0, item.name) for item in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                found.append((0, node.module))
            elif node.level > 0:
                found += [(node.level, (node.module + "." if node.module else "") + item.name) for item in node.names]
    return found


def closure(root: Path, entry: str, base: str) -> set[str]:
    """Repo-relative files of `base` reachable from `entry` by imports (packages count as all their .py files)."""
    seen: set[str] = set()
    queue = [entry]
    while queue:
        rel = queue.pop()
        if rel in seen or not (root / rel).is_file():
            continue
        seen.add(rel)
        for level, name in _imports(root / rel):
            start = (root / rel).parent if level else root / base
            for _ in range(max(level - 1, 0)):
                start = start.parent
            head = name.split(".")[0]
            module, package = start / f"{head}.py", start / head
            if module.is_file():
                queue.append(module.relative_to(root).as_posix())
            elif (package / "__init__.py").is_file():
                queue += [item.relative_to(root).as_posix() for item in sorted(package.rglob("*.py"))]
    return seen


def plan(root: Path, changed: list[str]) -> list[str]:
    wanted: set[str] = set()
    closures = {unit: closure(root, entry, base) for unit, (entry, base) in ENTRIES.items()}
    for path in changed:
        name = path.rsplit("/", 1)[-1]
        if name.startswith("test_") or "/tests/" in path or "/fixtures/" in path:
            continue
        for unit, files in closures.items():
            if path in files:
                wanted.add(unit)
        is_data = (path.startswith(f"{STATION}/code/") and not name.endswith(".py")
                   and Path(name).suffix not in DATA_SUFFIX_EXEMPT and "__pycache__" not in path)
        if is_data:
            wanted.update(DATA_READERS)
        match = re.fullmatch(rf"{re.escape(STATION)}/systemd/([a-z-]+)\.service(?:\.d/.*)?", path)
        if match and match.group(1) in SYSTEMD_UNITS:
            wanted.add(SYSTEMD_UNITS[match.group(1)])
    return [unit for unit in ORDER if unit in wanted]


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    changed = [line.strip() for line in sys.stdin if line.strip()]
    for unit in plan(Path(argv[1]), changed):
        print(unit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
