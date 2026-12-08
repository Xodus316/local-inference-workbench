"""Command line: start, resume, approve and status for agentic build runs."""
import argparse
import json
import sys
from pathlib import Path

from . import config as configuration
from .workflow import Run


def main(argv=None):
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
    args = parser.parse_args(argv)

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
