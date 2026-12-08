"""Verify paired inputs and report only completed, externally verified speed comparisons."""
import argparse
import hashlib
import json
from pathlib import Path

from cases import CASES
from run_case import check_commit


def stage_seconds(events):
    totals = {}
    stage = None
    started = None
    for event in events:
        if event["kind"] not in {"step_start", "finished"}:
            continue
        if stage is not None:
            totals[stage] = totals.get(stage, 0) + (event["time"] - started)
        stage = event.get("step")
        started = event["time"]
    return {stage: round(seconds, 2) for stage, seconds in totals.items()}


def summarize(root):
    rows = []
    for task, (_, _, checks) in CASES.items():
        pair = {}
        for arm in ("baseline", "updated"):
            directory = root / f"{arm}-{task}"
            receipt = json.loads((directory / "benchmark.json").read_bytes())
            state = json.loads((directory / "state.json").read_bytes())
            config = json.loads((directory / "config.json").read_bytes())
            events = [json.loads(line) for line in (directory / "events.jsonl").read_bytes().splitlines()]
            if hashlib.sha256(checks.encode()).hexdigest() != receipt["checks_sha256"]:
                raise ValueError(f"Held-out checks changed: {task}")
            external = check_commit(directory / "workspace", state["head"], checks, receipt["image"])
            verified = state["status"] == "completed" and external["passed"] and not state.get("cleanup_error")
            own_success = next((e for e in events if e["kind"] == "commit" and
                                e["message"].startswith("Implementation attempt ") and
                                "(gates failing)" not in e["message"]), None)
            report = state.get("report") or {}
            pair[arm] = {
                "inputs": {key: receipt[key] for key in ("seed_sha256", "prompt_sha256", "checks_sha256",
                                                         "config_sha256", "image")},
                "pin": config["general_lineup"]["sha256"], "status": state["status"], "verified": verified,
                "elapsed_minutes": round(receipt["seconds"] / 60, 2), "external": external,
                "first_build_and_dev_minutes": round((own_success["time"] - events[0]["time"]) / 60, 2)
                                              if own_success else None,
                "acceptance": report.get("gates", {}).get("acceptance"), "reason": receipt["reason"],
                "model_sessions": sum(e["kind"] == "session" for e in events),
                "stage_seconds_including_model_loading": stage_seconds(events),
                "model_activation_minutes": round(sum(e["seconds"] for e in events if e["kind"] == "model_activate") / 60, 2),
                "cleanup_error": state.get("cleanup_error"),
            }
        old, new = pair["baseline"], pair["updated"]
        if old["inputs"] != new["inputs"] or old["pin"] != new["pin"]:
            raise ValueError(f"Unmatched inputs: {task}")
        speedup = round(old["elapsed_minutes"] / new["elapsed_minutes"], 2) if old["verified"] and new["verified"] else None
        rows.append({"task": task, **pair, "verified_speedup": speedup})
    (root / "comparison.json").write_text(json.dumps(rows, indent=2))
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path)
    print(json.dumps(summarize(parser.parse_args().results), indent=2))
