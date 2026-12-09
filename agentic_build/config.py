"""Run configuration for the agentic build prototype.

The operator owns everything that decides pass or fail: the commands, the
sandbox image and the limits. Models only choose how to write code and tests.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from .game_evidence import VisualReference

ROLES = ("planner", "plan_checker", "implementer", "tester", "repairer", "reviewer", "arbiter")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HyperQwenLaunch(Strict):
    """Overrides for the pinned HyperQwen launch; defaults come from examples/hyperqwen."""
    port: int = Field(18031, ge=1024, le=65535)
    bind: str = "127.0.0.1"
    image: str | None = None
    environment: dict[str, str] | None = None
    mounts: list[str] | None = None
    start_command: list[str] = ["single"]
    shm_size: str = "1g"
    gpu: str = "device=0"
    network: str | None = None  # Docker network shared with sandboxed agents
    ready_timeout_seconds: int = Field(1200, ge=30)


class ModelProfile(Strict):
    kind: Literal["hyperqwen", "ollama", "openai", "scripted", "general"]
    model: str = "auto"  # Ollama tag, OpenAI-compatible id, or "auto" to discover from /v1/models
    base_url: str | None = None  # As the orchestrator reaches it, e.g. http://127.0.0.1:11434
    agent_base_url: str | None = None  # As a sandboxed agent reaches it; defaults to base_url
    api_key_env: str | None = None
    context: int = Field(32768, ge=4096)
    output_tokens: int = Field(16384, ge=1024)
    reasoning_effort: str | None = None
    temperature: float = 1.0
    top_p: float = 0.95
    hyperqwen: HyperQwenLaunch | None = None

    @model_validator(mode="after")
    def _check(self):
        if self.kind in {"ollama", "openai"} and not self.base_url:
            raise ValueError(f"{self.kind} models need base_url")
        if self.kind == "hyperqwen" and self.hyperqwen is None:
            self.hyperqwen = HyperQwenLaunch()
        return self


class Roles(Strict):
    planner: str
    plan_checker: str
    implementer: str
    tester: str
    repairer: str
    reviewer: str
    arbiter: str
    game_artist: str | None = None


class Commands(Strict):
    """Shell commands run by the host. Placeholders: {python}, {junit}."""
    setup: str | None = None
    capture_game: str | None = None  # Optional project-native replay writing .agentic/out/frame-{1,2,3}.png
    build: str | None = None
    preflight: list[str] = []  # Cheap project-native checks, before broad gates.
    focused_tests: str | None = None  # Reads .agentic/in/failed-tests.json, writes {junit}.
    dev_tests: str
    acceptance: str  # Must write JUnit XML to {junit}
    lint: list[str] = []
    acceptance_dir: str = "tests/acceptance"


class Sandbox(Strict):
    kind: Literal["local", "docker"] = "docker"
    image: str | None = None
    gate_network: str = "none"
    agent_network: str = "bridge"
    opencode_binary: str | None = None  # Host path to a Linux OpenCode executable, mounted read-only
    extra_mounts: list[str] = []
    allow_host_shell: bool = False  # local mode only: lets agents run shell commands on this machine
    # Paths that must not exist in the sandbox image, such as a held-out evaluator. Agents can read anything in
    # the image, so the host checks these are absent before the first step and refuses to run otherwise.
    must_not_exist: list[str] = []

    @model_validator(mode="after")
    def _check(self):
        if self.kind == "docker" and not self.image:
            raise ValueError("docker sandbox needs an image")
        return self


class Agent(Strict):
    kind: Literal["opencode", "scripted"] = "opencode"
    browser_test_batches: bool = False
    browser_checkpoint_recovery: bool = False
    executable: str | None = None  # Local OpenCode executable (local sandbox mode)


class Limits(Strict):
    test_group_size: int = Field(3, ge=1)
    verdict_seconds: int = Field(360, ge=30)
    plan_revisions: int = Field(2, ge=0)
    implement_attempts: int = Field(3, ge=1)
    tester_fix_attempts: int = Field(2, ge=0)
    repair_rounds: int = Field(8, ge=1)
    no_progress_rounds: int = Field(3, ge=1)
    review_rounds: int = Field(2, ge=0)
    game_shape_rounds: int = Field(3, ge=1, le=10)
    game_finish_rounds: int = Field(3, ge=1, le=10)
    game_silhouette_iou: float = Field(0.9, gt=0, le=1)
    disputes_per_test: int = Field(1, ge=0)
    output_fix_attempts: int = Field(1, ge=0)
    wall_clock_seconds: int = Field(7200, ge=60)
    session_timeout_seconds: int = Field(3600, ge=30)
    # Longest single implementer or repairer session. When it ends the host runs the gates and starts the next
    # attempt with their result, so a builder that has lost its way hears about it early. Unset: session_timeout.
    builder_session_seconds: int | None = Field(None, ge=60)
    session_steps: int = Field(200, ge=5)
    command_timeout_seconds: int = Field(900, ge=10)
    max_bugs_per_round: int = Field(30, ge=1)


class GeneralDeployment(Strict):
    checkout: Path
    pin: Path
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class Config(Strict):
    general_lineup: GeneralDeployment | None = None
    game_artist_web_research: bool = True
    visual_references: list[VisualReference] = Field(default_factory=list, max_length=3)
    vision_model: str | None = None  # Installed local Ollama vision tag. Unset discovers a vision-capable tag.
    vision_port: int = Field(default=11434, ge=1, le=65535)
    vision_device: Literal["cpu", "gpu"] = "cpu"
    models: dict[str, ModelProfile]
    roles: Roles
    commands: Commands
    sandbox: Sandbox = Sandbox(kind="local")
    agent: Agent = Agent()
    limits: Limits = Limits()
    approve_plan: bool = False
    environment_notes: str = ""

    @model_validator(mode="after")
    def _roles_exist(self):
        for profile in self.models.values():
            if (profile.kind == "general") != (self.general_lineup is not None):
                raise ValueError("General model profiles require one shared General deployment")
        missing = {getattr(self.roles, r) for r in ROLES} - set(self.models)
        if self.roles.game_artist is None and "seal2" in self.models:
            self.roles.game_artist = "seal2"
        if self.roles.game_artist is not None and self.roles.game_artist not in self.models:
            missing.add(self.roles.game_artist)
        if missing:
            raise ValueError("roles reference unknown model profiles: " + ", ".join(sorted(missing)))
        return self

    def profile(self, role: str) -> tuple[str, ModelProfile]:
        name = getattr(self.roles, role)
        return name, self.models[name]


def load(path: str | Path) -> Config:
    return Config.model_validate(json.loads(Path(path).read_text(encoding="utf-8-sig")))
