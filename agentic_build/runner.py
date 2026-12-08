"""Host-run commands. Gates run here, never inside an agent's claim of success."""
from __future__ import annotations

import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .config import Sandbox

JUNIT = ".agentic/junit.xml"
OUTPUT_TAIL = 20000


@dataclass
class CommandResult:
    command: str
    exit_code: int | None
    output: str
    timed_out: bool = False

    @property
    def passed(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


def expand(command: str, *, python: str) -> str:
    return command.replace("{python}", python).replace("{junit}", JUNIT)


class LocalRunner:
    """Runs commands on this machine. Intended for tests and trusted local projects."""
    python = f'"{sys.executable}"'

    def run(self, command: str, cwd: Path, timeout: int) -> CommandResult:
        command = expand(command, python=self.python)
        try:
            done = subprocess.run(command, shell=True, cwd=cwd, capture_output=True, timeout=timeout,
                                  text=True, encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired as error:
            output = (error.stdout or "") + (error.stderr or "") if isinstance(error.stdout, str) else ""
            return CommandResult(command, None, output[-OUTPUT_TAIL:], timed_out=True)
        return CommandResult(command, done.returncode, (done.stdout + done.stderr)[-OUTPUT_TAIL:])


class DockerRunner:
    """Runs each command in a fresh container of the pinned project image, without network by default."""
    python = "python3"

    def __init__(self, sandbox: Sandbox):
        self.sandbox = sandbox

    def argv(self, command: str, cwd: Path, network: str | None = None) -> list[str]:
        mounts = [f"--volume={Path(cwd).resolve()}:/work"]
        for mount in self.sandbox.extra_mounts:
            mounts.append(f"--mount={mount}")
        return ["docker", "run", "--rm", f"--network={network or self.sandbox.gate_network}", *mounts,
                "--workdir=/work", "--entrypoint=sh", self.sandbox.image, "-c", expand(command, python=self.python)]

    def present(self, paths: list[str], cwd: Path, timeout: int = 120) -> list[str]:
        """Which of `paths` exist inside the image (what an agent in it could read)."""
        if not paths:
            return []
        script = "; ".join(f"[ -e {shlex.quote(p)} ] && echo {shlex.quote(p)}" for p in paths) + "; true"
        result = self.run(script, cwd, timeout)
        if result.exit_code != 0:
            raise RuntimeError(f"Could not inspect the sandbox image: {result.output[-500:]}")
        return [line.strip() for line in result.output.splitlines() if line.strip() in paths]

    def run(self, command: str, cwd: Path, timeout: int) -> CommandResult:
        argv = self.argv(command, cwd)
        try:
            done = subprocess.run(argv, capture_output=True, timeout=timeout, text=True,
                                  encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            return CommandResult(command, None, "Command timed out", timed_out=True)
        return CommandResult(command, done.returncode, (done.stdout + done.stderr)[-OUTPUT_TAIL:])


def make(sandbox: Sandbox):
    return DockerRunner(sandbox) if sandbox.kind == "docker" else LocalRunner()
