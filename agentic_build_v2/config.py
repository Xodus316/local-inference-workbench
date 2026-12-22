"""Typed configuration for the two-model, contract-first coding workflow."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ModelProfile(StrictModel):
    """Connection and generation budget for a single local model backend."""
    kind: Literal["openai", "ollama", "scripted"] = "openai"
    model: str = "auto"
    base_url: str = "http://127.0.0.1:18080/v1"
    api_key_env: str | None = None
    context: int = Field(65536, ge=4096)
    output_tokens: int = Field(16384, ge=512)
    thinking_token_budget: int | None = Field(8192, ge=256)
    reasoning_effort: str | None = None
    temperature: float = Field(0.6, ge=0.0, le=2.0)
    top_p: float = Field(0.95, ge=0.0, le=1.0)
    supports_json_schema: bool = True
    stream: bool = True
    send_thinking_budget_in_body: bool = False

    @model_validator(mode="after")
    def _validate_budgets(self):
        if self.output_tokens >= self.context:
            raise ValueError("output_tokens must be strictly smaller than context")
        if self.thinking_token_budget is not None and self.thinking_token_budget >= self.output_tokens:
            raise ValueError("thinking_token_budget must leave headroom below output_tokens for the final reply")
        return self


class TwoModelRoles(StrictModel):
    """Phase-grouped role routing for single-GPU residency (1-2 GPU swaps per run).

    - Phase 1 (`planner`, `plan_checker`, `tester`) -> `verifier` (e.g. HyperQwen)
    - Phase 2 (`implementer`, `repairer`) -> `builder` (e.g. HyperInkling)
    - Phase 3 (`arbiter`, `reviewer`, `fixer`) -> `phase3` if configured (e.g. Qwen4 Seal2),
      otherwise falls back to `verifier` (arbiter/reviewer) and `builder` (fixer).
    """
    verifier: str
    builder: str
    phase3: str | None = None
    planner: str | None = None
    plan_checker: str | None = None
    tester: str | None = None
    arbiter: str | None = None
    reviewer: str | None = None
    implementer: str | None = None
    repairer: str | None = None
    fixer: str | None = None
    game_artist: str | None = None
    visual_critic: str | None = None

    def model_for(self, role: str) -> str:
        override = getattr(self, role, None)
        if override:
            return override
        if role in {"planner", "plan_checker", "tester"}:
            return self.verifier
        if role in {"implementer", "repairer"}:
            return self.builder
        if role in {"arbiter", "reviewer"}:
            return self.phase3 or self.verifier
        if role in {"fixer", "game_artist", "visual_critic"}:
            return self.phase3 or self.builder
        raise KeyError(f"Unknown workflow role: {role}")


PhaseRoles = TwoModelRoles


class Commands(StrictModel):
    """Host-owned verification commands. Placeholders: {python}, {junit}."""
    setup: str | None = None
    build: str | None = None
    dev_tests: str | None = None
    acceptance: str
    lint: list[str] = Field(default_factory=list)
    acceptance_dir: str = "tests/acceptance"


class Sandbox(StrictModel):
    kind: Literal["local", "docker"] = "docker"
    image: str | None = "python:3.12-slim"
    gate_network: str = "none"
    extra_mounts: list[str] = Field(default_factory=list)
    allow_host_shell: bool = False
    must_not_exist: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate(self):
        if self.kind == "docker" and not self.image:
            raise ValueError("docker sandbox requires an image")
        return self


class Limits(StrictModel):
    """Explicit bounds on iterations, tool turns, tokens, and wall-clock time."""
    plan_revisions: int = Field(2, ge=0)
    test_author_attempts: int = Field(3, ge=1)
    test_group_size: int = Field(4, ge=1)
    implement_attempts: int = Field(2, ge=1)
    repair_rounds: int = Field(8, ge=1)
    no_progress_rounds: int = Field(3, ge=1)
    final_repair_attempts: int = Field(1, ge=0, le=5)
    review_rounds: int = Field(3, ge=0)
    disputes_per_test: int = Field(1, ge=0)
    max_arbitrations: int = Field(3, ge=1)
    structured_retries: int = Field(2, ge=0)
    max_tool_turns: int = Field(65, ge=1)
    command_timeout_seconds: int = Field(120, ge=5)
    llm_timeout_seconds: int = Field(300, ge=10)
    wall_clock_seconds: int = Field(3600, ge=60)
    max_tool_output_chars: int = Field(8000, ge=500)
    bytes_per_token: float = Field(3.2, ge=1.0, le=8.0)


class PlannerResearchConfig(StrictModel):
    """Host-owned factual and visual reference research before planning."""
    enabled: bool = True
    provider: Literal["exa", "ollama", "brave"] = "exa"
    max_queries: int = Field(2, ge=1, le=4)
    timeout_seconds: int = Field(15, ge=1, le=60)
    results_per_query: int = Field(3, ge=1, le=5)


class GameArtConfig(StrictModel):
    """Optional Phase 4 visual/art refinement loop for interactive browser games."""
    enabled: bool = False
    web_research: bool = True
    use_blender: bool = True
    require_blender_assets: bool = True
    artist_image: str | None = None
    scene_attempts: int = Field(2, ge=1, le=5)
    shape_rounds: int = Field(2, ge=0, le=5)
    finish_rounds: int = Field(2, ge=1, le=5)
    silhouette_iou: float = Field(0.85, ge=0.1, le=1.0)
    vision_backend: Literal["active_model", "ollama"] = "active_model"
    vision_model: str | None = None
    vision_port: int = Field(11434, ge=1, le=65535)
    vision_device: Literal["gpu", "cpu"] = "gpu"
    visual_references: list[dict[str, str]] = Field(default_factory=list)
    max_artist_turns: int = Field(60, ge=1)


class Config(StrictModel):
    models: dict[str, ModelProfile]
    roles: TwoModelRoles
    commands: Commands
    sandbox: Sandbox = Field(default_factory=Sandbox)
    limits: Limits = Field(default_factory=Limits)
    planner_research: PlannerResearchConfig = Field(default_factory=PlannerResearchConfig)
    game_art: GameArtConfig = Field(default_factory=GameArtConfig)
    general_lineup_pin: str | None = None
    tier: Literal["auto", "localized", "standard", "interactive"] = "auto"
    plugin: Literal["python", "browser"] = "python"
    tester_uses_tools: bool = False
    approve_plan: bool = False
    skip_plan_check: bool = False
    skip_review_for_localized: bool = False
    environment_notes: str = ""

    @model_validator(mode="after")
    def _validate_models(self):
        for role in (
            "verifier", "builder", "phase3", "planner", "plan_checker", "tester",
            "arbiter", "reviewer", "implementer", "repairer", "fixer", "game_artist", "visual_critic",
        ):
            name = getattr(self.roles, role)
            if name is not None and name not in self.models:
                raise ValueError(f"Role {role!r} references unknown model profile {name!r}")
        return self

    def profile_for(self, role: str) -> tuple[str, ModelProfile]:
        name = self.roles.model_for(role)
        return name, self.models[name]

    def inline_char_budget(self, role: str, prompt_text: str) -> int:
        """Compute safe inline character budget using token-to-byte conversion (never mixing bytes and tokens)."""
        _, profile = self.profile_for(role)
        prompt_tokens = int(len(prompt_text.encode("utf-8")) / self.limits.bytes_per_token) + 512
        usable_tokens = profile.context - profile.output_tokens - prompt_tokens - 1024
        if usable_tokens <= 0:
            return 0
        return int(usable_tokens * self.limits.bytes_per_token)


def load_config(path: str | Path) -> Config:
    return Config.model_validate(json.loads(Path(path).read_text(encoding="utf-8-sig")))
