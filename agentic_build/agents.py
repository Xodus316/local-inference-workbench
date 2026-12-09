"""Agent sessions. Each step is one OpenCode session with tools in the run workspace.

The host never trusts what a session says it did: it reads the git diff,
enforces the write scope and runs the gates itself.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .config import Config, ModelProfile
from .models import Endpoint, docker
from .runner import DockerRunner

PROVIDER, AGENT = "agentic", "agentic"
SYSTEM_PROMPT = (
    "You are one step of an automated build. Work only inside the current directory. Read the task, "
    "inspect files, edit them and run commands as needed. Files under .agentic/in/ are inputs from the host. "
    "When the task asks for a reply in a given format, your final message is that reply and the host saves "
    "it, so make the final message exactly what was asked for. The host independently checks your changes "
    "and reruns every test, so never weaken, skip or delete tests to make them pass.")
OPENCODE_ENV = {"OPENCODE_DISABLE_PROJECT_CONFIG": "1", "OPENCODE_DISABLE_DEFAULT_PLUGINS": "1",
                "OPENCODE_DISABLE_MODELS_FETCH": "1", "OPENCODE_DISABLE_AUTOUPDATE": "1",
                "OPENCODE_DISABLE_LSP": "1", "OPENCODE_PURE": "1"}


@dataclass
class Task:
    role: str
    title: str
    prompt: str
    workspace: Path
    edit: dict[str, str]  # glob -> allow|deny, general patterns first
    bash: bool
    timeout: int
    steps: int
    transcript: Path
    profile_name: str = ""
    profile: ModelProfile | None = None
    endpoint: Endpoint | None = None
    extra: dict = field(default_factory=dict)


@dataclass
class SessionResult:
    ok: bool
    reason: str = ""
    steps: int = 0
    seconds: float = 0.0
    reply: str = ""  # Text of the session's last assistant turn: the answer for steps that reply
    answers: list[str] = field(default_factory=list)  # Earlier turns that ended normally, latest first
    compactions: int = 0  # OpenCode context compactions during the session
    stopped_after_answer: bool = False  # The host ended OpenCode's automatic continuation of a finished answer


class AgentError(RuntimeError):
    """The session could not run at all (infrastructure), as opposed to doing poor work."""


def _worktree_rules(rules: dict[str, str], prefix: str) -> dict[str, str]:
    if not prefix:
        return dict(rules)
    # OpenCode matches paths relative to / when Git discovery fails.
    result = {"*": "deny", prefix: rules["*"]}
    result.update({f"{prefix}/{pattern}": action for pattern, action in rules.items()})
    return result


def opencode_config(task: Task, worktree_prefix: str = "") -> dict:
    profile, endpoint = task.profile, task.endpoint
    model = {"id": endpoint.model_id, "name": endpoint.model_id, "tool_call": True,
             "reasoning": profile.reasoning_effort is not None,
             "limit": {"context": profile.context, "output": profile.output_tokens}}
    if profile.reasoning_effort:
        model["options"] = {"reasoningEffort": profile.reasoning_effort}
    api_key = "{env:" + endpoint.api_key_env + "}" if endpoint.api_key_env else (endpoint.api_key or "none")
    config = {
        "enabled_providers": [PROVIDER], "share": "disabled", "autoupdate": False, "snapshot": False,
        "lsp": False, "formatter": False, "compaction": {"auto": True},
        "provider": {PROVIDER: {"npm": "@ai-sdk/openai-compatible", "name": "Agentic build",
                                "options": {"baseURL": endpoint.agent_base_url, "apiKey": api_key},
                                "models": {task.profile_name: model}}},
        "agent": {"title": {"disable": True},
                  AGENT: {"mode": "primary", "temperature": profile.temperature, "top_p": profile.top_p,
                          "steps": task.steps, "prompt": SYSTEM_PROMPT}},
        "permission": {"*": "deny", "read": _worktree_rules(
                           {"*": "allow", ".git": "deny", ".git/**": "deny"}, worktree_prefix),
                       "glob": "allow", "grep": "allow", "list": "allow", "todowrite": "allow", "todoread": "allow",
                       "external_directory": "deny", "edit": _worktree_rules(task.edit, worktree_prefix),
                       "bash": "allow" if task.bash else "deny"},
    }
    if task.role == "game_artist" and task.extra.get("web_research"):
        config["permission"].update(websearch="allow", webfetch="allow")
    if task.extra.get("reply_only"):
        config["permission"] = {"*": "deny"}
        config["agent"][AGENT]["tools"] = {"*": False}
        config["agent"][AGENT]["prompt"] = (f"You are the {task.role} in a software build. "
                                            "Use the supplied evidence and return the requested output format.")
    return config


def is_compaction_continue(event: dict) -> bool:
    """OpenCode's synthetic "Continue if you have next steps" message, sent after it compacts a session."""
    part = event.get("part") or {}
    return event.get("type") == "text" and bool((part.get("metadata") or {}).get("compaction_continue"))


class CompactionWatch:
    """Sees, while events stream, when OpenCode compacts a session right after a finished answer.

    OpenCode checks for context overflow after every turn, including the one
    in which the model gave its final answer. It then writes a summary turn
    and sends itself a synthetic "Continue if you have next steps" message, so
    the model carries on from a lossy summary of a task it had already
    finished. A compaction after a turn that ended with tool calls is ordinary
    mid-task compaction and is left alone.
    """

    def __init__(self):
        self.reasons: list[str | None] = []

    def feed(self, event: dict) -> bool:
        if event.get("type") == "step_finish":
            self.reasons.append((event.get("part") or {}).get("reason"))
        elif is_compaction_continue(event):
            # reasons[-1] is the summary turn; the turn before it is the model's own last turn
            return len(self.reasons) >= 2 and self.reasons[-2] == "stop"
        return False


def _turns(events: list[dict]) -> tuple[list[dict], int]:
    """Assistant turns with their text and finish reason; summary turns written by compaction are marked."""
    turns, current, compactions = [], None, 0
    for event in events:
        if event["type"] == "step_start":
            current = {"texts": {}, "reason": None, "summary": False}
            turns.append(current)
        elif is_compaction_continue(event):
            compactions += 1
            if turns:
                turns[-1]["summary"] = True
        elif event["type"] == "text":
            part = event.get("part") or {}
            if part.get("synthetic"):
                continue  # Text OpenCode wrote on the user's side, not the model's
            if current is None:
                current = {"texts": {}, "reason": None, "summary": False}
                turns.append(current)
            current["texts"][part.get("id") or len(current["texts"])] = part.get("text") or ""
        elif event["type"] == "step_finish" and current is not None:
            current["reason"] = (event.get("part") or {}).get("reason")
    for turn in turns:
        turn["text"] = "".join(turn["texts"].values()).strip()
    return turns, compactions


def final_reply(events: list[dict]) -> str:
    """The text the model sent in its last turn that contained text, ignoring compaction summaries.

    OpenCode emits completed parts; a part id can repeat as it updates, so the
    last version of each id wins and parts keep their first-seen order.
    """
    turns, _ = _turns(events)
    return next((t["text"] for t in reversed(turns) if t["text"] and not t["summary"]), "")


def parse_events(output: str) -> SessionResult:
    events = []
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue  # Non-event output is kept in the transcript only
        if isinstance(event, dict) and isinstance(event.get("type"), str):
            events.append(event)
    errors = [e for e in events if e["type"] == "error"]
    steps = [e for e in events if e["type"] == "step_finish"]
    turns, compactions = _turns(events)
    reply = final_reply(events)
    answers = [t["text"] for t in reversed(turns)
               if t["text"] and not t["summary"] and t["reason"] == "stop" and t["text"] != reply]
    if errors:
        return SessionResult(False, "error: " + json.dumps(errors[-1].get("error", errors[-1]))[:400], len(steps),
                             reply=reply, answers=answers, compactions=compactions)
    if not steps:
        return SessionResult(False, "no completed step", 0, reply=reply, answers=answers, compactions=compactions)
    reason = (steps[-1].get("part") or {}).get("reason")
    return SessionResult(reason == "stop", f"final step ended with {reason}", len(steps), reply=reply,
                         answers=answers, compactions=compactions)


class OpenCodeAgent:
    def __init__(self, config: Config, run_id: str):
        self.config, self.run_id = config, run_id
        self.sequence = 0
        self._artist_image = None

    def artist_image(self):
        """Install Blender once in an artist-only layer on the configured game toolchain."""
        if self._artist_image is None:
            base = self.config.sandbox.image
            image_id = docker("image", "inspect", "--format", "{{.Id}}", base).split(":")[-1]
            tag = f"agentic-game-art:{image_id[:24]}-v1"
            docker("build", "--quiet", "--build-arg", f"GAME_BASE={base}", "-t", tag,
                   str(Path(__file__).parent / "tools" / "game_artist"), timeout=900)
            self._artist_image = tag
        return self._artist_image

    def argv(self, task: Task, worktree_prefix: str = "") -> tuple[list[str], dict]:
        sandbox = self.config.sandbox
        settings = {"OPENCODE_CONFIG_CONTENT": json.dumps(opencode_config(task, worktree_prefix)), **OPENCODE_ENV}
        if task.role == "game_artist" and task.extra.get("web_research") and not task.extra.get("reply_only"):
            settings["OPENCODE_ENABLE_EXA"] = "1"
        if task.profile.output_tokens > 32000:  # OpenCode clamps output to 32,000 tokens otherwise
            settings["OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX"] = str(task.profile.output_tokens)
        run = ["run", "--format", "json", "--title", task.title, "--agent", AGENT,
               "--model", f"{PROVIDER}/{task.profile_name}"]
        if sandbox.kind == "docker":
            self.sequence += 1
            names = list(settings) + ([task.endpoint.api_key_env] if task.endpoint.api_key_env else [])
            argv = ["docker", "run", "--rm", "-i", f"--name=agentic-agent-{self.run_id[:12]}-{self.sequence}",
                    f"--network={sandbox.agent_network}", "--add-host=host.docker.internal:host-gateway",
                    f"--volume={task.workspace}:/work", "--workdir=/work",
                    f"--volume={sandbox.opencode_binary}:/usr/local/bin/opencode:ro",
                    "-e", "HOME=/tmp/agentic-home", "-e", "XDG_DATA_HOME=/tmp/agentic-home/data",
                    "-e", "XDG_CONFIG_HOME=/tmp/agentic-home/config", "-e", "XDG_CACHE_HOME=/tmp/agentic-home/cache",
                    *[item for name in names for item in ("-e", name)],
                    *[f"--mount={m}" for m in sandbox.extra_mounts],
                    "--entrypoint=/usr/local/bin/opencode",
                    self.artist_image() if task.extra.get("modeled_assets") else sandbox.image, *run, "--dir", "/work"]
            env = {**os.environ, **settings}
            if task.endpoint.api_key_env and task.endpoint.api_key:
                env[task.endpoint.api_key_env] = task.endpoint.api_key
            return argv, env
        home = Path(tempfile.mkdtemp(prefix="agentic-opencode-"))
        env = {key: os.environ[key] for key in ("PATH", "SystemRoot", "WINDIR", "SystemDrive", "ComSpec",
                                                "PATHEXT", "TEMP", "TMP") if key in os.environ}
        if task.endpoint.api_key_env:
            key = task.endpoint.api_key or os.environ.get(task.endpoint.api_key_env)
            if key is not None:
                env[task.endpoint.api_key_env] = key
        env.update({"HOME": str(home), "USERPROFILE": str(home), "XDG_DATA_HOME": str(home / "data"),
                    "XDG_CONFIG_HOME": str(home / "config"), "XDG_CACHE_HOME": str(home / "cache"), **settings})
        return [self.config.agent.executable or "opencode", *run, "--dir", str(task.workspace)], env

    def run(self, task: Task) -> SessionResult:
        if self.config.sandbox.kind == "docker" and not self.config.sandbox.opencode_binary:
            raise AgentError("Docker sandbox mode needs sandbox.opencode_binary (a Linux OpenCode executable)")
        prefix = ""
        if self.config.sandbox.kind == "docker":
            check = DockerRunner(self.config.sandbox).run(
                "if git rev-parse --git-dir --git-common-dir >/dev/null 2>&1; "
                "then printf repo; else printf root; fi", task.workspace, 30)
            if not check.passed or check.output.strip() not in {"repo", "root"}:
                raise AgentError("Could not determine the sandbox Git worktree for file permissions")
            if check.output.strip() == "root":
                prefix = "work"
        argv, env = self.argv(task, prefix)
        started = time.monotonic()
        task.transcript.parent.mkdir(parents=True, exist_ok=True)
        try:
            with task.transcript.open("w", encoding="utf-8") as log:
                process = subprocess.Popen(argv, cwd=task.workspace, env=env, stdin=subprocess.PIPE,
                                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                           encoding="utf-8", errors="replace")
                collected, watch, answered = [], CompactionWatch(), threading.Event()

                def pump():
                    for line in process.stdout:
                        collected.append(line)
                        log.write(line)
                        log.flush()
                        if answered.is_set():
                            continue
                        try:
                            event = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(event, dict) and watch.feed(event):
                            answered.set()  # The model had finished; do not let it continue from a summary
                            stop()

                def stop():
                    process.kill()
                    if self.config.sandbox.kind == "docker":
                        subprocess.run(["docker", "rm", "--force", argv[4].split("=", 1)[1]], capture_output=True)

                reader = threading.Thread(target=pump, daemon=True)
                reader.start()
                process.stdin.write(task.prompt)
                process.stdin.close()
                try:
                    ready = task.extra.get("native_reply_ready")
                    if ready:
                        deadline = started + task.timeout
                        while process.poll() is None:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                raise subprocess.TimeoutExpired(argv, task.timeout)
                            try:
                                process.wait(timeout=min(2, remaining))
                            except subprocess.TimeoutExpired:
                                if ready():
                                    try:
                                        process.wait(timeout=min(5, remaining))
                                    except subprocess.TimeoutExpired:
                                        stop()
                                        process.wait()
                                    break
                    else:
                        process.wait(timeout=task.timeout)
                except subprocess.TimeoutExpired:
                    stop()
                    process.wait()
                    reader.join(5)
                    process.stdout.close()
                    # Keep observed work in telemetry; an interrupted reply cannot be a verdict.
                    partial = parse_events("".join(collected))
                    return SessionResult(False, "session timed out", partial.steps, time.monotonic() - started,
                                         compactions=partial.compactions)
                reader.join(10)
                process.stdout.close()
        except FileNotFoundError as error:
            raise AgentError(f"Cannot start OpenCode: {error}") from error
        result = parse_events("".join(collected))
        result.seconds = time.monotonic() - started
        if answered.is_set():
            result.stopped_after_answer = True
            result.ok = bool(result.reply)
            result.reason = ("answered; the host stopped OpenCode's automatic continuation after compaction"
                             if result.ok else "compacted after a turn with no answer")
        elif process.returncode not in (0, None) and result.ok:
            result.ok, result.reason = False, f"OpenCode exited with {process.returncode}"
        return result


class ScriptedAgent:
    """Deterministic stand-in for tests: `scripts[role](task)` edits the workspace directly.

    A script may return a string, which becomes the session's final reply.
    """

    def __init__(self, scripts: dict[str, Callable[[Task], object]]):
        self.scripts = scripts
        self.calls: list[str] = []

    def run(self, task: Task) -> SessionResult:
        self.calls.append(task.role)
        task.transcript.parent.mkdir(parents=True, exist_ok=True)
        task.transcript.write_text(task.prompt, encoding="utf-8")
        outcome = self.scripts[task.role](task)
        if isinstance(outcome, SessionResult):
            return outcome
        return SessionResult(True, "scripted", 1, reply=outcome if isinstance(outcome, str) else "")
