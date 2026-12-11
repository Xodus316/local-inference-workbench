"""Contract-first acceptance suite validation and strict red-check classification.

Unlike v1 (which accepted any failure on an empty directory, including syntax/import
bugs in the test itself), v2 validates:
1. Every Python test file parses and compiles cleanly via AST.
2. Every AC-n criterion ID appears inside an actual test function/method name or docstring
   (not a stray comment or dead helper).
3. Running the suite against `contract_commit` (the executable interface stubs) produces
   real contract failures (NotImplementedError / AssertionError / CLI failure), NOT
   test-author crashes (SyntaxError, NameError, IndentationError, _FailedTest, etc.).
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from agentic_build import junit

TEST_AUTHOR_CRASH_MARKERS = (
    "SyntaxError:",
    "IndentationError:",
    "TabError:",
    "NameError:",
    "UnboundLocalError:",
    "ModuleNotFoundError: No module named 'tests",
    "TypeError:",
    "ReferenceError:",
    "is not a function",
    "is not defined",
)

# Legitimate browser-stub failures when acceptance tests read properties of an unimplemented
# JS global (e.g. `window.game.state` on a 1-line placeholder stub) before Phase 2 builds it.
ALLOWED_BROWSER_STUB_TYPEERRORS = (
    "Cannot read properties of undefined",
    "Cannot read properties of null",
    "Cannot set properties of undefined",
    "Cannot set properties of null",
    "undefined is not an object",
    "null is not an object",
)


@dataclass
class RedCheckReport:
    ok: bool
    suite_size: int = 0
    problems: list[str] = field(default_factory=list)
    covered_criteria: list[str] = field(default_factory=list)
    missing_criteria: list[str] = field(default_factory=list)


def ast_check_python_tests(acceptance_root: Path) -> tuple[list[str], set[str]]:
    """Compile all .py test files and extract AC-n IDs referenced in actual test functions/methods."""
    problems: list[str] = []
    found_criteria: set[str] = set()
    ac_pattern = re.compile(r"\bAC-\d+\b")

    for path in sorted(acceptance_root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        rel = path.relative_to(acceptance_root).as_posix()
        source = path.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(source, filename=rel)
            compile(tree, rel, "exec")
        except SyntaxError as err:
            problems.append(f"Syntax error in {rel}:{err.lineno}: {err.msg}")
            continue

        # Collect AC-n referenced inside actual test_* function/method names, docstrings, or bodies.
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                found_criteria.update(ac_pattern.findall(node.name))
                doc = ast.get_docstring(node) or ""
                found_criteria.update(ac_pattern.findall(doc))
                seg = ast.get_source_segment(source, node) or ""
                found_criteria.update(ac_pattern.findall(seg))
            elif isinstance(node, ast.ClassDef):
                doc = ast.get_docstring(node) or ""
                found_criteria.update(ac_pattern.findall(doc))

    return problems, found_criteria


def classify_red_failure(case: junit.Case) -> str | None:
    """Return a rejection reason if a red-check failure looks like a broken test rather than a missing implementation."""
    if "_FailedTest." in case.id or case.id.startswith("unittest.loader"):
        return f"{case.id}: test discovery/import failed instead of executing a real test"
    msg = case.message or ""
    for marker in TEST_AUTHOR_CRASH_MARKERS:
        if marker in msg:
            if marker == "TypeError:" and any(ok in msg for ok in ALLOWED_BROWSER_STUB_TYPEERRORS):
                continue
            return f"{case.id}: test crashed with test-author error ({marker.rstrip(':')})"
    return None


def validate_acceptance_suite(
    *,
    acceptance_root: Path,
    expected_criteria: list[str],
    red_results: junit.Results | None,
    command_output: str,
) -> RedCheckReport:
    """Validate static syntax, real AST criterion coverage, and clean red-check failures."""
    if not acceptance_root.is_dir():
        return RedCheckReport(ok=False, problems=[f"Acceptance directory {acceptance_root} does not exist."])

    files = [p for p in acceptance_root.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    if not files:
        return RedCheckReport(ok=False, problems=["No acceptance test files were written."])

    problems: list[str] = []
    py_files = [p for p in files if p.suffix == ".py"]
    covered: set[str] = set()
    if py_files:
        py_problems, covered = ast_check_python_tests(acceptance_root)
        problems.extend(py_problems)
    else:
        ac_pattern = re.compile(r"\bAC-\d+\b")
        for p in files:
            covered.update(ac_pattern.findall(p.read_text(encoding="utf-8", errors="replace")))

    missing = [c for c in expected_criteria if c not in covered]
    if missing:
        problems.append("Criteria not referenced inside any executable test: " + ", ".join(missing))

    if problems:
        return RedCheckReport(
            ok=False,
            problems=problems,
            covered_criteria=sorted(covered),
            missing_criteria=missing,
        )

    if red_results is None or red_results.total == 0:
        problems.append(
            "Acceptance command produced zero JUnit test cases against the contract stubs. "
            f"Output tail:\n{command_output[-2000:]}"
        )
        return RedCheckReport(ok=False, problems=problems, covered_criteria=sorted(covered))

    vacuous = red_results.passing + red_results.skipped
    if vacuous:
        problems.append(
            "Vacuous tests passed or skipped against unimplemented contract stubs: "
            + ", ".join(c.id for c in vacuous[:20])
        )

    broken_tests = []
    for case in red_results.failing:
        reason = classify_red_failure(case)
        if reason:
            broken_tests.append(reason)
    if broken_tests:
        problems.append("Tests crashed with author/harness defects instead of contract failures:\n- " + "\n- ".join(broken_tests[:15]))

    return RedCheckReport(
        ok=not problems,
        suite_size=red_results.total,
        problems=problems,
        covered_criteria=sorted(covered),
        missing_criteria=missing,
    )
