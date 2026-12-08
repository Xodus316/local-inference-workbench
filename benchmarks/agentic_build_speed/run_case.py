"""Run one cold, seeded comparison arm with its own frozen workflow package."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from cases import CASES


def install_test_import_path(workspace):
    """Make the seeded top-level module importable under unittest's script entry point."""
    runner = workspace / ".agentic/tools/junit_unittest.py"
    original = runner.read_text(encoding="utf-8")
    anchor = "def main(argv):\n"
    if original.count(anchor) != 1:
        raise ValueError("Unrecognized unittest entry point")
    runner.write_text(original.replace(anchor, anchor + "    import os\n    sys.path.insert(0, os.getcwd())\n"),
                      encoding="utf-8")


def check_source(source, checks, image):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "project.py"
        path.write_bytes(source)
        result = subprocess.run(
            ["docker", "run", "--rm", "--pull", "never", "--network", "none", "-i",
             "--mount", f"type=bind,source={tmp},target=/submission,readonly",
             "--entrypoint", "python3", image, "-IB", "-"],
            input="import sys\nsys.path.insert(0, '/submission')\n" + checks,
            capture_output=True, text=True, timeout=60,
        )
        return {"passed": result.returncode == 0, "returncode": result.returncode,
                "detail": result.stderr[-1200:]}


def check_commit(workspace, commit, checks, image):
    archive = subprocess.check_output(["git", "-c", "safe.directory=" + workspace.resolve().as_posix(),
                                       "-C", str(workspace), "archive", "--format=tar", commit])
    result = subprocess.run(
        ["docker", "run", "--rm", "--pull", "never", "--network", "none", "-i", "--workdir", "/submission",
         "--entrypoint", "sh", image, "-ec", 'tar -xf - && exec python3 -IB -c "$1"', "verify",
         "import sys\nsys.path.insert(0, '/submission')\n" + checks],
        input=archive, capture_output=True, timeout=60)
    return {"passed": result.returncode == 0, "returncode": result.returncode,
            "detail": result.stderr.decode(errors="replace")[-1200:]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--task", choices=CASES, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.engine.resolve()))
    from agentic_build.config import load
    from agentic_build.workflow import Run

    request, seed, checks = CASES[args.task]
    prompt = (request + "\nThe starter file is installed before implementation. Write developer tests "
              "under tests/dev and use the standard library. The acceptance suite uses unittest.\n"
              "Starting project.py:\n" + seed)
    config = load(args.config)
    out = args.out.resolve()
    image = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}",
                                     config.sandbox.image], text=True).strip()
    # The red control uses the approved spec and an empty project in both arms.
    class SeededRun(Run):
        def step_plan_check(self, state):
            super().step_plan_check(state)
            if state["next"] == "implement":
                (self.workspace.path / "project.py").write_bytes(seed.encode())
                self.commit(state, "Install benchmark starting project")

    os.environ.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="safe.directory",
                      GIT_CONFIG_VALUE_0=(out / "workspace").as_posix())
    control = check_source(seed.encode(), checks, image)
    if control["returncode"] != 1 or not any(s in control["detail"] for s in ("AssertionError", "ImportError")):
        raise RuntimeError("Starting project did not demonstrate the expected failure: " + str(control))
    run = SeededRun.create(out, config, prompt)
    install_test_import_path(run.workspace.path)
    start = time.monotonic()
    state = run.execute()
    elapsed = time.monotonic() - start
    w = out / "workspace"
    checked = check_commit(w, state["head"], checks, image)
    receipt = dict(task=args.task, engine=str(args.engine.resolve()), status=state["status"],
                   reason=state.get("error") or state.get("stop_reason"), seconds=round(elapsed, 2),
                   completed_and_verified=state["status"] == "completed" and checked["passed"]
                   and not state.get("cleanup_error"), original_control=control, held_out=checked,
                   final_commit=state["head"], image=image, seed_sha256=hashlib.sha256(seed.encode()).hexdigest(),
                   prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
                   checks_sha256=hashlib.sha256(checks.encode()).hexdigest(),
                   config_sha256=hashlib.sha256(args.config.read_bytes()).hexdigest())
    (out / "benchmark.json").write_text(json.dumps(receipt, indent=2))
    print(json.dumps(receipt), flush=True)


if __name__ == "__main__":
    main()
