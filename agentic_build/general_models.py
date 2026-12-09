"""Use the installed General lineup and its single-GPU ownership and transport."""
from contextlib import ExitStack, contextmanager
import hashlib
import json
from pathlib import Path
import sys
from threading import Event
import time
from urllib.parse import urlsplit
from uuid import uuid4

from .config import Config, ROLES
from .models import Endpoint


# The prototype tester authors independent acceptance tests. Its additional
# arbiter interprets the public contract, the same responsibility as plan checking.
# The existing reviewer lease is pinned to Seal2 in both General lineups.
GENERAL_ROLE = {**{role: role for role in ROLES}, "tester": "test_author", "arbiter": "plan_checker",
                "game_artist": "reviewer"}
KEY_ENV = "AGENTIC_GENERAL_SESSION_KEY"


@contextmanager
def thinking_budget(bridge, tokens):
    """Reserve output for the agent's file writes or reply on the two vLLM backends."""
    forward = bridge._forward

    def bounded(handler, body, receipt, started):
        budget = body.get("thinking_token_budget")
        body["thinking_token_budget"] = min(budget, tokens) if type(budget) is int and budget > 0 else tokens
        receipt["agentic_thinking_token_budget"] = body["thinking_token_budget"]
        return forward(handler, body, receipt, started)

    bridge._forward = bounded
    try:
        yield
    finally:
        bridge._forward = forward


def load_lineup(root, raw, directory):
    root = root.resolve()
    adapters = root / "examples" / "hyperqwen"
    # The hardware adapters also import modules lazily during execution.
    for path in (str(adapters), str(root)):
        if path not in sys.path[:2]:
            sys.path.insert(0, path)
    import general_lineup
    if Path(general_lineup.__file__).resolve() != adapters / "general_lineup.py":
        raise ValueError("The loaded General adapter belongs to another checkout")
    return general_lineup.Lineup(json.loads(raw), directory)


def with_general_lineup(config, pin_path):
    """Freeze the installed General role mapping without opening any leases."""
    pin_path = pin_path.resolve()
    raw = pin_path.read_bytes()
    root = Path(__file__).resolve().parents[1]
    lineup = load_lineup(root, raw, Path("__not_executed__"))
    models = {alias: {"kind": "general", "model": arm["model"], "context": arm["context"],
                      "output_tokens": min(32768, arm["context"] // 2), "reasoning_effort": arm["reasoning"]}
              for alias, arm in lineup.models.items()}
    return Config.model_validate({**config.model_dump(), "models": models,
                                  "roles": {role: lineup.routes[owner] for role, owner in GENERAL_ROLE.items()},
                                  "general_lineup": {"checkout": root, "pin": pin_path,
                                                     "sha256": hashlib.sha256(raw).hexdigest()}})


class GeneralModels:
    def __init__(self, config, directory, log):
        deployment = config.general_lineup
        raw = deployment.pin.read_bytes()
        if hashlib.sha256(raw).hexdigest() != deployment.sha256:
            raise ValueError("General deployment pin changed")
        self.lineup = load_lineup(deployment.checkout, raw, directory / "backends" / uuid4().hex)
        self.config, self.log = config, log
        for role, owner_role in GENERAL_ROLE.items():
            alias, profile = config.profile(role)
            arm = self.lineup.models[self.lineup.routes[owner_role]]
            if (alias, profile.model, profile.context, profile.reasoning_effort) != (
                    self.lineup.routes[owner_role], arm["model"], arm["context"], arm["reasoning"]):
                raise ValueError(f"Prototype role {role} differs from its pinned General assignment")
        self.group = self.lineup.group
        self.lease, self.turn = ExitStack(), ExitStack()
        self.entered = False
        self.cancel = Event()

    def ensure(self, name, *, role):
        self.turn.close()
        if not self.entered:
            self.lease.enter_context(self.group)
            self.entered = True
        owner_role = GENERAL_ROLE[role]
        started = time.monotonic()
        resident = self.group.active is self.group.owners()[name]
        identity = self.group.acquire(owner_role, self.cancel, started + self.config.limits.session_timeout_seconds)
        owner = self.group.owners()[name]
        bridge = owner.bridge
        bridge.enforce_context_budget = True
        bridge.sample_effort = self.lineup.models[name]["reasoning"]
        bridge.general_role = role
        self.turn.enter_context(bridge.turn_profile("agentic_" + role, "medium"))
        if name in {"hyperqwen", "hyperinkling"}:
            output = self.config.models[name].output_tokens
            budget = min(8192 if role in {"planner", "tester"} else 16384, output // 2)
            self.turn.enter_context(thinking_budget(bridge, budget))
        self.turn.callback(bridge.wait_cleanup)
        # Pass the per-lease credential to Docker by environment name only.
        url = urlsplit(bridge.endpoint)
        if url.hostname != "127.0.0.1" or not url.port:
            raise ValueError("Expected the owned General loopback bridge")
        host = "host.docker.internal" if self.config.sandbox.kind == "docker" else url.hostname
        self.log("model_activate", {"model": name, "role": role, "model_id": owner.model,
                                    "reused_resident_model": resident,
                                    "manifest": identity["model_manifest_sha256"],
                                    "seconds": round(time.monotonic() - started, 2)})
        return Endpoint(f"http://{host}:{url.port}/v1", owner.model, KEY_ENV, bridge.api_key)

    def run_reply(self, task, agent):
        """Retain the visible final answer if the tool-free OpenCode client stalls."""
        from .agents import SessionResult
        bridge = self.group.owners()[task.profile_name].bridge
        original = bridge._forward
        requests = []
        completed = {}

        def observe(handler, body, receipt, started):
            request_id = receipt["request_id"]
            requests.append(request_id)
            if (task.profile_name in {"hyperqwen", "hyperinkling"} and len(task.prompt.encode()) < 16000
                    and not task.title.startswith("Fix ") and "was rejected" not in task.prompt):
                body["thinking_token_budget"] = 2048
            chunks = []
            for raw in original(handler, body, receipt, started):
                data = b"\n".join(l[5:].strip() for l in raw.splitlines() if l.startswith(b"data:"))
                if data and data != b"[DONE]":
                    for choice in json.loads(data).get("choices", []):
                        value = (choice.get("delta") or {}).get("content")
                        if choice.get("index") == 0 and isinstance(value, str):
                            chunks.append(value)
                yield raw
            if chunks:
                completed[request_id] = "".join(chunks)

        def verified():
            if len(requests) != 1 or requests[0] not in completed:
                return None
            request_id = requests[0]
            path = bridge.directory / (request_id + ".json")
            try:
                receipt = json.loads(path.read_bytes())
            except (FileNotFoundError, json.JSONDecodeError):
                return None
            manifest = self.lineup.models[task.profile_name]["package_sha256"]
            expected = dict(request_id=request_id, role=task.role, model=task.endpoint.model_id,
                            stage="agentic_" + task.role, native_model_manifest_sha256=manifest,
                            status="completed", http_status=200, done_event=True, finish_reason="stop")
            if receipt.get("auxiliary_request") or any(receipt.get(k) != v for k, v in expected.items()):
                return None
            return request_id, completed[request_id]

        task.extra["native_reply_ready"] = verified
        bridge._forward = observe
        try:
            result = agent.run(task)
        finally:
            try:
                bridge.wait_cleanup()
            finally:
                bridge._forward = original
                task.extra.pop("native_reply_ready", None)
        fallback = verified()
        if result.ok or fallback is None:
            return result
        request_id, reply = fallback
        record = {"request_id": request_id, "original_client_result": result.reason, "reply": reply,
                  "prompt_sha256": hashlib.sha256(task.prompt.encode()).hexdigest()}
        task.transcript.with_suffix(".native-reply.json").write_text(json.dumps(record), encoding="utf-8")
        return SessionResult(True, "recovered completed native reply " + request_id, 1, result.seconds, reply)

    def attach_artist_frames(self, name, frames):
        owner = self.group.owners()[name]
        if not getattr(owner, "vision_enabled", False) or not frames:
            return False
        from .artist_vision import verify
        receipt = verify(owner.bridge, frames, min(90, self.config.limits.session_timeout_seconds))
        self.log("artist_vision_check", {"model": name, **receipt})
        self.artist_vision = receipt
        if not receipt["passed"]:
            raise RuntimeError("Artist failed the blind image check. Check the vision projector and resume this step.")
        owner.bridge.artist_frames = tuple(frames)
        self.turn.callback(setattr, owner.bridge, "artist_frames", ())
        return True

    def close(self):
        try:
            self.turn.close()
        finally:
            self.lease.close()
