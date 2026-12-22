"""Run the approved Agentic Build profile (v2 default, legacy v1 supported) through the Workbench Build API."""
import json
from pathlib import Path
import subprocess

from agentic_build import config as v1_profiles
from agentic_build.workflow import Run
from agentic_build_v2 import config as v2_profiles
from agentic_build_v2.engine import WorkflowRun
from .general_coding import AgenticCodingConfig
from .store import digest
from .workflow_pause import WorkflowPaused


def is_v2_raw_config(raw: dict) -> bool:
    """Detect an Option B (agentic-build-v2) profile JSON object."""
    if not isinstance(raw, dict):
        return False
    if "plugin" in raw or "tester_uses_tools" in raw or "general_lineup_pin" in raw:
        return True
    roles = raw.get("roles")
    return isinstance(roles, dict) and ("verifier" in roles or "builder" in roles)


def profile(settings):
    if settings.workflow_config:
        cfg_path = Path(settings.workflow_config)
        raw = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        use_v2 = settings.policy == "agentic-build-v2" and is_v2_raw_config(raw)
    else:
        use_v2 = settings.policy == "agentic-build-v2"
        cfg_path = (
            Path(v2_profiles.__file__).parent / "examples" / "glimmer-python.config.json"
            if use_v2
            else Path(v1_profiles.__file__).parent / "examples" / "python-cli.config.json"
        )
    if use_v2:
        config = v2_profiles.load_config(cfg_path)
        from agentic_build_v2.lineup_lease import bind_for_start
        return bind_for_start(config, settings.lineup_pin, independent_review=settings.independent_review,
                              resident=settings.resident_glimmer)
    if settings.independent_review or settings.resident_glimmer:
        raise ValueError("Glimmer options require Agentic Build v2")
    config = v1_profiles.load(cfg_path)
    if settings.lineup_pin:
        from agentic_build.general_models import with_general_lineup
        config = with_general_lineup(config, Path(settings.lineup_pin))
    return config


def profile_for_build(build):
    if not build.enabled:
        raise ValueError("Build is disabled")
    if not isinstance(build.general_coding, AgenticCodingConfig):
        raise ValueError("Select agentic-build-v2 or agentic-build-v1 in build.general_coding")
    if build.verification_profiles or build.reference_project or build.project_environment:
        raise ValueError("Migrate the existing project environment and verification gates into the Agentic "
                         "project profile before selecting agentic-build")
    return profile(build.general_coding)


def prepare(runtime, request):
    if request.control_files or request.build_profile not in (None, "offline-project-reviewed-v1"):
        raise ValueError("Agentic Build uses the operator's configured project checks")
    config = with_references(profile_for_build(runtime.config.build), request)
    if isinstance(config, v2_profiles.Config):
        if config.sandbox.kind != "docker" or config.sandbox.gate_network != "none":
            raise ValueError("Workbench General requires an offline Docker profile. Use the CLI for trusted local execution.")
        image = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", config.sandbox.image],
                               text=True, capture_output=True, timeout=30, check=True)
        config = config.model_copy(update={"sandbox": config.sandbox.model_copy(update={"image": image.stdout.strip()})})
        bundle = {
            "mode": "build",
            "request": request.model_dump(),
            "repository": None,
            "tests": {},
            "roles": config.roles.model_dump(exclude_none=True),
            "web_research": config.planner_research.enabled,
            "backend": {"name": "agentic-build-v2"},
            "agentic_build_v2": config.model_dump(mode="json"),
            "run_timeout_seconds": runtime.config.run_timeout_seconds,
            "config_digest": digest(runtime.config.model_dump(exclude={"rag"})),
        }
        with runtime.management:
            return runtime.store.get(runtime.store.create(bundle))

    if config.sandbox.kind != "docker" or config.agent.kind != "opencode":
        raise ValueError("The Workbench service requires a Docker/OpenCode Agentic Build v1 profile")
    image = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", config.sandbox.image],
                           text=True, capture_output=True, timeout=30, check=True)
    config.sandbox.image = image.stdout.strip()
    bundle = {"mode": "build", "request": request.model_dump(), "repository": None, "tests": {},
              "roles": config.roles.model_dump(exclude_none=True), "web_research": False, "backend": {"name": "agentic-build"},
              "agentic_build": config.model_dump(mode="json"), "run_timeout_seconds": runtime.config.run_timeout_seconds,
              "config_digest": digest(runtime.config.model_dump(exclude={"rag"}))}
    with runtime.management:
        return runtime.store.get(runtime.store.create(bundle))


def with_references(config, request):
    if not getattr(request, "visual_references", None):
        return config
    if isinstance(config, v2_profiles.Config):
        refs = [r.model_dump() if hasattr(r, "model_dump") else r for r in request.visual_references]
        art = config.game_art.model_copy(update={"visual_references": [*refs, *config.game_art.visual_references][:3]})
        return config.model_copy(update={"game_art": art})
    if request.visual_references:
        return v1_profiles.Config.model_validate({**config.model_dump(), "visual_references":
            [*config.visual_references, *request.visual_references]})
    return config


def prompt_for(request):
    prompt = request["prompt"]
    if request.get("sources"):
        prompt += "\n\nSupplied source material:\n" + json.dumps(request["sources"], ensure_ascii=False)
    return prompt


def session_metrics(directory):
    journal = directory / "events.jsonl"
    if not journal.is_file():
        return []
    values = []
    with journal.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.endswith("\n"):
                continue
            event = json.loads(line)
            kind = event.get("kind")
            if kind == "session":
                values.append({"role": event["role"], "model": event["model"], "stage": event["title"],
                               "elapsed_seconds": event["seconds"], "ok": event["ok"],
                               **({"tokens_per_second": event["tokens_per_second"]} if "tokens_per_second" in event else {})})
            elif kind == "tool_session":
                values.append({"role": event["role"], "model": event["model"], "stage": event["label"],
                               "elapsed_seconds": event["seconds"], "ok": event["ok"],
                               "turns": event.get("turns"), "compactions": event.get("compactions", 0)})
            elif kind == "llm_structured":
                values.append({"role": event["role"], "model": event["model"], "stage": event["schema"],
                               "elapsed_seconds": event["seconds"], "ok": True,
                               "retries": event.get("retries", 0)})
    return values


def delivery(run, head):
    """Read committed regular text blobs only. The workspace also retains binary artifacts."""
    listing = run.workspace._git("ls-tree", "-rlz", head)
    files = []
    # The UI embeds source in the run record. The checkout is the complete delivery for large projects.
    remaining = 8 * 1024 * 1024
    for entry in filter(None, listing.split("\0")):
        meta, path = entry.split("\t", 1)
        mode, kind, oid, size = meta.split()
        if kind != "blob" or mode not in {"100644", "100755"} or int(size) > remaining:
            continue
        content = subprocess.check_output(["git", "cat-file", "blob", oid], cwd=run.workspace.path)
        if b"\0" in content:
            continue
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            continue
        files.append({"path": path, "content": text})
        remaining -= len(content)
    return {"summary": "Agentic Build verified commit " + head, "files": files}


def _execute_v2(runtime, run_id, bundle):
    config = v2_profiles.Config.model_validate(bundle["agentic_build_v2"])
    if config.sandbox.kind != "docker" or config.sandbox.gate_network != "none":
        raise ValueError("This approval requires a new run prepared with an offline Docker profile.")
    directory = runtime.store.directory / "agentic-build" / run_id
    prompt = prompt_for(bundle["request"])
    if directory.exists():
        if v2_profiles.load_config(directory / "config.json") != config:
            raise ValueError("Saved Agentic Build v2 configuration differs from its approval")
        run = WorkflowRun(directory, config)
        if run.state is None or run.state.prompt != prompt:
            raise ValueError("Saved Agentic Build v2 prompt differs from its approval")
        if run.state.status == "awaiting_approval":
            run.approve_plan()
    else:
        run = WorkflowRun.create(directory, config, prompt)
    run.checkpoint_guard = lambda: runtime._guard(run_id)
    run.external_deadline = runtime.deadline
    state = run.execute()
    if state.status == "awaiting_approval":
        plan = run.workspace._git("show", f"{state.head}:SPEC.md")
        output = {"plan": plan}
        runtime.store.update(run_id, "running", result={"output": output, "worktree": str(run.workspace.path)})
        runtime.store.request_pause(run_id)
        raise WorkflowPaused()
    result = {"worktree": str(run.workspace.path), "output": {"report": state.report}}
    if state.status == "completed":
        result["output"]["artifact"] = delivery(run, state.head)
        return "completed", result
    result["error"] = state.error or state.stop_reason or state.status
    if state.resume_at:
        return "interrupted", result
    return "failed", result


def execute(runtime, run_id, bundle):
    if "agentic_build_v2" in bundle:
        return _execute_v2(runtime, run_id, bundle)
    config = v1_profiles.Config.model_validate(bundle["agentic_build"])
    directory = runtime.store.directory / "agentic-build" / run_id
    prompt = prompt_for(bundle["request"])
    if directory.exists():
        if v1_profiles.load(directory / "config.json") != config:
            raise ValueError("Saved Agentic Build configuration differs from its approval")
        run = Run(directory, config)
        if run.state["prompt"] != prompt:
            raise ValueError("Saved Agentic Build prompt differs from its approval")
        if run.state["status"] == "awaiting_approval":
            run.approve_plan()
    else:
        run = Run.create(directory, config, prompt)
    run.checkpoint_guard = lambda: runtime._guard(run_id)
    run.external_deadline = runtime.deadline
    try:
        state = run.execute()
    except WorkflowPaused:
        if run.state.get("cleanup_error"):
            raise RuntimeError("Agentic Build pause cleanup failed: " + run.state["cleanup_error"])
        raise
    if state.get("cleanup_error"):
        return "blocked", {"error": state["cleanup_error"], "worktree": str(run.workspace.path)}
    if state["status"] == "awaiting_approval":
        plan = run.workspace._git("show", state["head"] + ":SPEC.md")
        output = {"plan": plan}
        if state.get("planning_images") or state.get("reference_images"):
            output["visual_targets"] = [*state.get("reference_images", []), *state.get("planning_images", [])]
            output["evidence_root"] = str(run.dir)
        runtime.store.update(run_id, "running", result={"output": output, "worktree": str(run.workspace.path)})
        runtime.store.request_pause(run_id)
        raise WorkflowPaused()
    result = {"worktree": str(run.workspace.path), "output": {"report": state["report"]}}
    if state["status"] == "completed":
        result["output"]["artifact"] = delivery(run, state["head"])
        return "completed", result
    result["error"] = state.get("error") or state.get("stop_reason") or state["status"]
    if state.get("resume_at"):
        return "interrupted", result
    return "failed", result
