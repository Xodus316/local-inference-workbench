"""Host-owned command execution (LocalRunner and DockerRunner) with zero game/PIL coupling."""
from __future__ import annotations

import shlex
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

from .config import Sandbox

JUNIT = ".agentic/junit.xml"
OUTPUT_TAIL = 20_000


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
    """Runs commands locally for tests and trusted local development."""
    python = f'"{sys.executable}"'

    def run(
        self,
        command: str,
        cwd: Path,
        timeout: int,
        *,
        mask_paths: list[str] | None = None,
        image_override: str | None = None,
    ) -> CommandResult:
        expanded = expand(command, python=self.python)
        try:
            done = subprocess.run(
                expanded, shell=True, cwd=cwd, capture_output=True, timeout=timeout,
                text=True, encoding="utf-8", errors="replace",
            )
        except subprocess.TimeoutExpired as err:
            output = (err.stdout or "") + (err.stderr or "") if isinstance(err.stdout, str) else ""
            return CommandResult(expanded, None, output[-OUTPUT_TAIL:], timed_out=True)
        return CommandResult(expanded, done.returncode, (done.stdout + done.stderr)[-OUTPUT_TAIL:])


class DockerRunner:
    """Runs each gate command inside a fresh network-isolated container."""
    python = "python3"

    def __init__(self, sandbox: Sandbox):
        self.sandbox = sandbox

    def argv(
        self,
        command: str,
        cwd: Path,
        network: str | None = None,
        *,
        mask_paths: list[str] | None = None,
        container_name: str | None = None,
        image_override: str | None = None,
    ) -> list[str]:
        root = Path(cwd).resolve()
        mounts = [f"--volume={root}:/work"]
        tools_dir = root / ".agentic" / "tools"
        if tools_dir.is_dir():
            mounts.append(f"--volume={tools_dir}:/work/.agentic/tools:ro")
        for rel in mask_paths or ():
            clean = rel.strip("/")
            if clean:
                mounts.append(f"--tmpfs=/work/{clean}:ro,size=1m")
        mounts.extend(f"--mount={m}" for m in self.sandbox.extra_mounts)
        name_args = [f"--name={container_name}"] if container_name else []
        return [
            "docker", "run", "--rm",
            *name_args,
            f"--network={network or self.sandbox.gate_network}",
            *mounts,
            "--workdir=/work",
            "--entrypoint=sh",
            image_override or self.sandbox.image,
            "-c",
            expand(command, python=self.python),
        ]

    @staticmethod
    def _force_remove(container_name: str) -> None:
        try:
            subprocess.run(
                ["docker", "rm", "-f", container_name],
                capture_output=True, timeout=15, text=True, encoding="utf-8", errors="replace",
            )
        except Exception:
            pass

    def present(self, paths: list[str], cwd: Path, timeout: int = 120) -> list[str]:
        if not paths:
            return []
        script = "; ".join(f"[ -e {shlex.quote(p)} ] && echo {shlex.quote(p)}" for p in paths) + "; true"
        res = self.run(script, cwd, timeout)
        if res.exit_code != 0:
            raise RuntimeError(f"Could not inspect sandbox image: {res.output[-500:]}")
        return [line.strip() for line in res.output.splitlines() if line.strip() in paths]

    def run(
        self,
        command: str,
        cwd: Path,
        timeout: int,
        *,
        mask_paths: list[str] | None = None,
        image_override: str | None = None,
    ) -> CommandResult:
        container_name = f"v2-sandbox-{uuid.uuid4().hex[:12]}"
        argv = self.argv(
            command, cwd, mask_paths=mask_paths, container_name=container_name, image_override=image_override,
        )
        try:
            done = subprocess.run(
                argv, capture_output=True, timeout=timeout, text=True, encoding="utf-8", errors="replace",
            )
        except subprocess.TimeoutExpired:
            self._force_remove(container_name)
            return CommandResult(command, None, "Command timed out", timed_out=True)
        except BaseException:
            self._force_remove(container_name)
            raise
        return CommandResult(command, done.returncode, (done.stdout + done.stderr)[-OUTPUT_TAIL:])


def resolve_artist_image(base_image: str | None, configured: str | None = None) -> str | None:
    """Resolve a Blender-equipped Docker image built on top of `base_image`, or return None if unavailable."""
    if configured:
        return configured
    if not base_image:
        return None
    try:
        done = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", base_image],
            capture_output=True, text=True, timeout=15, encoding="utf-8", errors="replace",
        )
        if done.returncode != 0:
            return None
        image_id = done.stdout.strip().split(":")[-1]
        tag = f"agentic-game-art:{image_id[:24]}-v1"
        exists = subprocess.run(
            ["docker", "image", "inspect", tag],
            capture_output=True, text=True, timeout=15, encoding="utf-8", errors="replace",
        )
        if exists.returncode == 0:
            return tag
        dockerfile_dir = Path(__file__).resolve().parents[1] / "agentic_build" / "tools" / "game_artist"
        if dockerfile_dir.is_dir():
            built = subprocess.run(
                ["docker", "build", "--quiet", "--build-arg", f"GAME_BASE={base_image}", "-t", tag, str(dockerfile_dir)],
                capture_output=True, text=True, timeout=900, encoding="utf-8", errors="replace",
            )
            if built.returncode == 0:
                return tag
    except Exception:
        return None
    return None


def make_runner(sandbox: Sandbox) -> LocalRunner | DockerRunner:
    return DockerRunner(sandbox) if sandbox.kind == "docker" else LocalRunner()
