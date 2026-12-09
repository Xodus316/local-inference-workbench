"""Task prompts for each step. Long material goes in .agentic/in/ files, not the prompt.

Documents and verdicts come back as the session's final reply, which the host
saves and validates; only code and tests are written with tools.
"""
from __future__ import annotations

from .outputs import EXAMPLES
from .runner import expand, make


def _commands(config) -> str:
    c = config.commands
    lines = [f"- Build: `{c.build}`" if c.build else "- Build: none",
             f"- Developer tests: `{c.dev_tests}`",
             f"- Acceptance tests (owned by the independent tester, under `{c.acceptance_dir}/`): `{c.acceptance}`"]
    lines += [f"- Lint: `{cmd}`" for cmd in c.lint]
    return expand("\n".join(lines), python=make(config.sandbox).python)


def _env(config) -> str:
    notes = config.environment_notes.strip()
    return f"\n\nEnvironment:\n{notes}" if notes else ""


MAX_QUOTED_REPLY = 12_000


def _output(name: str) -> str:
    return (f"Your final message must be only this JSON object, with no other text before or after it "
            f"(the host reads it from your reply):\n{EXAMPLES[name]}")


def _quoted(reply: str) -> str:
    reply = reply.strip() or "(empty)"
    if len(reply) > MAX_QUOTED_REPLY:
        reply = reply[:MAX_QUOTED_REPLY] + "\n[... truncated]"
    return f"<<<\n{reply}\n>>>"


MAX_INLINE_DOCUMENT = 60_000


def _inline(text: str, limit: int = MAX_INLINE_DOCUMENT) -> str:
    text = text.strip()
    if len(text) > limit:
        text = text[:limit] + "\n[... truncated]"
    return f"<<<\n{text}\n>>>"


def plan(config, request: str, issues: list | None, rejected: tuple[str, str] | None = None,
         current_spec: str | None = None) -> str:
    """`issues` are plan-checker findings on `current_spec`; `rejected` is (problem, previous reply).

    A revision gets the current SPEC.md in the prompt itself, so it never
    depends on the planner choosing to open the file.
    """
    revision = ""
    if issues:
        revision = ("\n\nThis is a revision. The current SPEC.md is:\n"
                    f"{_inline(current_spec or '(missing)')}\n\n"
                    "The plan checker raised these issues with it:\n"
                    + "\n".join(f"- [{i['severity']}] {i.get('criterion') or ''} {i['problem']} "
                                 f"Suggestion: {i.get('suggestion', '')}" for i in issues)
                    + "\n\nReply with the complete revised SPEC.md. Start from the current SPEC.md above and change "
                    "only what the blockers require: keep every other requirement, criterion and detail, with the "
                    "same wording. Do not drop or weaken anything the blockers do not concern. If a blocker is "
                    "mistaken (the spec already covers it, or its premise is false), leave that part unchanged and "
                    "explain why in a final section headed exactly `## Responses to plan check`, one bullet per "
                    "blocker. The host removes that section from SPEC.md and shows it to the plan checker.")
    if rejected:
        problem, previous = rejected
        revision += (f"\n\nYour previous reply could not be used as SPEC.md: {problem}\n"
                     f"Your previous reply was:\n{_quoted(previous)}\n"
                     "Reply again with the complete SPEC.md, fixing that problem.")
    return f"""You are the planner. Turn the user's request into a precise, buildable specification.
For an existing project, describe the requested change and the public behavior to preserve.
Group examples of the same requirement under one observable criterion. A localized change usually
needs only a few criteria. Use additional criteria when there are distinct requirements or dependencies.
Do not turn implementation suggestions, repeated examples, or workflow mechanics into product requirements.

User request:
<<<
{request}
>>>

Write the specification with these sections:
1. Goal: one paragraph.
2. Stack and constraints: languages, libraries allowed, what must not be used.
3. Files: every source file to create and its purpose.
4. Public interface: how users and tests interact with the result (CLI, HTTP routes, DOM elements and accessible names, functions). Black-box tests will rely only on this.
5. Acceptance criteria: a numbered list using ids `AC-1`, `AC-2`, ... Each criterion must be observable through the public interface, unambiguous and independently testable. Cover the whole request, including errors and edge cases.
6. Non-goals.
For a visual game, include an original static SVG mockup of a representative gameplay moment in a fenced `svg` block before the non-goals. Show the camera, subjects, effects and HUD at 1440 × 900 using a viewBox. Use inline shapes, paths, colours and text. Use the requested visual references. This image is a planning target.

These host commands will build and test the project; plan for them:
{_commands(config)}{_env(config)}

The brief, environment and any existing specification needed for this step are supplied above. Work from those inputs. Return a concise, complete SPEC.md in Markdown now. Use one observable outcome per acceptance criterion. Later stages implement and test the project. The host saves your final message as `SPEC.md`.{revision}"""


def plan_check(config, request: str, changes: str = "", responses: str = "") -> str:
    """`changes` is the diff from the previous SPEC.md; `responses` are the planner's answers to blockers."""
    revision = ""
    if changes:
        revision += ("\n\nThis SPEC.md is a revision. Its changes from the previous version:\n"
                     f"{_inline(changes, 30_000)}\n"
                     "The revision was only meant to fix the previous blockers. Anything it dropped or weakened that "
                     "those blockers did not ask to change is a blocker.")
    if responses:
        revision += ("\n\nThe planner disagreed with some previous blockers and left those parts unchanged:\n"
                     f"{_inline(responses, 12_000)}\n"
                     "Withdraw a blocker the planner showed to be wrong. Keep it only if you can point to the text in "
                     "SPEC.md or the request, or a fact, that makes it a problem.")
    return f"""You are the plan checker and will later build this plan. Read `SPEC.md` and the user's request.

User request:
<<<
{request}
>>>

Check that:
- every part of the request is covered by acceptance criteria;
- every AC-n is observable through the public interface, unambiguous and testable by someone who cannot read the source;
- the plan can be built with these commands and environment:
{_commands(config)}{_env(config)}

Use only these issue severities: `blocker` if building or testing the plan would go wrong without a fix, and `minor` for all other issues. For software people interact with, check that SPEC.md states the resulting state after every user action (for example start, pause, resume, restart and errors); an action whose outcome could be read two ways is a blocker. Before raising a blocker, check that SPEC.md does not already cover it. A belief about what a tool, library or browser API can or cannot do, which you have not verified, is `minor`. Set `approved` to true when there are no blockers. Do not edit any file.{revision}
Set `is_game` to true when the deliverable is a playable game with a visual interface, including changes to such a game. Game-related websites, tools, libraries and nonvisual programs should use false.
Set `modeled_game_assets` to true if recognizable three-dimensional forms or sprites rendered from models are important to the requested look. Consider subjects of any kind and the user's intended art style.
For updates to an existing game with game-art.lock.json, set `art_targets` to the stable IDs the user wants revised. Use ["*"] for an explicitly game-wide art redesign. An empty list preserves previously approved assets and allows new subjects.
For a static browser game also return `browser_replay` with `entry` (the project-relative HTML entry in the spec) and exactly three sequential `shots`. Each shot has a short `label` and an ordered `actions` array. Start play, exercise real controls, then show a busy moment and a closely spaced follow-up that exposes animation timing. Actions are {{"kind":"click","value":"CSS selector"}}, {{"kind":"left","x":720,"y":450}}, {{"kind":"right","x":720,"y":450}}, {{"kind":"key","value":"ArrowRight"}} or {{"kind":"wait","ms":250}}. Use 1440 × 900 coordinates and a maximum of eight actions per shot. A project-native capture command can handle other platforms.
{_output("plan_check.json")}"""


def game_visuals(config) -> str:
    return f"""Refine the graphics and user interface of the working game in this checkout. Read SPEC.md and inspect the implementation first.
Play through the normal entry point using available preview tools. Inspect the default play scale and a busy gameplay moment. Make concrete improvements to the most important visual weaknesses: recognizable silhouettes, readable action, visual hierarchy, contrast, and controls and status displays that fit the viewport. Use any supplied visual references and preserve the requested style.
Keep the controls, rules, balance, public interfaces and test expectations intact. Edit the game and its assets directly. Use the host's screenshot feedback as visual evidence. Keep temporary preview tools and captures out of the delivered game. Check the revised game in its normal play flow using the available tools and run the developer checks. Summarize the changes and the checks you actually performed.
{_commands(config)}{_env(config)}"""


def implement(config, feedback: str | None) -> str:
    retry = f"\n\nThe host ran the gates after your previous attempt and they failed:\n<<<\n{feedback}\n>>>\nFix the cause." if feedback else ""
    return f"""You are the implementer. Build the complete project described in `SPEC.md`.

- Start by creating every file listed in SPEC.md, so a first working version exists early; then test and refine it. Sessions are time-limited, and the host runs the gates after each one.
- Create every file listed in SPEC.md and satisfy every acceptance criterion.
- Use the commands and environment described here. Do not investigate test harnesses, other folders on the system, or how the independent tests will run; if a tool is unclear, try it briefly on your own files.
- Write your own developer tests (not under `{config.commands.acceptance_dir}/`) and run them.
- Run the build and your tests, fix failures, and repeat until they pass.
- Do not create or edit anything under `{config.commands.acceptance_dir}/`; an independent tester owns it.

Host commands:
{_commands(config)}{_env(config)}

When everything passes, finish with a summary of what you built.
{_output("done.json")}{retry}"""


def continue_after_output_limit(task: str) -> str:
    return (f"{task}\n\nYour previous session on this task ended because one turn used your whole output "
            "allowance on reasoning before you acted. Everything written so far is still in the workspace; continue "
            "from it. Work in small steps: keep each turn's reasoning short, write or edit a file, run it, then think "
            "about the next step.")


def author_test_group(config, criteria: list[str], spec: str) -> str:
    command = expand(config.commands.acceptance, python=make(config.sandbox).python)
    return f"""You are the independent tester. Return one JSON object mapping new file paths to complete source strings.
Paths are relative to `{config.commands.acceptance_dir}/`. Use distinct filenames for this group.
Your only output is the file map. The host writes the files and executes the tests.

Write black-box tests for these criteria only: {", ".join(criteria)}.
Use the public interface in the specification. Include each criterion ID in a test name or docstring.
Tests must be discovered separately on an empty application and fail there because the behavior is missing.
Use assertions that check the stated behavior, with no skipped tests.
The host will run this acceptance command: {command}{_env(config)}

SPEC.md
{spec}"""


def author_tests(config, criteria: list[str], feedback: str | None) -> str:
    fix = f"\n\nThe host checked your previous suite and found problems:\n<<<\n{feedback}\n>>>\nFix them." if feedback else ""
    return f"""You are the independent tester. Write black-box acceptance tests for `SPEC.md`.

- Put every test under `{config.commands.acceptance_dir}/`. Do not edit any other file.
- Test only through the public interface described in SPEC.md. Do not depend on internal names or file layout beyond it.
- Cover every acceptance criterion: {", ".join(criteria) or "(none listed)"}. Put the criterion id (for example `AC-3`) in each test's name or docstring.
- Every test must fail on an empty project and pass only when the behavior is right. No skipped tests, no assertions that always pass.
- The acceptance command writes JUnit XML and must work as written:
{_commands(config)}{_env(config)}

You may run the acceptance command. Failing tests against the current code are expected and are reported to a separate repair step; do not try to make the application pass.
Finish with a summary of the suite.
{_output("done.json")}{fix}"""


def fix_tests(config, rulings: list[dict], feedback: str | None) -> str:
    items = "\n".join(f"- {r['test']}: {r['explanation']}" + (f" Clarification: {r['clarification']}" if r.get('clarification') else "")
                      for r in rulings)
    extra = f"\n\nThe host also found:\n<<<\n{feedback}\n>>>" if feedback else ""
    return f"""You are the independent tester. An arbiter ruled that these acceptance tests are wrong under `SPEC.md`:
{items}

Fix only those tests, under `{config.commands.acceptance_dir}/`. Keep them strict, keep the criterion ids, and make sure they still fail on an empty project.
{_commands(config)}{_env(config)}
Finish with a summary.
{_output("done.json")}{extra}"""


def repair(config, bugs_file: str, upheld: list[str]) -> str:
    upheld_note = ("\n\nAn arbiter already ruled these tests correct; fix the application for them: " + ", ".join(upheld)) if upheld else ""
    return f"""You are the repairer. Independent acceptance tests are failing. The failures are in `{bugs_file}`.

- Read the failing tests under `{config.commands.acceptance_dir}/` and the relevant source, find the root causes and fix the application.
- You may run every command, including the acceptance command, but you must not edit anything under `{config.commands.acceptance_dir}/`. The host reverts such edits.
- Keep the developer tests passing and update them if behavior changed.
- If you are convinced a test contradicts `SPEC.md`, do not work around it: list it as a dispute with the exact test id and the SPEC text it contradicts.
- Check that the test establishes the preconditions for its assertions. If a host observation or minimal reproduction explains the failure, report that evidence promptly. Keep temporary diagnostics outside the deliverable.

Host commands:
{_commands(config)}{_env(config)}

When done, finish with your summary and any disputes.
{_output("done.json")}{upheld_note}"""


def arbitrate(config, disputes_file: str) -> str:
    return f"""You are the arbiter and the author of `SPEC.md`. The disputed acceptance tests, reasons and failures are in `{disputes_file}`. Decide each case independently from the public specification.

For each disputed test, read the test under `{config.commands.acceptance_dir}/` and decide using SPEC.md only:
- `app_wrong`: the test matches SPEC.md; the application must change.
- `test_wrong`: the test demands something SPEC.md does not say or contradicts it.
- `spec_ambiguous`: SPEC.md allows both readings. Give a one-sentence `clarification` that settles it.
Do not edit any file.
{_output("rulings.json")}"""


def review(config, diff_file: str, lint_file: str) -> str:
    return f"""You are the code reviewer. Review the project against `SPEC.md` and established best practices for its language and stack.

- The changes since the plan are in `{diff_file}`; linter output is in `{lint_file}`. Read source files as needed.
- Look for correctness bugs the tests might miss, security problems, broken error handling, dead or duplicated code, unclear structure and anything SPEC.md requires that is missing.
- Severity: `blocker` = wrong or unsafe behavior for what SPEC.md covers; `major` = a real defect or maintainability problem that should be fixed before delivery; `minor` = optional polish, including robustness for situations SPEC.md does not ask for (for example inputs far larger than it describes).
- You only report. Do not edit any file, even to fix a finding: the builder fixes them. Answer once with a JSON object with a `findings` list and stop. Use {{"findings": []}} when there are no findings.
{_output("review.json")}"""


def fix_findings(config, findings_file: str) -> str:
    return f"""You are the repairer. A code review found problems listed in `{findings_file}`. Fix every blocker and major finding.

- Do not edit anything under `{config.commands.acceptance_dir}/`.
- Keep the build, developer tests and acceptance tests passing; run them before finishing.
Host commands:
{_commands(config)}{_env(config)}
When done, finish with your summary and any disputes.
{_output("done.json")}"""


def fix_output(name: str, error: str, previous: str, task: str, hit_limit: bool = False) -> str:
    limit = ("\nYour previous session ran out of output tokens while reasoning, before it answered. Keep your "
             "reasoning brief and give the answer early." if hit_limit else "")
    return f"""You were given this task:
{_quoted(task)}

Your answer could not be used: {error}{limit}
Your previous final message was:
{_quoted(previous)}

Answer again. Do not change any file. Begin your final message with `{{` and end it with `}}`: no words before or after the JSON object.
{_output(name)}"""
