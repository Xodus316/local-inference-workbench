"""Model servers on one GPU: only one is resident at a time.

HyperQwen runs as an owned vLLM container from the repo's pinned launch
profile. Ollama serves the Gemma roles and is told to unload before HyperQwen
starts. The arbiter stops the active server before starting another.
"""
from __future__ import annotations

import importlib.util
import json
import os
import secrets
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .config import ModelProfile

ROOT = Path(__file__).resolve().parents[1]
LAUNCH_PROFILE = ROOT / "examples" / "hyperqwen" / "native_launch_profile.py"


@dataclass
class Endpoint:
    """How an agent session reaches the active model."""
    agent_base_url: str  # OpenAI-compatible root ending in /v1
    model_id: str
    api_key_env: str | None  # Name of an environment variable holding the key, never the key itself
    api_key: str | None = None


def _http_json(url: str, *, method="GET", body=None, key=None, timeout=10):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method,
                                     headers={"Content-Type": "application/json",
                                              **({"Authorization": f"Bearer {key}"} if key else {})})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read() or b"null")


def pinned_hyperqwen():
    """The repo's HyperQwen allowlist: image digest, model directory and vLLM settings."""
    spec = importlib.util.spec_from_file_location("agentic_hyperqwen_profile", LAUNCH_PROFILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return {"image": module.IMAGE, "environment": dict(module.PROFILE), "context": module.CONTEXT,
            "mounts": [module.MODELS_MOUNT, module.CACHE_MOUNT], "model": module.MODEL,
            "sampling": dict(module.SAMPLING)}


class ContextTooSmall(RuntimeError):
    """The server loaded the model with less context than the profile promises the agent."""


class OllamaServer:
    """An Ollama model. Activation loads it and checks the context Ollama actually gave it.

    Ollama's OpenAI-compatible endpoint uses the server's context length, not
    the request's, and silently drops the start of a prompt that does not fit.
    The profile's `context` is what OpenCode is told, so a smaller loaded
    context would corrupt sessions without any error.
    """
    LOAD_TIMEOUT = 600

    def __init__(self, name: str, profile: ModelProfile, http=_http_json):
        self.name, self.profile, self.http = name, profile, http
        self.loaded_context: int | None = None

    def activate(self) -> Endpoint:
        base = self.profile.base_url.rstrip("/")
        # Same default options as the OpenAI-compatible endpoint, so this load is the one sessions use.
        self.http(base + "/api/generate", method="POST", body={"model": self.profile.model, "stream": False},
                  timeout=self.LOAD_TIMEOUT)
        self.loaded_context = self._loaded_context(base)
        if self.loaded_context is not None and self.loaded_context < self.profile.context:
            raise ContextTooSmall(
                f"Ollama loaded {self.profile.model} with a {self.loaded_context}-token context, but profile "
                f"{self.name!r} declares {self.profile.context}. Give the model at least {self.profile.context} "
                f"tokens in Ollama (a Modelfile alias with `PARAMETER num_ctx {self.profile.context}`, or "
                f"OLLAMA_CONTEXT_LENGTH for the whole server), or lower the profile's context, then resume.")
        agent_base = (self.profile.agent_base_url or self.profile.base_url).rstrip("/")
        return Endpoint(agent_base + "/v1", self.profile.model, None, "ollama")

    def _loaded_context(self, base: str) -> int | None:
        try:
            models = (self.http(base + "/api/ps") or {}).get("models", [])
        except (OSError, urllib.error.URLError, ValueError):
            return None
        for model in models:
            if self.profile.model in {model.get("name"), model.get("model")}:
                value = model.get("context_length")
                return int(value) if isinstance(value, (int, float)) and value > 0 else None
        return None

    def deactivate(self) -> None:
        unload_ollama(self.profile.base_url, self.http, only=self.profile.model)

    def close(self) -> None:
        self.deactivate()


def unload_ollama(base_url: str, http=_http_json, only: str | None = None) -> None:
    """Ask Ollama to release GPU memory (keep_alive 0) for resident models."""
    base = base_url.rstrip("/")
    try:
        resident = [m.get("name") or m.get("model") for m in (http(base + "/api/ps") or {}).get("models", [])]
    except (OSError, urllib.error.URLError, ValueError):
        return
    for model in resident:
        if model and (only is None or model == only):
            try:
                http(base + "/api/generate", method="POST", body={"model": model, "keep_alive": 0}, timeout=60)
            except (OSError, urllib.error.URLError, ValueError):
                pass


class OpenAIServer:
    """An already-running OpenAI-compatible server the operator manages."""

    def __init__(self, name: str, profile: ModelProfile):
        self.name, self.profile = name, profile

    def activate(self) -> Endpoint:
        base = (self.profile.agent_base_url or self.profile.base_url).rstrip("/")
        return Endpoint(base if base.endswith("/v1") else base + "/v1", self.profile.model, self.profile.api_key_env)

    def deactivate(self) -> None:
        pass

    def close(self) -> None:
        pass


def docker(*args, env=None, timeout=120) -> str:
    result = subprocess.run(["docker", *args], env=env, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"docker {args[0]} failed: {result.stderr.strip()[-600:]}")
    return result.stdout.strip()


class HyperQwenServer:
    """An owned HyperQwen (vLLM) container for this run, started and stopped as the GPU is handed over."""
    KEY_ENV = "AGENTIC_HYPERQWEN_KEY"

    def __init__(self, name: str, profile: ModelProfile, run_id: str, *, docker=docker, http=_http_json,
                 sleep=time.sleep, pinned: Callable[[], dict] = pinned_hyperqwen):
        self.name, self.profile, self.run_id = name, profile, run_id
        self.docker, self.http, self.sleep = docker, http, sleep
        self.launch = profile.hyperqwen
        self.container = f"agentic-hyperqwen-{run_id[:12]}"
        self.key = os.environ.get(self.KEY_ENV) or secrets.token_urlsafe(32)
        os.environ[self.KEY_ENV] = self.key  # Inherited by agent sessions by name, never placed in argv
        self.pinned = pinned()
        self.model_id: str | None = None
        self.created = False

    def create_argv(self) -> list[str]:
        launch, pinned = self.launch, self.pinned
        environment = {**(launch.environment or pinned["environment"]), "PORT": str(launch.port)}
        mounts = launch.mounts or pinned["mounts"]
        argv = ["create", "--pull", "never", "--name", self.container,
                "--label", f"agentic-build.run={self.run_id}", "--gpus", launch.gpu, "--shm-size", launch.shm_size,
                "-p", f"{launch.bind}:{launch.port}:{launch.port}"]
        for mount in mounts:
            argv += ["--mount", mount]
        argv += ["-e", "VLLM_API_KEY"]  # value comes from the process environment
        for key, value in environment.items():
            argv += ["-e", f"{key}={value}"]
        return argv + [launch.image or pinned["image"], *launch.start_command]

    def _ensure_created(self):
        if self.created:
            return
        existing = self.docker("ps", "-a", "--filter", f"name=^{self.container}$", "--format", "{{.ID}}")
        if not existing:
            self.docker(*self.create_argv(), env={**os.environ, "VLLM_API_KEY": self.key})
            if self.launch.network:
                self.docker("network", "connect", self.launch.network, self.container)
        self.created = True

    @property
    def host_url(self) -> str:
        host = "127.0.0.1" if self.launch.bind in {"0.0.0.0", ""} else self.launch.bind
        return f"http://{host}:{self.launch.port}/v1"

    def activate(self) -> Endpoint:
        self._ensure_created()
        self.docker("start", self.container)
        deadline = time.monotonic() + self.launch.ready_timeout_seconds
        while True:
            try:
                listing = self.http(self.host_url + "/models", key=self.key, timeout=10)
                ids = [m["id"] for m in listing.get("data", [])]
                if ids:
                    break
            except (OSError, urllib.error.URLError, ValueError, KeyError):
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError("HyperQwen did not become ready")
            state = self.docker("inspect", "--format", "{{.State.Status}}", self.container)
            if state not in {"running", "created", "restarting"}:
                raise RuntimeError(f"HyperQwen container stopped while starting ({state})")
            self.sleep(3)
        wanted = self.profile.model
        self.model_id = wanted if wanted != "auto" and wanted in ids else ids[0]
        agent_url = self.profile.agent_base_url or (
            f"http://{self.container}:{self.launch.port}/v1" if self.launch.network else self.host_url)
        return Endpoint(agent_url, self.model_id, self.KEY_ENV, self.key)

    def deactivate(self) -> None:
        if self.created:
            self.docker("stop", "--time", "30", self.container, timeout=120)

    def close(self) -> None:
        if self.created:
            self.docker("rm", "--force", self.container, timeout=120)
            self.created = False


class ScriptedServer:
    def __init__(self, name: str, profile: ModelProfile):
        self.name, self.profile = name, profile

    def activate(self) -> Endpoint:
        return Endpoint("scripted://", self.name, None)

    def deactivate(self) -> None:
        pass

    def close(self) -> None:
        pass


def make_servers(models: dict[str, ModelProfile], names, run_id: str) -> dict:
    """One server per profile, except HyperQwen profiles with the same launch share one container.

    Reasoning effort and sampling are per-session OpenCode settings, so switching
    between HyperQwen at medium and xhigh never restarts the model.
    """
    servers, shared = {}, {}
    for name in sorted(names):
        profile = models[name]
        if profile.kind == "hyperqwen":
            launch = profile.hyperqwen.model_dump_json()
            if launch not in shared:
                shared[launch] = HyperQwenServer(name, profile, run_id)
            servers[name] = shared[launch]
        else:
            servers[name] = make_server(name, profile, run_id)
    return servers


def ensure_network(name: str, docker=docker) -> None:
    if name in {"bridge", "host", "none", "default"}:
        return
    if not docker("network", "ls", "--filter", f"name=^{name}$", "--format", "{{.Name}}"):
        docker("network", "create", name)


def make_server(name: str, profile: ModelProfile, run_id: str):
    if profile.kind == "hyperqwen":
        return HyperQwenServer(name, profile, run_id)
    if profile.kind == "ollama":
        return OllamaServer(name, profile)
    if profile.kind == "openai":
        return OpenAIServer(name, profile)
    return ScriptedServer(name, profile)


class GpuArbiter:
    """Keeps exactly one model resident. Switching always deactivates before activating."""

    def __init__(self, servers: dict, log: Callable[[str, dict], None] = lambda *_: None):
        self.servers, self.log = servers, log
        self.active: str | None = None
        self.endpoint: Endpoint | None = None

    def ensure(self, name: str, *, role: str | None = None) -> Endpoint:
        server = self.servers[name]
        if self.active is not None and self.servers[self.active] is server and self.endpoint is not None:
            self.active = name
            return self.endpoint
        if self.active is not None:
            self.log("model_deactivate", {"model": self.active})
            self.servers[self.active].deactivate()
            self.active, self.endpoint = None, None
        if isinstance(server, HyperQwenServer):
            for other in self.servers.values():  # Ollama keeps models resident until told otherwise
                if isinstance(other, OllamaServer):
                    unload_ollama(other.profile.base_url, other.http)
        started = time.monotonic()
        self.endpoint = server.activate()
        self.active = name
        details = {"model": name, "seconds": round(time.monotonic() - started, 1), "model_id": self.endpoint.model_id}
        if isinstance(server, OllamaServer):
            details["loaded_context"] = server.loaded_context
            if server.loaded_context is None:
                details["warning"] = "Ollama did not report the loaded context; it could not be checked"
        self.log("model_activate", details)
        return self.endpoint

    def close(self) -> None:
        errors, seen = [], set()
        for name, server in self.servers.items():
            if id(server) in seen:
                continue
            seen.add(id(server))
            try:
                server.close()
            except Exception as error:  # Close every server even if one fails
                errors.append(f"{name}: {error}")
        self.active, self.endpoint = None, None
        if errors:
            raise RuntimeError("Model cleanup failed: " + "; ".join(errors))
