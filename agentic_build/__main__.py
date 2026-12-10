"""Command line: start, resume, approve and status for General coding runs (v2 default, legacy v1 supported)."""
import argparse
import json
import sys
from pathlib import Path

from . import config as configuration
from .workflow import Run


def _should_use_v2(argv: list[str] | None) -> bool:
    tokens = list(sys.argv[1:] if argv is None else argv)
    if "--legacy-v1" in tokens or "--visual-reference" in tokens:
        return False
    probe = argparse.ArgumentParser(add_help=False)
    probe.add_argument("action", nargs="?")
    probe.add_argument("--config", type=Path)
    probe.add_argument("--run", type=Path)
    known, _ = probe.parse_known_args(tokens)
    if known.action == "start" and known.config and known.config.is_file():
        try:
            raw = json.loads(known.config.read_text(encoding="utf-8-sig"))
        except Exception:
            return True
        from orchestrator.agentic_coding import is_v2_raw_config
        return is_v2_raw_config(raw)
    if known.action in {"resume", "approve", "status"} and known.run:
        cfg_file = known.run / "config.json"
        if cfg_file.is_file():
            try:
                raw = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
            except Exception:
                return True
            from orchestrator.agentic_coding import is_v2_raw_config
            return is_v2_raw_config(raw)
    return True


def main(argv=None):
    tokens = list(sys.argv[1:] if argv is None else argv)
    if _should_use_v2(tokens):
        from agentic_build_v2.__main__ import main as v2_main
        return v2_main(tokens)
    tokens = [t for t in tokens if t != "--legacy-v1"]
    parser = argparse.ArgumentParser(prog="general-coding", description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    start = sub.add_parser("start", help="Create a run and execute it")
    start.add_argument("--config", type=Path, required=True)
    start.add_argument("--visual-reference", type=Path, action="append", default=[],
                       help="Planning reference PNG for the vision reviewer (up to three total)")
    start.add_argument("--general-lineup", type=Path, help="Use the installed General state/general-lineup-pin.json")
    start.add_argument("--run", type=Path, required=True, help="New directory for this run")
    group = start.add_mutually_exclusive_group(required=True)
    group.add_argument("--prompt")
    group.add_argument("--prompt-file", type=Path)
    for name, text in (("resume", "Continue a paused, failed or approved run"),
                       ("approve", "Approve the plan of a run waiting for approval, then continue"),
                       ("status", "Show a run's state")):
        command = sub.add_parser(name, help=text)
        command.add_argument("--run", type=Path, required=True)
    args = parser.parse_args(tokens)

    if args.action == "start":
        prompt = args.prompt if args.prompt is not None else args.prompt_file.read_text(encoding="utf-8")
        config = configuration.load(args.config)
        if args.visual_reference:
            from .game_evidence import VisualReference
            config = configuration.Config.model_validate({**config.model_dump(), "visual_references":
                [*config.visual_references, *(VisualReference.from_file(path) for path in args.visual_reference)]})
        if args.general_lineup:
            from .general_models import with_general_lineup
            config = with_general_lineup(config, args.general_lineup)
        run = Run.create(args.run, config, prompt)
    else:
        if not (args.run / "state.json").is_file():
            parser.error(f"{args.run} is not a run directory")
        run = Run(args.run, configuration.load(args.run / "config.json"))
        if args.action == "status":
            state = run.state
            print(json.dumps({k: state[k] for k in ("status", "next", "resume_at", "stop_reason", "error",
                                                    "counters", "elapsed_seconds", "history")}, indent=2))
            return 0
        if args.action == "approve":
            run.approve_plan()
    try:
        state = run.execute()
    except KeyboardInterrupt:
        print("Paused. Continue with: python -m agentic_build resume --run " + str(args.run), file=sys.stderr)
        return 130
    print(json.dumps({"status": state["status"], "reason": state["stop_reason"], "error": state["error"],
                      "report": str(args.run / "report.md") if state.get("report") else None}, indent=2))
    return 0 if state["status"] in {"completed", "awaiting_approval"} and not state.get("cleanup_error") else 1


if __name__ == "__main__":
    sys.exit(main())
