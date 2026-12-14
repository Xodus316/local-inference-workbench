"""Evidence checks shared by planning, scene approval and final verification."""
from __future__ import annotations

import ast
import re
from typing import Any

from .references import key, identity_match
from .schemas import LayoutReview, PlanAndContract, QualityTarget, QualityVerdict, ReferenceAspect, WorkflowState


def sources(state: WorkflowState) -> dict[str, dict[str, Any]]:
    docs = (state.planner_documentation or {}).get("sources", [])
    images = [*state.reference_images, *state.art_research]
    return {
        **{f"D{i}": doc for i, doc in enumerate(docs, 1) if doc.get("url")},
        **{f"I{i}": img for i, img in enumerate(images, 1) if img.get("path")},
    }


def _key(item: ReferenceAspect) -> tuple[str, str]:
    return item.title.strip().casefold(), item.aspect


def plan_errors(plan: PlanAndContract, state: WorkflowState) -> list[str]:
    errors = []
    references = state.research_intent.references if state.research_intent else []
    expected = {_key(ref) for ref in references}
    actual = {_key(target) for target in plan.quality_targets}
    for title, aspect in sorted(expected - actual):
        errors.append(f"Missing {aspect} quality target for {title}.")
    if len(actual) != len(plan.quality_targets):
        errors.append("Combine standards into one target per reference and aspect.")
    available = sources(state)
    for target in plan.quality_targets:
        prefix = "I" if target.aspect == "art" else "D"
        if target.source_id not in available or not target.source_id.startswith(prefix):
            errors.append(f"{target.title} needs a retrieved {target.aspect} source ({prefix} number).")
        elif target.aspect == "art" and available[target.source_id].get("subject"):
            if key(available[target.source_id]["subject"]) != key(target.title):
                errors.append(f"{target.title} needs its own art reference, not {target.source_id}.")
        elif target.aspect == "gameplay" and _key(target) in expected:
            doc = available[target.source_id]
            if not identity_match(target.title, str(doc.get("title") or ""), doc["url"]) and (
                key(target.title) not in key(str(doc.get("text") or ""))
            ):
                errors.append(f"{target.source_id} does not identify {target.title}.")
        if target.aspect == "gameplay" and target.criterion not in {c.id for c in plan.acceptance_criteria}:
            errors.append(f"Link {target.title} gameplay to an observable AC-n criterion.")
        if not target.title.strip() or not target.standard.strip():
            errors.append("Give a named reference and an observable standard.")
    return errors


def rendering_errors(plan: PlanAndContract, request: str, environment: str, modeled: bool) -> list[str]:
    """Catch explicit blanket bans even when the optional plan checker is skipped."""
    design = "\n".join([plan.stack_and_constraints, plan.public_interface, *plan.non_goals])
    allowed = request + "\n" + environment
    errors = []
    if modeled and re.search(
        r"\b(?:all|only)\s+(?:\w+\s+){0,2}(?:assets|artwork|sprites|graphics)\s+(?:are |must be |will be )?"
        r"(?:procedurally drawn|drawn (?:directly )?(?:on|with|in) canvas|procedural only)"
        r"|\bno (?:image files|runtime images|rendered sprites)\b", design, re.I
    ):
        errors.append("Procedural-only rendering conflicts with the required modeled assets. "
                      "Allow rendered production images alongside procedural effects.")
    ban = r"\b(?:no|forbid|exclude|disable|without)\s+"
    for feature, restriction, explicit in (
        ("renderer", ban + r"(?:external |third-party )?(?:game )?(?:engines?|frameworks?|libraries|renderers?)\b",
         r"\b(?:vanilla|dependency[- ]free|no dependencies|zero dependencies|standard library only)\b"),
        ("camera", ban + r"(?:camera )?(?:panning|zoom(?:ing)?|camera movement)\b",
         r"\b(?:fixed|static|locked|stationary) (?:camera|view|screen)\b"),
    ):
        if (re.search(restriction, design, re.I) and not re.search(restriction, allowed, re.I)
                and not re.search(explicit, allowed, re.I)):
            errors.append(f"Remove the unsupported {feature} ban. Describe the visible result and leave "
                          "implementation choices open within the actual project constraints.")
    return errors


def visual_check_errors(review: LayoutReview | None) -> list[str]:
    if review is None:
        return ["Missing independent visual quality assessment."]
    errors = []
    for name in type(review).model_fields:
        check = getattr(review, name)
        if not check.passed or not check.evidence.strip():
            errors.append(f"{name.replace('_', ' ')}: {check.evidence.strip() or 'missing visual evidence'}")
    return errors


def targets(state: WorkflowState, aspect: str) -> list[QualityTarget]:
    return [target for target in state.quality_targets if target.aspect == aspect]


def gameplay_tests(files: dict[str, str], passed: set[str], criteria: set[str]) -> dict[str, dict[str, str]]:
    """Link named benchmarks to executed Python acceptance cases, including class-level AC tags."""
    linked: dict[str, dict[str, str]] = {ac: {} for ac in criteria}
    for path, source in files.items():
        if not path.endswith(".py"):
            continue
        tree = ast.parse(source)
        for owner in tree.body:
            if not isinstance(owner, ast.ClassDef):
                continue
            for method in owner.body:
                if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                case = f"{owner.name}.{method.name}"
                ids = [key for key in passed if key == case or key.endswith("." + case)]
                if not ids:
                    continue
                body = ast.get_source_segment(source, method) or ""
                tags = re.findall(r"\bAC-\d+\b", (ast.get_docstring(owner) or "") + "\n" + body)
                for ac in criteria.intersection(tags):
                    for key in ids:
                        linked[ac][key] = body[:5000]
    return linked


def assessment_errors(
    required: list[QualityTarget], verdicts: list[QualityVerdict], passed_tests: dict[str, dict[str, str]] | None = None,
) -> list[str]:
    errors = []
    for target in required:
        matches = [item for item in verdicts if _key(item) == _key(target)]
        if len(matches) != 1:
            errors.append(f"Expected one {target.aspect} comparison for {target.title}.")
            continue
        result = matches[0]
        if result.verdict not in {"matches", "exceeds"} or not result.evidence.strip():
            errors.append(f"{target.title} {target.aspect} ({result.verdict}): {result.evidence}")
        if passed_tests is not None and result.test_id not in passed_tests.get(target.criterion, {}):
            errors.append(f"{target.title} needs a passing test for {target.criterion}.")
    return errors
