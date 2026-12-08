"""Checkpoint small independent-author replies before the ordinary red and acceptance gates."""
import ast
import hashlib
import json
from pathlib import Path
import re
import shutil

from .outputs import OutputError, top_level_json


def browser_evidence(run, items):
    """Inline the relevant public test bodies for a tool-free reviewer or repairer."""
    root = run.workspace.path
    failing = []
    for bug in items:
        item = dict(bug)
        match = re.fullmatch(r"(test_ac_\d+)\.BrowserAcceptance\.test_ac_\d+", bug["test"])
        if match:
            wrapper = root / run.acceptance_dir / (match[1] + ".py")
            calls = [n for n in ast.walk(ast.parse(wrapper.read_text(encoding="utf-8")))
                     if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "check_browser"]
            if len(calls) == 1:
                item["browser_test"] = ast.literal_eval(calls[0].args[0])
        failing.append(item)
    return ("\nSpecification:\n" + (root / "SPEC.md").read_text(encoding="utf-8")
            + "\nFailure evidence and test source:\n" + json.dumps(failing, ensure_ascii=False))


def repair_evidence(run, state):
    """Give a summary-only recovery the committed game changes and the failing browser cases."""
    changes = run.workspace._git("diff", "HEAD^", "HEAD", "--", "web")
    return ("You are Seal2, the repairer. Your edits have been saved. Summarize the committed changes. "
            "For each listed failure decide from the specification whether it requires a game change or "
            "an independent test correction. List each disputed test by its exact full ID with the "
            "concrete evidence. Mention remaining game defects in the summary. Return exactly "
            '{"summary":"...","disputes":[{"test":"...","reason":"..."}]}. '
            "The host reruns all tests; claim a passing result only when supported by a run.\n\n"
            "Latest checkpoint diff in web/:\n" + changes + browser_evidence(run, state["bugs"])
            + "\nSeparate host observations (check the revision for each):\n"
            + json.dumps(state.get("repair_observations", []))
            + "\nPrior repairer's notes:\n" + json.dumps(state.get("last_repair_summary")))


def reply_object(reply, batch):
    text = reply.strip()
    # OpenCode may include explanatory text before the author's final JSON fence.
    lines = text.splitlines()
    if lines and lines[-1].strip() == "```":
        start = next((i for i in range(len(lines) - 2, -1, -1) if lines[i].strip().startswith("```")), None)
        if start is not None and lines[start].strip().lower() == "```json":
            text = "\n".join(lines[start + 1:-1])
    try:
        cases = json.loads(text)
    except json.JSONDecodeError:
        values = top_level_json(text) if text.endswith("}") else []
        if not values:
            raise
        cases = values[-1]
    if not isinstance(cases, dict) or set(cases) != set(batch):
        raise OutputError("The reply must contain exactly the requested criterion IDs")
    return cases


def parse_cases(reply, batch):
    cases = reply_object(reply, batch)
    for criterion, body in cases.items():
        if not isinstance(body, str) or len(body) > 16000 or not re.search(r"\bassert\s*[.(]", body):
            raise OutputError(f"{criterion} requires executable browser observations and assertions")
    return cases


def parenthesize_text_reads(body, edits):
    """Apply pure author-requested await grouping, preserving the source regexes verbatim."""
    counts = {}
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) not in ({"old", "new"}, {"old", "new", "count"}):
            return None
        old, new, count = edit["old"], edit["new"], edit.get("count", 1)
        if not isinstance(old, str) or not old.startswith("await ") or type(count) is not int or count < 1:
            return None
        receiver, sep, tail = old.partition(".textContent().match(")
        expr = receiver + ".textContent()"
        if not sep or new != "(" + expr + ").match(" + tail:
            return None
        counts[expr] = counts.get(expr, 0) + count
    for expr, count in counts.items():
        if body.count(expr + ".match(") != count:
            return None
        body = body.replace(expr + ".match(", "(" + expr + ").match(")
    return body


def fix_ruled_cases(run, state):
    """Apply the independent tester's specific edits to the adjudicated cases."""
    root = run.workspace.path / run.acceptance_dir
    material, sources = {}, {}
    for ruling in state["rulings_to_fix"]:
        match = re.fullmatch(r"test_ac_(\d+)\.BrowserAcceptance\.test_ac_(\d+)", ruling["test"])
        if not match or int(match[1]) != int(match[2]):
            raise OutputError("Ruling does not identify a generated browser case")
        criterion = "AC-" + match[2]
        path = root / ("test_ac_" + match[1] + ".py")
        source = path.read_text(encoding="utf-8")
        calls = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Name) and n.func.id == "check_browser"]
        if len(calls) != 1 or len(calls[0].args) != 1:
            raise OutputError("Unexpected browser case wrapper")
        body = ast.literal_eval(calls[0].args[0])
        if not isinstance(body, str) or source.count(repr(body)) != 1:
            raise OutputError("Browser case body does not match its wrapper")
        material[criterion] = {"ruling": ruling, "body": body}
        observations = [o for o in state.get("repair_observations", []) if o["test"] == ruling["test"]]
        if observations:
            material[criterion]["observations"] = observations
        sources[criterion] = (path, source)
    if not material:
        raise OutputError("No adjudicated browser cases to fix")
    prompt = ("Apply the arbiter's rulings to the supplied browser tests. Return one JSON object keyed by AC ID. "
              "Each value is a nonempty array of edits with string fields old and new. The default is one exact "
              "match. For repeated identical code, supply count equal to its exact number of occurrences. "
              "Use minimal replacements to fix the ruled "
              "defects. Preserve behavioral assertions and real inputs. For a timing or input ruling, "
              "establish its preconditions with public UI observations, use bounded waits, and check the outcome "
              "around the event itself. When the ruling requires a redesigned scenario, you may instead return "
              "the complete replacement JavaScript body as a string under that criterion. The supplied "
              "measurements describe individual runs. The specification "
              "defines the required behavior. The host applies and verifies your changes.\n"
              + json.dumps(material, ensure_ascii=False) + "\nPublic specification:\n"
              + (run.workspace.path / "SPEC.md").read_text(encoding="utf-8"))
    for attempt in range(run.config.limits.output_fix_attempts + 1):
        result = run.session(state, "tester", "Correct adjudicated browser tests", prompt,
                             "readonly", limit=420, reply_only=True)
        try:
            if not result.ok:
                raise OutputError(result.reason)
            edits = reply_object(result.reply, material)
            updated = {}
            for criterion, replacements in edits.items():
                body = material[criterion]["body"]
                if isinstance(replacements, str) and replacements != body:
                    updated[criterion] = replacements
                    continue
                if not isinstance(replacements, list) or not replacements:
                    raise OutputError(f"{criterion} requires a list of edits")
                grouped = parenthesize_text_reads(body, replacements)
                if grouped is not None:
                    updated[criterion] = grouped
                    continue
                for edit in replacements:
                    if not isinstance(edit, dict) or set(edit) not in ({"old", "new"}, {"old", "new", "count"}):
                        raise OutputError(f"{criterion} requires old and new strings")
                    old, new = edit["old"], edit["new"]
                    count = edit.get("count", 1)
                    if (not isinstance(old, str) or not isinstance(new, str) or not old or
                            type(count) is not int or count < 1 or body.count(old) != count):
                        raise OutputError(f"{criterion} edit must match exactly {count} time(s)")
                    body = body.replace(old, new, count)
                if body == material[criterion]["body"]:
                    raise OutputError(f"{criterion} was unchanged")
                updated[criterion] = body
            parse_cases(json.dumps(updated), material)
            break
        except ValueError as exc:
            run.event("test_fix_rejected", {"criteria": list(material), "reason": str(exc)})
            if attempt == run.config.limits.output_fix_attempts:
                raise
            prompt += "\nThe prior response was rejected: " + str(exc) + ". Return a complete corrected edit set."
    for criterion, body in updated.items():
        path, source = sources[criterion]
        path.write_text(source.replace(repr(material[criterion]["body"]), repr(body)), encoding="utf-8")
        state["browser_test_drafts"][criterion] = hashlib.sha256(path.read_bytes()).hexdigest()
        test = material[criterion]["ruling"]["test"]
        state.setdefault("disputes_before_revision", {})[test] = state.get("disputes", {}).get(test, 0)
    # This is the host-owned fixture. Migrate its original 60 s limit only when
    # requalifying a suite, and only if it matches the distributed version.
    fixture = root / "browser_probe.py"
    installed = fixture.read_text(encoding="utf-8")
    current = (Path(__file__).parent / "tools/browser_probe.py").read_text(encoding="utf-8")
    if installed != current and installed.replace("timeout=60)", "timeout=180)", 1) == current:
        fixture.write_text(current, encoding="utf-8")
        run.event("browser_fixture_updated", {"previous_timeout_seconds": 60, "timeout_seconds": 180})


def author(run, state):
    root = run.workspace.path / run.acceptance_dir
    root.mkdir(parents=True, exist_ok=True)
    helper = Path(__file__).parent / "tools/browser_probe.py"
    spec = (run.workspace.path / "SPEC.md").read_text(encoding="utf-8")
    drafts = state.setdefault("browser_test_drafts", {})
    pending = []
    paths = {}
    for criterion in state["criteria"]:
        if not re.fullmatch(r"AC-[1-9]\d*", criterion):
            raise OutputError("Unexpected acceptance criterion ID")
        path = root / ("test_ac_" + criterion[3:].zfill(2) + ".py")
        paths[criterion] = path
        if criterion in drafts:
            if hashlib.sha256(path.read_bytes()).hexdigest() != drafts[criterion]:
                raise OutputError("Independent test draft changed since its checkpoint")
        else:
            pending.append(criterion)
    for start in range(0, len(pending), 3):
        batch = pending[start:start + 3]
        prompt = (
            "Author black-box browser tests for these criteria: " + ", ".join(batch) + ". "
            "Return one JSON object. Each key is the exact AC ID and each value is a string of JavaScript "
            "statements for that single test. It executes inside an async function on a fresh Chromium page "
            "already loaded at the game URL with the clock installed and paused. Use the supplied Playwright "
            "page and Node strict assert. Observe only the public UI, issue real user inputs, and advance "
            "simulated time via await page.clock.runFor(milliseconds). Establish the criterion with behavioral "
            "assertions. A missing or broken game must fail. Do not wrap the code in a function or start a server. "
            "The host handles navigation and teardown. Use the exact public selectors and coordinate system "
            "given below. Return the object in your final answer.\n\nPublic specification:\n" + spec)
        title = "Browser tests " + ", ".join(batch)
        for attempt in range(run.config.limits.output_fix_attempts + 1):
            result = run.session(state, "tester", title, prompt, "readonly", limit=420, reply_only=True)
            try:
                if not result.ok:
                    raise OutputError(result.reason)
                cases = parse_cases(result.reply, batch)
                break
            except (ValueError, OutputError) as error:
                run.event("test_batch_rejected", {"criteria": batch, "reason": str(error)})
                if attempt == run.config.limits.output_fix_attempts:
                    raise
                prompt += "\nThe previous reply was rejected: " + str(error) + ". Return the complete JSON object."
        shutil.copy2(helper, root / "browser_probe.py")
        for criterion, body in cases.items():
            source = ("import unittest\nfrom browser_probe import check_browser\n\n\n"
                      f"class BrowserAcceptance(unittest.TestCase):\n    def test_ac_{criterion[3:]}(self):\n"
                      f"        {criterion!r}\n        check_browser({body!r})\n")
            path = paths[criterion]
            path.write_text(source, encoding="utf-8")
            drafts[criterion] = hashlib.sha256(path.read_bytes()).hexdigest()
        run.commit(state, title + " (unqualified drafts)")
        run.save()
