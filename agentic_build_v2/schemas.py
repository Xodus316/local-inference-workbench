"""Typed state and structured-output schemas for the v2 workflow."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrictSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- Structured LLM output contracts -------------------------------------------------------------


class FileEntry(StrictSchema):
    path: str = Field(min_length=1, max_length=300)
    content: str = Field(max_length=120_000)


class AcceptanceCriterion(StrictSchema):
    id: str = Field(pattern=r"^AC-\d+$")
    description: str = Field(min_length=1, max_length=1000)
    observable_check: str = Field(min_length=1, max_length=1000)


class ReferenceAspect(StrictSchema):
    title: str = Field(min_length=1, max_length=160)
    aspect: Literal["art", "gameplay"]


class ReferenceLink(ReferenceAspect):
    # Older checkpoints predate reference IDs. Never override an explicit ID using the label.
    reference_id: str = Field(default="", max_length=20)


class QualityTarget(ReferenceLink):
    standard: str = Field(min_length=1, max_length=800)
    source_id: str = Field(min_length=1, max_length=20)
    criterion: str = Field(default="", max_length=20)


class QualityTargetRepair(StrictSchema):
    quality_targets: list[QualityTarget] = Field(max_length=12)


class QualityVerdict(ReferenceLink):
    verdict: Literal["below", "matches", "exceeds", "unverified"]
    evidence: str = Field(min_length=1, max_length=1200)
    test_id: str = Field(default="", max_length=500)


class GameplayAssessment(StrictSchema):
    verdicts: list[QualityVerdict] = Field(max_length=12)


class VisualSubject(StrictSchema):
    name: str = Field(min_length=1, max_length=100)
    query: str = Field(min_length=1, max_length=220)
    alternate: str = Field(min_length=1, max_length=220)


class ReferenceBrief(StrictSchema):
    exclude_gameplay: list[str] = Field(default_factory=list, max_length=12)
    subjects: list[VisualSubject] = Field(max_length=6)


class ImageDecision(StrictSchema):
    image_id: str = Field(pattern=r"^I[1-9][0-9]*$")
    verdict: Literal["verified", "wrong", "uncertain"]
    evidence: str = Field(min_length=1, max_length=600)


class ReferenceReview(StrictSchema):
    decisions: list[ImageDecision] = Field(max_length=6)


class PlannerDocQueries(StrictSchema):
    """Public factual and visual searches chosen from the request before planning."""
    queries: list[str] = Field(default_factory=list, max_length=4)

    visual_queries: list[str] = Field(default_factory=list, max_length=3)
    rationale: str = Field(default="", max_length=1000)
    references: list[ReferenceAspect] = Field(default_factory=list, max_length=12)

    @field_validator("queries", "visual_queries")
    @classmethod
    def _bounded_queries(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for q in value:
            text = q.strip()
            if not text:
                continue
            if len(text) > 400 or len(text.split()) > 60:
                raise ValueError("Search query exceeds public query length bound")
            if text not in cleaned:
                cleaned.append(text)
        return cleaned


class PlanAndContract(StrictSchema):
    """Planner output: complete spec plus executable interface stubs."""
    goal: str = Field(min_length=1, max_length=4000)
    stack_and_constraints: str = Field(min_length=1, max_length=4000)
    public_interface: str = Field(min_length=1, max_length=16000)
    acceptance_criteria: list[AcceptanceCriterion] = Field(min_length=1, max_length=18)
    contract_files: list[FileEntry] = Field(default_factory=list, max_length=30)
    non_goals: list[str] = Field(default_factory=list, max_length=20)
    is_game: bool = False
    modeled_game_assets: bool = False
    art_subjects: list[str] = Field(default_factory=list, max_length=12)
    svg_mockup: str | None = Field(default=None, max_length=120_000)
    visual_quality_required: bool = False
    quality_targets: list[QualityTarget] = Field(default_factory=list, max_length=12)

    def render_spec_md(self) -> str:
        lines = [
            "# Specification",
            "",
            "## 1. Goal",
            self.goal.strip(),
            "",
            "## 2. Stack and constraints",
            self.stack_and_constraints.strip(),
            "",
            "## 3. Contract files",
            *(f"- `{f.path}`" for f in self.contract_files),
            "",
            "## 4. Public interface",
            self.public_interface.strip(),
            "",
            "## 5. Acceptance criteria",
            *(f"- **{c.id}**: {c.description} *(Observable: {c.observable_check})*" for c in self.acceptance_criteria),
            "",
        ]
        if self.quality_targets:
            lines += ["## Reference quality targets", ""]
            for target in self.quality_targets:
                prefix = f"{target.reference_id}, " if target.reference_id else ""
                lines.append(f"- {target.title} ({prefix}{target.aspect}, {target.source_id}) "
                             f"match or exceed {target.standard} {target.criterion}".rstrip())
            lines.append("")
        if self.art_subjects:
            lines += [
                "## 5b. Visual art subjects (`game-art.json`)",
                *(f"- `{s}`" for s in self.art_subjects),
                "",
            ]
        if self.svg_mockup and self.svg_mockup.strip():
            lines += [
                "## 5c. Planning mockup",
                "```svg",
                self.svg_mockup.strip(),
                "```",
                "",
            ]
        lines += [
            "## 6. Non-goals",
            *(f"- {item}" for item in (self.non_goals or ["None specified."])),
            "",
        ]
        return "\n".join(lines)


class PlanIssue(StrictSchema):
    severity: Literal["blocker", "minor"]
    criterion: str | None = None
    problem: str = Field(min_length=1, max_length=1500)
    suggestion: str = Field(default="", max_length=1500)
    addresses_prior_blocker: str | None = None


class PlanCheckResult(StrictSchema):
    approved: bool
    visual_quality_required: bool = False
    issues: list[PlanIssue] = Field(default_factory=list, max_length=30)
    unsupported_rendering_constraints: list[str] = Field(default_factory=list, max_length=8)
    is_game: bool = False
    modeled_game_assets: bool = False
    browser_replay: dict[str, Any] | None = None


class ArtResearchQueries(StrictSchema):
    """Public reference image search queries for modeled game subjects."""
    queries: list[str] = Field(default_factory=list, max_length=4)

    @field_validator("queries")
    @classmethod
    def _bounded_art_queries(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for q in value:
            text = q.strip()
            if not text or len(text) > 300:
                continue
            if text not in cleaned:
                cleaned.append(text)
        return cleaned


class MockupDraft(StrictSchema):
    svg: str = Field(min_length=1, max_length=60000)


class VisualCheck(StrictSchema):
    passed: bool
    evidence: str = Field(min_length=1, max_length=600)


class LayoutReview(StrictSchema):
    perspective: VisualCheck
    composition: VisualCheck
    relative_scale: VisualCheck


class GraphicsReview(LayoutReview):
    materials: VisualCheck
    lighting: VisualCheck
    detail: VisualCheck
    depth: VisualCheck
    coherence: VisualCheck


class VisualCritiqueResult(StrictSchema):
    """Structured multimodal visual critique comparing rendered gameplay frames against references."""
    keep: Literal["candidate", "prior"] = "candidate"
    status: Literal["ready", "refine"] = "refine"
    shape_ready: bool = True
    graphics: GraphicsReview | None = None
    summary: str = Field(min_length=1, max_length=3000)
    priorities: list[str] = Field(default_factory=list, max_length=6)
    visual_issues: list[str] = Field(default_factory=list, max_length=12)
    verdicts: list[QualityVerdict] = Field(default_factory=list, max_length=12)


class ChangeIntent(StrictSchema):
    preserve_only: bool


class TestBatchOutput(StrictSchema):
    files: list[FileEntry] = Field(min_length=1, max_length=15)
    covered_criteria: list[str] = Field(min_length=1, max_length=30)
    notes: str = Field(default="", max_length=2000)


class Dispute(StrictSchema):
    test: str = Field(min_length=1, max_length=400)
    reason: str = Field(min_length=1, max_length=2000)


class BuilderSummary(StrictSchema):
    summary: str = Field(min_length=1, max_length=4000)
    disputes: list[Dispute] = Field(default_factory=list, max_length=20)


class DiagnosisOutput(StrictSchema):
    hypothesis: str = Field(min_length=1, max_length=2000)
    evidence: str = Field(min_length=1, max_length=2000)
    route: Literal["repair", "dispute", "execution"]
    tests: list[str] = Field(min_length=1, max_length=20)


class Ruling(StrictSchema):
    test: str = Field(min_length=1, max_length=400)
    ruling: Literal["app_wrong", "test_wrong", "spec_ambiguous"]
    explanation: str = Field(min_length=1, max_length=2000)
    clarification: str = Field(default="", max_length=1000)


class ArbitrationOutput(StrictSchema):
    rulings: list[Ruling] = Field(min_length=1, max_length=20)


class ReviewFinding(StrictSchema):
    severity: Literal["blocker", "major", "minor"]
    file: str = Field(default="", max_length=300)
    line: int | None = None
    issue: str = Field(min_length=1, max_length=2000)
    fix: str = Field(default="", max_length=2000)


class ReviewOutput(StrictSchema):
    findings: list[ReviewFinding] = Field(default_factory=list, max_length=40)


# ---- Durable typed workflow state ----------------------------------------------------------------


class FailureSnapshot(BaseModel):
    round: int
    failing_count: int
    failing_ids: list[str] = Field(default_factory=list)
    commit: str
    rolled_back: bool = False


class WorkflowState(BaseModel):
    """Typed, serializable state persisted to state.json after every workflow step."""
    run_id: str
    prompt: str
    tier: Literal["localized", "standard", "interactive"]
    status: Literal["created", "running", "paused", "awaiting_approval", "completed", "incomplete", "failed"] = "created"
    next_step: str = "plan_contract"
    resume_at: str | None = None

    # Git commits anchoring every boundary
    head: str | None = None
    seeded_project: bool = False
    scaffold_commit: str | None = None
    contract_commit: str | None = None
    acceptance_commit: str | None = None
    acceptance_hash: str | None = None

    # Best-known implementation checkpoint for automatic regression rollback
    best_commit: str | None = None
    best_failing: int | None = None

    # Plan & blocker ratchet state
    research_intent: PlannerDocQueries | None = None
    reference_brief: ReferenceBrief | None = None
    reference_checks: list[dict[str, Any]] = Field(default_factory=list)
    planner_documentation: dict[str, Any] | None = None
    criteria: list[str] = Field(default_factory=list)
    contract_paths: list[str] = Field(default_factory=list)
    active_plan_blockers: list[dict[str, Any]] = Field(default_factory=list)
    locked_plan_minors: list[dict[str, Any]] = Field(default_factory=list)
    plan_checked_once: bool = False
    plan_approved: bool = False

    # Independent tests & execution state
    suite_size: int = 0
    suite_ids: list[str] | None = None
    preserve_only: bool | None = None
    recovery_attempts: int = 0
    recovery_commit: str | None = None
    last_verified_commit: str | None = None
    tested_criteria: list[str] = Field(default_factory=list)
    tester_mode: Literal["author", "fix"] = "author"
    tester_feedback: str | None = None
    rulings_to_fix: list[dict[str, Any]] = Field(default_factory=list)

    # Implementation, repair, diagnosis, disputes
    implement_feedback: str | None = None
    last_failing: list[str] = Field(default_factory=list)
    bugs: list[dict[str, Any]] = Field(default_factory=list)
    no_progress_rounds: int = 0
    consecutive_same_failures: int = 0
    previous_failing_signature: list[str] = Field(default_factory=list)
    failure_history: list[FailureSnapshot] = Field(default_factory=list)
    failed_repair_notes: list[str] = Field(default_factory=list)
    diagnoses: list[dict[str, Any]] = Field(default_factory=list)
    dispute_counts: dict[str, int] = Field(default_factory=dict)
    pending_disputes: list[dict[str, Any]] = Field(default_factory=list)
    upheld_tests: list[str] = Field(default_factory=list)

    # Review
    open_findings: list[dict[str, Any]] = Field(default_factory=list)
    minor_findings: list[dict[str, Any]] = Field(default_factory=list)

    # Phase 4: Visual / Game-Art Refinement state
    is_game: bool = False
    modeled_game_assets: bool = False
    art_subjects: list[str] = Field(default_factory=list)
    browser_replay: dict[str, Any] | None = None
    replay_corrected: bool = False
    planning_mockup_image: dict[str, Any] | None = None
    mockup_review: dict[str, Any] | None = None
    reference_images: list[dict[str, Any]] = Field(default_factory=list)
    art_research: list[dict[str, Any]] = Field(default_factory=list)
    visual_quality_required: bool = False
    quality_targets: list[QualityTarget] = Field(default_factory=list)
    approved_scene: str | None = None
    scene_feedback: list[str] = Field(default_factory=list)
    after_first_playable: str = "acceptance"
    visual_evidence: dict[str, Any] = Field(default_factory=dict)
    shape_phase: str | None = None
    finish_phase: str | None = None
    selected_art_phase: str | None = None
    art_retry_notes: str = ""
    art_gate_error: str = ""
    vision_verified: bool = False

    # Telemetry & plugin state
    counters: dict[str, int] = Field(default_factory=lambda: {
        "plan": 0, "tester_attempts": 0, "implement": 0, "repair": 0,
        "diagnose": 0, "arbitrate": 0, "review": 0, "fix": 0, "rollbacks": 0,
        "game_art_research": 0, "game_visuals": 0, "game_shape": 0, "game_revision": 0,
    })
    gpu_swaps: int = 0
    active_model: str | None = None
    elapsed_seconds: float = 0.0
    plugin_state: dict[str, Any] = Field(default_factory=dict)
    stop_reason: str | None = None
    error: str | None = None
    report: dict[str, Any] | None = None

    @field_validator("criteria")
    @classmethod
    def _unique_criteria(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))
