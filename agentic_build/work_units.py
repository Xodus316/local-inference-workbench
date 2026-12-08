"""Small independent test groups and bounded evidence for read-only model decisions."""
import json
from pathlib import PurePosixPath, PureWindowsPath
import re

from . import outputs, prompts
from .workspace import matches


def source_context(run, budget):
    """Fall back to file tools if the complete tracked text and task inputs cannot fit."""
    root = run.workspace.path
    entries = run.workspace._git("ls-files", "--stage", "-z").split("\0")
    paths = []
    for entry in filter(None, entries):
        meta, name = entry.split("\t", 1)
        if meta.split()[0] not in {"100644", "100755"}:
            return None
        paths.append(root / name)
    paths.extend(sorted((run.workspace.agentic / "in").glob("*")))
    parts = []
    for path in paths:
        if path.resolve() != path or not path.is_file() or path.stat().st_size > budget:
            return None
        try:
            body = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return None
        if "\0" in body:
            return None
        part = f"\n--- {path.relative_to(root).as_posix()} ---\n{body}"
        budget -= len(part.encode("utf-8"))
        if budget < 0:
            return None
        parts.append(part)
    return "".join(parts)


def test_files(reply, root, group):
    values = outputs.top_level_json(reply)
    files = values[-1] if values else None
    if not isinstance(files, dict) or not files:
        raise ValueError("Return a JSON object mapping new relative file paths to complete file contents")
    validated = {}
    for name, body in files.items():
        parts = name.split("/")
        if (not isinstance(body, str) or "\\" in name or ":" in name or
                any(not p or p in {".", ".."} or p.casefold() in {".git", ".agentic"} or
                    p.endswith((" ", ".")) or PureWindowsPath(p).is_reserved() for p in parts)):
            raise ValueError(f"Invalid test path or contents: {name}")
        path = root / PurePosixPath(name)
        if path.resolve() != path or path.exists() or path.is_symlink():
            raise ValueError(f"Use a new path in the acceptance directory: {name}")
        if path in validated or any(other in path.parents or path in other.parents for other in validated):
            raise ValueError("Test file paths overlap")
        validated[path] = body
    text = "\n".join(validated.values())
    if any(not re.search(rf"\b{re.escape(c)}\b", text) for c in group):
        raise ValueError(f"Reference every assigned criterion in the tests: {group}")
    return validated


def criterion_groups(criteria, specification, target):
    """Keep explicitly linked criteria together, packing independent ones up to target."""
    components = [{criterion} for criterion in criteria]
    # An AC definition may mention prerequisites on its own line or continuation lines.
    # Ignore document-wide listings, tables and references outside criterion definitions.
    definition = re.compile(r"^\s*(?:#{1,6}\s+|(?:\d+[.)]|[-*])\s+)?\**(AC-\d+)\b")
    current = None
    for line in specification.splitlines():
        match = definition.match(line)
        if match:
            current = match[1]
        elif not line.startswith((" ", "\t")):
            current = None
        if current not in criteria:
            continue
        linked = {current, *re.findall(r"\bAC-\d+\b", line)}
        related = [component for component in components if component & linked]
        if len(related) > 1:
            components = [component for component in components if component not in related] + [set.union(*related)]
    groups = []
    for component in sorted(components, key=lambda ids: min(criteria.index(c) for c in ids)):
        unit = [c for c in criteria if c in component]
        if groups and len(groups[-1]) + len(unit) <= target:
            groups[-1].extend(unit)
        else:
            groups.append(unit)
    return groups


def can_author_groups(run, state):
    if not state.get("tester_feedback"):
        return True
    groups = state.get("accepted_test_groups") or []
    if not groups:
        return state["tester_feedback"].startswith("No acceptance test files were written under ")
    covered = {criterion for group in groups for criterion in group["criteria"]}
    if covered.issuperset(state["criteria"]):
        return False
    changes = run.workspace.changed_paths(groups[-1]["commit"])
    return not any(matches(path, run.acceptance_dir) for path in changes)


def author_groups(run, state):
    spec = (run.workspace.path / "SPEC.md").read_text(encoding="utf-8")
    root = run.workspace.path / run.acceptance_dir
    if root.resolve() != root or not root.is_relative_to(run.workspace.path):
        raise ValueError("Acceptance directory must be inside the workspace")
    completed = state.setdefault("accepted_test_groups", [])
    covered = {criterion for item in completed for criterion in item["criteria"]}
    remaining = [c for c in state["criteria"] if c not in covered]
    known_ids = {test for item in completed for test in item["test_ids"]}
    for group in criterion_groups(remaining, spec, run.config.limits.test_group_size):
        prompt = prompts.author_test_group(run.config, group, spec)
        problem = ""
        for _ in range(run.config.limits.output_fix_attempts + 1):
            result = run.session(state, "tester", "Test group " + ", ".join(group), prompt + problem,
                                 "readonly", limit=run.config.limits.verdict_seconds, reply_only=True)
            written = []
            try:
                if not result.ok:
                    raise ValueError(result.reason)
                files = test_files(result.reply, root, group)
                for path, body in files.items():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("x", encoding="utf-8", newline="\n") as file:
                        written.append(path)
                        file.write(body)
                with run.workspace.snapshot_with(state["scaffold"], run.acceptance_dir) as tree:
                    red, command = run.run_acceptance(tree)
                ids = {case.id for case in red.cases} if red else set()
                if (not ids - known_ids or not known_ids <= ids or len(ids) != red.total or
                        red.passing or red.skipped or command.passed or
                        any("_FailedTest." in test for test in ids)):
                    raise ValueError("Discovery must add distinct failing cases on the empty control. "
                                     + command.output[-1400:])
            except ValueError as error:
                for path in written:
                    path.unlink()
                problem = "\nPrevious group was rejected: " + str(error)
                run.event("test_group_rejected", {"criteria": group, "reason": str(error)[:400]})
                continue
            commit = run.commit(state, "Independent tests " + ", ".join(group))
            completed.append({"criteria": group, "commit": commit, "test_ids": sorted(ids - known_ids)})
            run.group_red = (state["scaffold"], run.workspace.tree_hash(run.acceptance_dir), red, command)
            known_ids = ids
            run.save()
            break
        else:
            # Complex runners can need tooling or edits to shared fixtures. Keep all verified groups.
            run.event("test_group_tools_fallback", {"criteria": group})
            pending = [c for c in remaining if c not in covered]
            run.session(state, "tester", "Complete independent tests",
                        prompts.author_tests(run.config, pending, None) +
                        "\nThe host discarded the last draft before checkpointing it. "
                        "Write the outstanding tests now. Any verified groups are already in the "
                        "acceptance directory and must be preserved." + problem,
                        "tester", bash=True)
            return
        covered.update(group)
