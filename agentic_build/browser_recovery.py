"""Deliver a pinned model's review or repair in one reply on small browser projects."""
import json

from . import outputs
from .browser_test_author import browser_evidence, reply_object


def source_snapshot(run):
    """Read regular tracked text from the checkpoint, excluding the independent suite."""
    root = run.workspace.path
    files = {}
    for entry in run.workspace._git("ls-files", "-s", "-z").split("\0"):
        if not entry:
            continue
        meta, name = entry.split("\t", 1)
        if meta.split()[0] not in {"100644", "100755"} or name.startswith(run.acceptance_dir + "/"):
            continue
        path = root / name
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"Expected an ordinary tracked file: {name}")
        files[name] = path.read_text(encoding="utf-8")
    return files


def checked_edits(files, edits):
    if not isinstance(edits, list):
        raise outputs.OutputError("edits must be an array")
    updated = {}
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) != {"path", "old", "new"}:
            raise outputs.OutputError("Each edit requires path, old and new")
        name, old, new = edit["path"], edit["old"], edit["new"]
        if not isinstance(name, str) or name not in files or not name.startswith(("web/", "tests/dev/")):
            raise outputs.OutputError(f"Unknown or protected edit path: {name}")
        body = updated.get(name, files[name])
        if not isinstance(old, str) or not old or body.count(old) != 1 or not isinstance(new, str) or old == new:
            raise outputs.OutputError(f"Edit for {name} must change one exact nonempty source span")
        updated[name] = body.replace(old, new, 1)
    return updated


def repair(run, state, findings=False):
    files = source_snapshot(run)
    prompt = ("You are the repairer. Supply the implementation changes you would make at this checkpoint. "
              "Return exactly one JSON object with keys summary, disputes, edits. Each edit has path, old, new. "
              "Copy a short unique source span exactly for old. Use existing web/ or tests/dev/ files. "
              "The host applies your edits and runs the build and all tests. Preserve the public specification. "
              "For an invalid acceptance case provide its exact ID and reason as a dispute. "
              "Each outstanding case needs an actual edit or a specific dispute.\n")
    if findings:
        prompt += "Resolve these review findings with edits:\n" + json.dumps(state["open_findings"])
    else:
        prompt += browser_evidence(run, state["bugs"])
        prompt += "\nPreviously upheld cases requiring an application change:\n" + json.dumps(state["upheld"])
        prompt += "\nMeasurements by revision:\n" + json.dumps(state.get("repair_observations", []))
        prompt += "\nPrevious decision:\n" + json.dumps(state.get("last_repair_summary"))
    prompt += "\nTracked application and developer sources:\n" + json.dumps(files, ensure_ascii=False)
    for attempt in range(run.config.limits.output_fix_attempts + 1):
        result = run.session(state, "repairer", "Repair from checkpoint evidence", prompt,
                             "readonly", limit=600, reply_only=True)
        try:
            if not result.ok:
                raise outputs.OutputError(result.reason)
            value = reply_object(result.reply, {"summary", "disputes", "edits"})
            done = outputs.Done.model_validate(value)
            updated = checked_edits(files, value["edits"])
            for dispute in done.disputes:
                if dispute.test not in state["last_failing"] or dispute.test in state["upheld"] or not dispute.reason.strip():
                    raise outputs.OutputError("A dispute needs the exact outstanding case ID and a reason, and must be eligible for arbitration")
            if not updated and (findings or not done.disputes):
                raise outputs.OutputError("Supply an executable edit or a dispute for the failing test")
            break
        except ValueError as error:
            run.event("browser_repair_rejected", {"reason": str(error)[:400]})
            if attempt == run.config.limits.output_fix_attempts:
                raise
            prompt += "\nThe reply could not be applied: " + str(error)[:400] + ". Return the complete corrected JSON."
    for name, body in updated.items():
        (run.workspace.path / name).write_text(body, encoding="utf-8", newline="\n")
    run.event("browser_repair_applied", {"paths": sorted(updated), "disputes": [d.test for d in done.disputes]})
    return done
