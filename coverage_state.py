"""
coverage_state.py
Persists a small per-class "how many times has the bot already tried this
class" ledger in the project root, across separate CLI invocations.

Why this exists: `injector.existing_test_method_names()` dedupes generated
tests by exact method name. That works reliably with --mock (which always
names its test the same thing), but live LLM generation is not guaranteed to
pick the same method name for the same class on a second run — so if a
generated test doesn't actually close the coverage gap it was aimed at (a
shallow assertion, a test that fails and gets reverted, etc.), the class
just comes back to the top of the priority queue next run and gets a *new*
differently-named test piled on top, forever. This module caps that: once a
class has been attempted `--max-attempts-per-class` times without reaching
the coverage target, it's excluded from future queues and reported instead
of silently accumulating more tests.

State is a small JSON file at `<project_root>/.junit-coverage-bot-state.json`.
Safe to delete at any time — it only affects prioritization, never source or
test files.
"""

import json
from pathlib import Path
from typing import Dict

STATE_FILENAME = ".junit-coverage-bot-state.json"


def state_path(project_root: Path) -> Path:
    return project_root / STATE_FILENAME


def load_state(project_root: Path) -> Dict[str, dict]:
    path = state_path(project_root)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def save_state(project_root: Path, state: Dict[str, dict]) -> None:
    path = state_path(project_root)
    try:
        path.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    except OSError:
        pass  # best-effort; losing the ledger just means attempts aren't capped this run


def record_attempt(state: Dict[str, dict], binary_class_name: str,
                    line_pct: float, branch_pct: float, tests_added: int) -> None:
    entry = state.setdefault(binary_class_name, {"attempts": 0, "tests_added": 0})
    entry["attempts"] += 1
    entry["tests_added"] += tests_added
    entry["last_line_pct"] = line_pct
    entry["last_branch_pct"] = branch_pct


def attempts_for(state: Dict[str, dict], binary_class_name: str) -> int:
    return state.get(binary_class_name, {}).get("attempts", 0)


def reset_class(state: Dict[str, dict], binary_class_name: str) -> None:
    """Called when a class's coverage measurably improved — gives it a
    fresh budget of attempts if it later regresses or gets more gaps added."""
    state.pop(binary_class_name, None)
