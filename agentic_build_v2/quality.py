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


def reference_catalog(state: WorkflowState) -> dict[str, dict[str, Any]]:
    """Assign IDs in frozen research order. Image replacements keep their original slot."""
    refs = state.research_intent.references if state.research_intent else []
    catalog = {}
    available = sources(state)
    for ref in refs:
        if any(_key(ref) == (r["title"].strip().casefold(), r["aspect"]) for r in catalog.values()):
            continue
        eligible = []
        for sid, record in available.items():
            if ref.aspect == "art" and sid.startswith("I"):
                # User-provided images have no search subject. Vision validates them separately.
                if not record.get("subject") or key(record["subject"]) == key(ref.title):
                    eligible.append(sid)
            elif ref.aspect == "gameplay" and sid.startswith("D"):
                if (identity_match(ref.title, str(record.get("title") or ""), record["url"])
                        or key(ref.title) in key(str(record.get("text") or ""))):
                    eligible.append(sid)
        catalog[f"R{len(catalog) + 1}"] = dict(title=ref.title, aspect=ref.aspect,
                                              source_ids=eligible, required=True)
    # Subject studies may get their own art standard, but cannot replace a requested benchmark.
    for sid, image in available.items():
        if (sid.startswith("I") and image.get("subject")
                and not any(sid in r["source_ids"] for r in catalog.values())):
            catalog[f"R{len(catalog) + 1}"] = dict(title=image["subject"], aspect="art",
                                                  source_ids=[sid], required=False)
    return catalog


def plan_errors(plan: PlanAndContract, state: WorkflowState) -> list[str]:
    errors = []
    catalog = reference_catalog(state)
    available = sources(state)
    seen = set()
    for target in plan.quality_targets:
        rid = target.reference_id
        if not rid:
            # Compatibility with older clients using the exact canonical title and aspect.
            ids = [i for i, r in catalog.items()
                   if (r["title"].strip().casefold(), r["aspect"]) == _key(target)]
            if len(ids) == 1:
                rid = target.reference_id = ids[0]
        ref = catalog.get(rid)
        if (catalog or rid) and not ref:
            errors.append(f"Unknown reference_id {rid!r} for {target.title}. Use the assigned reference IDs.")
            continue
        link = rid or _key(target)
        if link in seen:
            errors.append(f"Duplicate target for {rid or target.title}. Return one per reference and aspect.")
        seen.add(link)
        if ref and target.aspect != ref["aspect"]:
            errors.append(f"{rid} requires aspect {ref['aspect']}.")
        prefix = "I" if target.aspect == "art" else "D"
        if target.source_id not in available or not target.source_id.startswith(prefix):
            errors.append(f"{target.title} needs a retrieved {target.aspect} source ({prefix} number).")
        elif ref and target.source_id not in ref["source_ids"]:
            errors.append(f"{target.source_id} cannot support {rid} ({ref['title']}). "
                          f"Eligible sources: {ref['source_ids']}.")
        if target.aspect == "gameplay" and target.criterion not in {c.id for c in plan.acceptance_criteria}:
            errors.append(f"Link {target.title} gameplay to an observable AC-n criterion.")
        if not target.title.strip() or not target.standard.strip():
            errors.append("Give a named reference and an observable standard.")
    for rid, ref in catalog.items():
        if ref["required"] and rid not in seen:
            errors.append(f"Missing {ref['aspect']} quality target for {rid} ({ref['title']}).")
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
    for item in verdicts:
        if item.reference_id and not any(t.reference_id == item.reference_id and t.aspect == item.aspect
                                         for t in required):
            errors.append(f"Unexpected comparison ID or aspect: {item.reference_id} ({item.aspect}).")
    for target in required:
        unique_label = sum(_key(t) == _key(target) for t in required) == 1
        matches = [item for item in verdicts if item.aspect == target.aspect and (
            item.reference_id == target.reference_id if item.reference_id
            else unique_label and _key(item) == _key(target)
        )]
        if len(matches) != 1:
            errors.append(f"Expected one {target.aspect} comparison for {target.title}.")
            continue
        result = matches[0]
        if result.verdict not in {"matches", "exceeds"} or not result.evidence.strip():
            errors.append(f"{target.title} {target.aspect} ({result.verdict}): {result.evidence}")
        if passed_tests is not None and result.test_id not in passed_tests.get(target.criterion, {}):
            errors.append(f"{target.title} needs a passing test for {target.criterion}.")
    return errors
