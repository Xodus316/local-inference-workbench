"""Single-GPU hardware lease adapter for Glimmer and the General backends.

Reuses the exact-owner stop, transport drain, and manifest verification from
`examples/hyperqwen/general_lineup.py` while keeping Phase 1 / Phase 2 / Phase 3
routing cleanly owned by `agentic_build_v2`.
"""
from __future__ import annotations

import json
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from .config import Config, ModelProfile, TwoModelRoles
from .schemas import WorkflowState


DEFAULT_GENERAL_VERIFIER = "hyperqwen"
DEFAULT_GENERAL_BUILDER = "seal2"
DEFAULT_GENERAL_PHASE3 = "seal2"


def bind_for_start(config: Config, pin_path=None, *, independent_review=False, resident=False) -> Config:
    """Resolve new jobs only. Resume always uses the recorded configuration."""
    if config.roles.verifier != "glimmer":
        if independent_review or resident:
            raise ValueError("These options require a Glimmer profile")
        return with_general_lineup(config, pin_path) if pin_path else config
    from .glimmer import DEFAULT_PIN
    if resident:
        if independent_review or pin_path or config.general_lineup_pin or set(config.models) != {"glimmer"}:
            raise ValueError("Resident Glimmer requires a single unmanaged profile without a model switch")
        return config
    pin_path = pin_path or config.general_lineup_pin or (DEFAULT_PIN if DEFAULT_PIN.is_file() else None)
    if independent_review:
        if not pin_path:
            raise ValueError("Independent review requires a Glimmer and Seal2 lineup pin")
        config = config.model_copy(update={
            "roles": config.roles.model_copy(update={"reviewer": "seal2"})
        })
    return with_general_lineup(config, pin_path) if pin_path else config


def with_general_lineup(config: Config, pin_path: str | Path) -> Config:
    """Bind a v2 Config to the installed General lineup pin.

    Preserves any explicit role overrides that reference aliases present in the pin; otherwise
    assigns Phase 1 (verifier) to `hyperqwen` and Phase 2 + Phase 3 (builder, phase3) to `seal2`.
    """
    pin_resolved = Path(pin_path).resolve()
    pin = json.loads(pin_resolved.read_text(encoding="utf-8-sig"))
    raw_models = pin.get("models") or {}
    if not raw_models:
        raise ValueError(f"Lineup pin {pin_resolved} contains no models")
    if "glimmer" in config.roles.model_dump().values():
        for alias in set(config.roles.model_dump(exclude_none=True).values()):
            if alias not in raw_models:
                raise ValueError(f"Missing {alias} in lineup. Configure Glimmer or select a legacy profile explicitly.")
        if raw_models["glimmer"]["backend"] != "glimmer":
            raise ValueError("Expected the Windows Turbo backend for Glimmer")
        if config.roles.reviewer == "seal2" and raw_models["seal2"]["backend"] != "seal2":
            raise ValueError("Expected a separate Seal2 reviewer")

    def _profile_for(alias: str, arm: dict[str, Any]) -> ModelProfile:
        if alias == "glimmer":
            from .glimmer import CONTEXT, MODEL, PORT
            if (arm["context"], arm["model"], arm["port"]) != (CONTEXT, MODEL, PORT):
                raise ValueError("Glimmer identity does not match the tested Windows Turbo profile")
            return config.models[alias].model_copy(update={
                "base_url": f"http://127.0.0.1:{PORT}/v1", "model": MODEL, "context": CONTEXT,
            })
        ctx = int(arm["context"])
        out_tokens = 24576 if alias in {"hyperqwen", "hyperinkling"} else min(32768, ctx // 2)
        thinking = 8192 if alias == "hyperqwen" else (4096 if alias == "hyperinkling" else min(16384, out_tokens // 2))
        return ModelProfile(
            kind="openai",
            model=arm["model"],
            base_url=f"http://127.0.0.1:{int(arm['port'])}/v1",
            api_key_env="LOCAL_LLM_API_KEY",
            context=ctx,
            output_tokens=out_tokens,
            thinking_token_budget=thinking,
            reasoning_effort=arm.get("reasoning"),
            temperature=1.0,
            top_p=0.95,
            supports_json_schema=True,
            stream=True,
            send_thinking_budget_in_body=False,
        )

    existing_roles = config.roles.model_dump()
    verifier = existing_roles["verifier"] if existing_roles["verifier"] in raw_models else (
        DEFAULT_GENERAL_VERIFIER if DEFAULT_GENERAL_VERIFIER in raw_models else next(iter(raw_models))
    )
    builder = existing_roles["builder"] if existing_roles["builder"] in raw_models else (
        DEFAULT_GENERAL_BUILDER if DEFAULT_GENERAL_BUILDER in raw_models else verifier
    )
    raw_p3 = existing_roles.get("phase3")
    phase3 = raw_p3 if raw_p3 in raw_models else (
        DEFAULT_GENERAL_PHASE3 if DEFAULT_GENERAL_PHASE3 in raw_models else builder
    )
    role_updates: dict[str, str | None] = {"verifier": verifier, "builder": builder, "phase3": phase3}
    for subrole in ("planner", "plan_checker", "tester", "arbiter", "reviewer", "implementer", "repairer", "fixer", "game_artist", "visual_critic"):
        val = existing_roles.get(subrole)
        role_updates[subrole] = val if val in raw_models else None

    used_aliases = {v for v in role_updates.values() if v}
    bound_models = {alias: _profile_for(alias, raw_models[alias]) for alias in sorted(used_aliases)}
    return config.model_copy(update={
        "models": bound_models,
        "roles": TwoModelRoles.model_validate(role_updates),
        "general_lineup_pin": str(pin_resolved),
    })


@contextmanager
def _thinking_budget_hook(bridge, tokens: int):
    """Inject thinking_token_budget inside vLLM bridge forwarding (never in client REQUEST_FIELDS)."""
    orig = bridge._forward

    def bounded(handler, body, receipt, started):
        cur = body.get("thinking_token_budget")
        body["thinking_token_budget"] = min(cur, tokens) if type(cur) is int and cur > 0 else tokens
        receipt["agentic_thinking_token_budget"] = body["thinking_token_budget"]
        return orig(handler, body, receipt, started)

    bridge._forward = bounded
    try:
        yield
    finally:
        bridge._forward = orig


class GeneralLineupLease:
    """Acquires and swaps pinned local backends (hyperqwen, hyperinkling, seal2) on one GPU."""

    def __init__(
        self,
        config: Config,
        run_dir: Path,
        pin_path: str | Path,
        log: Callable[[str, dict[str, Any]], None],
    ):
        self.config = config
        self.run_dir = Path(run_dir).resolve()
        self.pin_path = Path(pin_path).resolve()
        self.log = log
        self._stack = ExitStack()
        self._turn_stack = ExitStack()
        self._entered = False
        self._cancel = threading.Event()
        self._owners: dict[str, tuple[Any, dict[str, Any]]] = {}
        self._active_alias: str | None = None
        self._active_owner: Any = None

    def _init_owners(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        adapters = repo_root / "examples" / "hyperqwen"
        for p in (str(adapters), str(repo_root)):
            if p not in sys.path[:2]:
                sys.path.insert(0, p)
        pin = json.loads(self.pin_path.read_text(encoding="utf-8-sig"))
        models = pin.get("models") or {}
        needed = set(self.config.models.keys())
        missing = sorted(needed - set(models))
        if missing:
            raise ValueError(f"Lineup pin {self.pin_path} is missing configured models: {', '.join(missing)}")

        work_root = self.run_dir / "backends" / uuid4().hex
        for alias in sorted(needed):
            arm = models[alias]
            backend_kind = arm["backend"]
            if backend_kind == "glimmer":
                from .glimmer import GlimmerOwner
                factory = GlimmerOwner
            else:
                import general_lineup  # type: ignore
                factory = general_lineup.BACKENDS[backend_kind]
            owner = factory(work_root / alias, arm["pin"], port=arm["port"])
            if (owner.model, owner.context, owner.pin["model_manifest_sha256"]) != (
                arm["model"], arm["context"], arm["package_sha256"],
            ):
                raise ValueError(f"Pinned backend identity mismatch for {alias!r}")
            self._owners[alias] = (owner, arm)

    def acquire(self, model_name: str, state: WorkflowState):
        from .engine import ResolvedEndpoint

        self._turn_stack.close()
        if not self._owners:
            self._init_owners()
        if not self._entered:
            for owner, _ in self._owners.values():
                self._stack.enter_context(owner)
            self._entered = True

        target_owner, arm = self._owners[model_name]
        started = time.monotonic()

        if self._active_owner is not None and self._active_owner is not target_owner:
            prev_alias = self._active_alias
            receipt = self._active_owner.deactivate()
            if receipt.get("stopped") is not True or receipt.get("transport_drained") is not True:
                raise RuntimeError(f"Previous backend {prev_alias!r} did not cleanly stop and drain before GPU swap")
            self._active_owner = None
            self._active_alias = None
            state.gpu_swaps += 1
            self.log("gpu_swap", {"from": prev_alias, "to": model_name, "total_swaps": state.gpu_swaps})

        if self._active_owner is not target_owner:
            deadline = started + self.config.limits.llm_timeout_seconds + 900
            identity = target_owner.activate(self._cancel, deadline)
            if identity.get("model_manifest_sha256") != arm["package_sha256"]:
                target_owner.deactivate()
                raise RuntimeError(f"Activated backend {model_name!r} differs from pinned manifest")
            self.log("model_loaded", {"model": model_name, "seconds": round(time.monotonic() - started, 1)})

        bridge = target_owner.bridge
        bridge.enforce_context_budget = True
        profile = self.config.models[model_name]
        bridge.sample_effort = profile.reasoning_effort or arm.get("reasoning")
        if hasattr(bridge, "turn_profile"):
            stage_name = "agentic_game_artist" if state.next_step.startswith("game_") else f"v2_{state.next_step}"
            self._turn_stack.enter_context(bridge.turn_profile(stage_name, "medium"))
        if model_name in {"hyperqwen", "hyperinkling"} and profile.thinking_token_budget:
            self._turn_stack.enter_context(_thinking_budget_hook(bridge, profile.thinking_token_budget))

        self._active_owner = target_owner
        self._active_alias = model_name
        state.active_model = model_name

        base_url = bridge.endpoint.rstrip("/")
        if not base_url.endswith("/v1"):
            base_url += "/v1"
        return ResolvedEndpoint(
            model_name=model_name,
            base_url=base_url,
            model_id=arm["model"],
            api_key=getattr(bridge, "api_key", None),
        )

    def has_vision(self, model_name: str) -> bool:
        pair = self._owners.get(model_name)
        if not pair:
            return False
        owner, _ = pair
        return bool(getattr(owner, "vision_enabled", False))

    def verify_vision(self, model_name: str, frames: list[tuple[str, bytes]], timeout: int = 90) -> dict[str, Any] | None:
        pair = self._owners.get(model_name)
        if not pair or not frames:
            return None
        owner, _ = pair
        if not getattr(owner, "vision_enabled", False):
            return None
        from agentic_build.artist_vision import verify
        bridge = owner.bridge
        # The native bridge only attaches challenge frames under the artist profile.
        # End the current turn first. The subsequent critique acquires its own profile.
        self._turn_stack.close()
        with ExitStack() as scope:
            if hasattr(bridge, "turn_profile"):
                scope.enter_context(bridge.turn_profile("agentic_game_artist", "medium"))
            receipt = verify(bridge, frames, timeout)
        self.log("artist_vision_check", {"model": model_name, **receipt})
        return receipt

    def close(self) -> None:
        self._cancel.set()
        try:
            self._turn_stack.close()
            if self._active_owner is not None:
                self._active_owner.deactivate()
        finally:
            self._active_owner = None
            self._active_alias = None
            self._stack.close()
            self._entered = False
