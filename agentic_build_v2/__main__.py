"""CLI entrypoint for the contract-first Agentic Build workflow."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import load_config
from .engine import WorkflowRun


def _read_prompt(args: argparse.Namespace) -> str:
    if args.prompt_file:
        return Path(args.prompt_file).read_text(encoding="utf-8")
    if args.prompt:
        return args.prompt
    raise SystemExit("Provide --prompt or --prompt-file")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agentic_build_v2", description="Contract-first coding workflow")
    sub = parser.add_subparsers(dest="command", required=True)

    start = sub.add_parser("start", help="Create and run a new build")
    start.add_argument("--config", default=Path(__file__).parent / "examples" / "glimmer-python.config.json",
                       help="Project profile (default Glimmer Python)")
    start.add_argument("--independent-review", action="store_true", help="Use pinned Seal2 for the reviewer role only")
    start.add_argument("--resident", action="store_true", help="Use an already running Glimmer server")
    start.add_argument("--run", required=True, help="Output directory for this run")
    start.add_argument("--prompt", help="Inline prompt text")
    start.add_argument("--prompt-file", help="Path to prompt text file")
    start.add_argument("--seed-dir", help="Optional existing project directory to copy into the workspace")
    start.add_argument("--tier", choices=["auto", "localized", "standard", "interactive"], help="Override complexity tier")
    start.add_argument(
        "--lineup-pin", "--general-lineup", dest="lineup_pin",
        help="Path to a locally configured model lineup for single-GPU ownership",
    )
    start.add_argument("--game-art", action="store_true", help="Enable Phase 4 visual/game-art refinement loop")
    start.add_argument(
        "--visual-reference", action="append", default=[],
        help="Optional reference PNG/JPG image path for visual/game-art refinement (up to 3)",
    )

    resume = sub.add_parser("resume", help="Resume a paused or failed run")
    resume.add_argument("--run", required=True, help="Existing run directory")

    approve = sub.add_parser("approve", help="Approve the plan of a run awaiting approval and continue")
    approve.add_argument("--run", required=True, help="Existing run directory")

    status = sub.add_parser("status", help="Print run status summary")
    status.add_argument("--run", required=True, help="Existing run directory")

    args = parser.parse_args(argv)
    run_dir = Path(args.run).resolve()

    if args.command == "start":
        cfg = load_config(args.config)
        if args.tier:
            cfg = cfg.model_copy(update={"tier": args.tier})
        if args.game_art or args.visual_reference:
            refs = list(cfg.game_art.visual_references)
            for p in args.visual_reference[:3]:
                refs.append({"label": Path(p).stem, "path": str(Path(p).resolve())})
            cfg = cfg.model_copy(update={
                "game_art": cfg.game_art.model_copy(update={"enabled": True, "visual_references": refs[:3]}),
            })
        from .lineup_lease import bind_for_start
        cfg = bind_for_start(cfg, args.lineup_pin, independent_review=args.independent_review, resident=args.resident)
        run = WorkflowRun.create(run_dir, cfg, _read_prompt(args), seed_dir=args.seed_dir)
        state = run.execute()
        print(json.dumps({
            "status": state.status,
            "tier": state.tier,
            "gpu_swaps": state.gpu_swaps,
            "elapsed_seconds": state.elapsed_seconds,
            "stop_reason": state.stop_reason,
            "report": str(run_dir / "report.md"),
        }, indent=2))
        return 0 if state.status in {"completed", "awaiting_approval"} else 1

    if args.command in {"resume", "approve"}:
        cfg = load_config(run_dir / "config.json")
        run = WorkflowRun(run_dir, cfg)
        if args.command == "approve":
            run.approve_plan()
        state = run.execute()
        print(json.dumps({"status": state.status, "gpu_swaps": state.gpu_swaps, "stop_reason": state.stop_reason}, indent=2))
        return 0 if state.status in {"completed", "awaiting_approval"} else 1

    if args.command == "status":
        state_file = run_dir / "state.json"
        if not state_file.is_file():
            print(f"No state.json found in {run_dir}", file=sys.stderr)
            return 2
        data = json.loads(state_file.read_text(encoding="utf-8"))
        print(json.dumps({
            "status": data["status"],
            "tier": data["tier"],
            "next_step": data["next_step"],
            "gpu_swaps": data["gpu_swaps"],
            "counters": data["counters"],
            "best_failing": data["best_failing"],
            "stop_reason": data["stop_reason"],
            "resume_at": data.get("resume_at"),
            "recovery_commit": data.get("recovery_commit"),
            "error": data["error"],
        }, indent=2))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
