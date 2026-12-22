"""Two-step preparation and dispatch for the General coding command-line runner (v2 default, legacy v1 supported)."""
import argparse
import hashlib
import json
from pathlib import Path

from . import config as profiles
from .workflow import Run


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "start", "resume", "validate"))
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--config", type=Path, help="Agentic project profile or Workbench General configuration")
    parser.add_argument("--request", type=Path, help="Workbench Build request JSON")
    parser.add_argument("--pin", type=Path, help="Installed General lineup pin")
    parser.add_argument("--opencode", type=Path, help="Linux OpenCode executable (legacy v1 profiles only)")
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args(argv)
    directory = args.data.resolve()
    manifest = directory / "agentic-manifest.json"
    if args.action == "prepare":
        if not args.config or not args.request:
            parser.error("prepare requires --config and --request")
        from agentic_build_v2 import config as v2_profiles
        from agentic_build_v2.engine import WorkflowRun
        from orchestrator.agentic_coding import is_v2_raw_config, profile_for_build, prompt_for, with_references
        from orchestrator.config import Config as WorkbenchConfig
        from orchestrator.schemas import Request
        request = Request.model_validate_json(args.request.read_bytes())
        if (request.mode != "build" or request.control_files
                or request.build_profile not in (None, "offline-project-reviewed-v1")):
            parser.error("Supply a Build request with a prompt and optional source material")
        raw_config = json.loads(args.config.read_text(encoding="utf-8-sig"))
        if "build" in raw_config:
            config = profile_for_build(WorkbenchConfig.model_validate(raw_config).build)
        elif is_v2_raw_config(raw_config):
            config = v2_profiles.Config.model_validate(raw_config)
        else:
            config = profiles.Config.model_validate(raw_config)
        prompt = prompt_for(request.model_dump())
        if isinstance(config, v2_profiles.Config):
            config = with_references(config, request)
            if args.pin or "build" not in raw_config:
                from agentic_build_v2.lineup_lease import bind_for_start
                config = bind_for_start(config, args.pin)
            WorkflowRun.create(directory, config, prompt)
            manifest.write_text(json.dumps({"engine": "agentic-build-v2", "prompt": prompt,
                                            "config": config.model_dump(mode="json")}, indent=2), encoding="utf-8")
        else:
            if args.pin:
                from .general_models import with_general_lineup
                config = with_general_lineup(config, args.pin)
            config = with_references(config, request)
            if args.opencode:
                config.sandbox.opencode_binary = str(args.opencode.resolve(strict=True))
            Run.create(directory, config, prompt)
            manifest.write_text(json.dumps({"engine": "agentic-build-v1", "prompt": prompt,
                                            "config": config.model_dump(mode="json")}, indent=2), encoding="utf-8")
        print(hashlib.sha256(manifest.read_bytes()).hexdigest())
        return 0
    raw = manifest.read_bytes()
    if hashlib.sha256(raw).hexdigest() != args.manifest_sha256:
        parser.error("Supply the SHA-256 printed at preparation for this manifest")
    intent = json.loads(raw)
    saved_config = json.loads((directory / "config.json").read_text(encoding="utf-8-sig"))
    if intent["config"] != saved_config:
        parser.error("Configuration changed after preparation")
    engine = intent.get("engine", "agentic-build-v1")
    if engine == "agentic-build-v2":
        from agentic_build_v2 import config as v2_profiles
        from agentic_build_v2.engine import WorkflowRun
        config = v2_profiles.Config.model_validate(saved_config)
        run = WorkflowRun(directory, config)
        if run.state is None or intent["prompt"] != run.state.prompt:
            parser.error("Prompt changed after preparation")
        if args.action == "validate":
            print("Validated Agentic Build v2 preparation")
            return 0
        if not args.execute:
            parser.error("Starting inference requires --execute")
        if (args.action == "start") != (run.state.status == "created"):
            parser.error("Use start for a newly prepared run and resume for an existing run")
        if run.state.status == "awaiting_approval":
            run.approve_plan()
        state = run.execute()
        print(json.dumps({"status": state.status, "reason": state.error or state.stop_reason,
                          "report": str(directory / "report.json")}))
        return 0 if state.status in {"completed", "awaiting_approval"} else 1

    config = profiles.Config.model_validate(saved_config)
    run = Run(directory, config)
    if intent["prompt"] != run.state["prompt"]:
        parser.error("Prompt changed after preparation")
    if args.action == "validate":
        print("Validated Agentic Build preparation")
        return 0
    if not args.execute:
        parser.error("Starting inference requires --execute")
    if (args.action == "start") != (run.state["status"] == "created"):
        parser.error("Use start for a newly prepared run and resume for an existing run")
    if run.state["status"] == "awaiting_approval":
        run.approve_plan()
    state = run.execute()
    print(json.dumps({"status": state["status"], "reason": state.get("error") or state.get("stop_reason"),
                      "report": str(directory / "report.json")}))
    return 0 if state["status"] in {"completed", "awaiting_approval"} and not state.get("cleanup_error") else 1
