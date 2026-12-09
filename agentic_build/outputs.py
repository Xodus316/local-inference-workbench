"""What agents hand back. Routing uses it; pass or fail never does.

Documents (SPEC.md) and verdicts (plan check, review, rulings, done) are the
session's final reply, the way a chat answer is: the host saves the reply and
validates it, so no step depends on a model choosing to call a write tool.
A file written to .agentic/out/ is still accepted when the reply is unusable.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from .game_evidence import BrowserReplay

CRITERION = re.compile(r"\bAC-\d+\b")


class Loose(BaseModel):
    model_config = ConfigDict(extra="ignore")


class PlanIssue(Loose):
    severity: Literal["blocker", "minor"]
    criterion: str | None = None
    problem: str
    suggestion: str = ""


class PlanCheck(Loose):
    approved: bool
    is_game: bool = False
    modeled_game_assets: bool = False
    art_targets: list[str] = Field(default_factory=list)
    browser_replay: BrowserReplay | None = None
    issues: list[PlanIssue] = []


class Dispute(Loose):
    test: str
    reason: str


class Diagnosis(Loose):
    route: Literal["implementation", "dispute", "execution"]
    evidence: str
    hypothesis: str
    tests: list[str]


class Done(Loose):
    summary: str = ""
    disputes: list[Dispute] = []


class Finding(Loose):
    severity: Literal["blocker", "major", "minor"]
    file: str = ""
    line: int | None = None
    issue: str
    fix: str = ""


class Review(Loose):
    findings: list[Finding]


class Ruling(Loose):
    test: str
    ruling: Literal["test_wrong", "app_wrong", "spec_ambiguous"]
    explanation: str = ""
    clarification: str | None = None


class Rulings(Loose):
    rulings: list[Ruling]


SCHEMAS = {"plan_check.json": PlanCheck, "done.json": Done, "review.json": Review, "rulings.json": Rulings,
           "diagnosis.json": Diagnosis}
EXAMPLES = {
    "diagnosis.json": '{"route":"implementation","evidence":"specific observation","hypothesis":"specific next check","tests":["exact failing ID"]}',
    "plan_check.json": '{"approved": false, "is_game": false, "issues": [{"severity": "blocker", "criterion": "AC-2", '
                       '"problem": "...", "suggestion": "..."}]}',
    "done.json": '{"summary": "...", "disputes": [{"test": "<exact failing test id>", "reason": "..."}]}',
    "review.json": '{"findings": [{"severity": "major", "file": "src/app.py", "line": 12, "issue": "...", "fix": "..."}]}',
    "rulings.json": '{"rulings": [{"test": "<test id>", "ruling": "test_wrong", "explanation": "...", '
                    '"clarification": null}]}',
}


FENCE = re.compile(r"^\s*(`{3,}|~{3,})\s*([\w+-]*)\s*$")
DOCUMENT_FENCES = {"", "markdown", "md"}


class OutputError(ValueError):
    pass


def _fences(lines: list[str]) -> list[tuple[int, str, str]]:
    found = []
    for index, line in enumerate(lines):
        match = FENCE.match(line)
        if match:
            found.append((index, match.group(1), match.group(2).lower()))
    return found


def document(reply: str) -> str:
    """The Markdown document in a reply: an outer ```markdown fence and any chatter before it are removed.

    Inner code fences survive because the document runs to the last closing
    fence. Without a wrapper fence, text before the first heading is dropped.
    """
    lines = reply.strip().splitlines()
    fences = _fences(lines)
    opening = next(((i, mark) for i, mark, info in fences if info in {"markdown", "md"}), None)
    if opening is None and fences and fences[0][0] == 0 and fences[0][2] == "":
        opening = (0, fences[0][1])
    if opening is not None:
        start, mark = opening
        closing = [i for i, m, info in fences if i > start and info == "" and m[0] == mark[0] and len(m) >= len(mark)]
        if closing:
            return "\n".join(lines[start + 1:closing[-1]]).strip() + "\n"
    heading = next((i for i, line in enumerate(lines) if line.startswith("#")), 0)
    return "\n".join(lines[heading:]).strip() + "\n"


RESPONSES_HEADING = re.compile(r"^#{1,6}\s*Responses to (?:the )?plan check\s*:?\s*$", re.I | re.M)


def split_responses(spec: str) -> tuple[str, str]:
    """(SPEC.md text, the planner's responses to plan-check blockers).

    The planner may end a revised spec with a `## Responses to plan check`
    section explaining why a blocker needs no change. It is not part of the
    spec, so the host removes it and shows it to the next plan check.
    """
    match = RESPONSES_HEADING.search(spec)
    if not match:
        return spec, ""
    return spec[:match.start()].rstrip() + "\n", spec[match.end():].strip()


def top_level_json(text: str) -> list:
    """Every complete JSON object or array in `text` that is not nested in another, in order.

    Each `{` or `[` is tried as the start of a JSON value; after a value is
    decoded the scan resumes at its end, so objects inside an array or a
    wrapper object are never reported as values of their own. Braces in prose
    (such as `src/{a,b}.py`) simply fail to decode and are skipped.
    """
    decoder, values, index = json.JSONDecoder(), [], 0
    while index < len(text):
        if text[index] in "{[":
            try:
                value, end = decoder.raw_decode(text, index)
            except json.JSONDecodeError:
                index += 1
                continue
            values.append(value)
            index = end
        else:
            index += 1
    return values


def parse_reply(reply: str, name: str):
    """Validate the verdict in a reply against the schema for `name`.

    The verdict is the whole reply if it is JSON, otherwise the last top-level
    JSON value in it, fenced or not, so prose and examples before the verdict
    do not matter. That one value must match the schema: a wrong-shaped
    value (an array, a wrapper) fails rather than having an inner object or an
    earlier value promoted in its place.
    """
    text = reply.strip()
    if not text:
        raise OutputError("The final reply was empty")
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        values = top_level_json(text)
        if not values:
            raise OutputError(f"The final reply contains no JSON object for {name}") from None
        value = values[-1]
    try:
        return SCHEMAS[name].model_validate(value)
    except ValidationError as error:
        raise OutputError(f"The final reply is not a valid {name} object: {str(error)[:600]}") from None


def read_file(workspace: Path, name: str):
    path = workspace / ".agentic" / "out" / name
    if not path.is_file():
        raise OutputError(f"Missing .agentic/out/{name}")
    try:
        return SCHEMAS[name].model_validate(json.loads(path.read_text(encoding="utf-8-sig")))
    except (json.JSONDecodeError, ValidationError) as error:
        raise OutputError(f"Invalid .agentic/out/{name}: {str(error)[:600]}") from error


def read(workspace: Path, name: str, reply: str = "", answers: list[str] | tuple = ()):
    """The reply's JSON object if it is valid, else an earlier finished answer's, else a valid file.

    `answers` are earlier turns of the same session that ended normally,
    latest first. They matter when OpenCode compacted the session after the
    model answered and the model then carried on, so its last message is no
    longer the answer.
    """
    try:
        return parse_reply(reply, name)
    except OutputError as reply_error:
        for answer in answers:
            try:
                return parse_reply(answer, name)
            except OutputError:
                continue
        try:
            return read_file(workspace, name)
        except OutputError as file_error:
            if not reply.strip():
                raise file_error
            raise OutputError(f"{reply_error} (and {file_error})") from None


def criteria(spec: str) -> list[str]:
    return sorted(set(CRITERION.findall(spec)), key=lambda c: int(c.split("-")[1]))
