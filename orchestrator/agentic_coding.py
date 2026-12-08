"""Run the approved Agentic Build profile through the normal Workbench Build API."""
import json
from pathlib import Path
import subprocess

from agentic_build import config as profiles
from agentic_build.workflow import Run
from .general_coding import AgenticCodingConfig
from .store import digest
from .workflow_pause import WorkflowPaused


def profile(settings):
    default = Path(profiles.__file__).parent / "examples" / "python-cli.config.json"
    config = profiles.load(Path(settings.workflow_config) if settings.workflow_config else default)
    if settings.lineup_pin:
        from agentic_build.general_models import with_general_lineup
        config = with_general_lineup(config, Path(settings.lineup_pin))
    return config


def profile_for_build(build):
    if not build.enabled:
        raise ValueError("Build is disabled")
    if not isinstance(build.general_coding, AgenticCodingConfig):
        raise ValueError("Select agentic-build-v1 in build.general_coding")
    if build.verification_profiles or build.reference_project or build.project_environment:
        raise ValueError("Migrate the existing project environment and verification gates into the Agentic "
                         "project profile before selecting agentic-build-v1")
    return profile(build.general_coding)


def prepare(runtime, request):
    if request.control_files or request.build_profile not in (None, "offline-project-reviewed-v1"):
        raise ValueError("Agentic Build uses the operator's configured project checks")
    config = profile_for_build(runtime.config.build)
    config = with_references(config, request)
    if config.sandbox.kind != "docker" or config.agent.kind != "opencode":
        raise ValueError("The Workbench service requires a Docker/OpenCode Agentic Build profile")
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
    if request.visual_references:
        return profiles.Config.model_validate({**config.model_dump(), "visual_references":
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
            if event["kind"] == "session":
                values.append({"role": event["role"], "model": event["model"], "stage": event["title"],
                               "elapsed_seconds": event["seconds"], "ok": event["ok"],
                               **({"tokens_per_second": event["tokens_per_second"]} if "tokens_per_second" in event else {})})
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


def execute(runtime, run_id, bundle):
    config = profiles.Config.model_validate(bundle["agentic_build"])
    directory = runtime.store.directory / "agentic-build" / run_id
    prompt = prompt_for(bundle["request"])
    if directory.exists():
        if profiles.load(directory / "config.json") != config:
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
