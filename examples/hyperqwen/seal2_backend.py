"""Owned native Seppia server and release-matched CPU chat renderer for General."""
import base64
import hashlib
import json
from pathlib import Path
from queue import Empty, Queue
import re
import secrets
import subprocess
from threading import Lock, Thread
import time
from urllib.request import urlopen
from uuid import uuid4

from native_backend import save
from orchestrator.store import digest
from strata_backend import OriginalTerminalBridge, file_hash

MODEL = "qwen4-35b-a3b-ud-iq4-xs"
CONTEXT = 200000
PROJECTOR_SHA256 = "3805de49141d2695d7d399ec67766b9f9d9b5f7b00050c1f3e78b3793be77ac6"


def listening_pid(port):
    endpoint = f"127.0.0.1:{port}"
    listing = subprocess.check_output(["netstat", "-ano", "-p", "tcp"], text=True, timeout=10)
    for line in listing.splitlines():
        fields = line.split()
        if len(fields) == 5 and fields[:2] == ["TCP", endpoint] and fields[2] == "0.0.0.0:0":
            return int(fields[-1])
    return None


class Bridge(OriginalTerminalBridge):
    sample_effort = "high"
    artist_frames = ()

    def get(self, path):
        with urlopen(self._identity["upstream_endpoint"] + path, timeout=5) as response:
            return json.load(response)

    def model_record(self):
        if self.process is None or self.process.poll() is not None:
            raise ValueError("Owned Seppia process is unavailable")
        if [row["id"] for row in self.get("/v1/models")["data"]] != [self.model]:
            raise ValueError("Seppia model differs from the approved role")
        return {"id": self.model, "object": "model", "owned_by": "seppia", "max_model_len": self.context}

    def _framed_input_tokens(self, body):
        with self.renderer_lock:
            self.renderer.stdin.write(json.dumps(body, ensure_ascii=True) + "\n")
            self.renderer.stdin.flush()
            count = int(self.renderer.stdout.readline())
            return count + getattr(self, "_image_token_delta", 0)

    def _forward(self, handler, body, result, started):
        self._image_token_delta = 0
        # Account for inline PNG image_url attachments sent directly by multimodal callers (e.g. v2 Phase 4).
        for msg in body.get("messages") or ():
            content = msg.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict) or part.get("type") != "image_url":
                    continue
                url = str((part.get("image_url") or {}).get("url") or "")
                prefix = "data:image/png;base64,"
                if url.startswith(prefix):
                    try:
                        head = base64.b64decode(url[len(prefix) : len(prefix) + 40])
                        if len(head) >= 24 and head[:8] == b"\x89PNG\r\n\x1a\n":
                            width = int.from_bytes(head[16:20], "big")
                            height = int.from_bytes(head[20:24], "big")
                            self._image_token_delta += ((width + 31) // 32) * ((height + 31) // 32) - 1
                    except Exception:
                        pass
        if self.artist_frames and result.get("stage") == "agentic_game_artist":
            from native_adapter import is_opencode_compaction
            message = None
            for candidate in body["messages"]:
                if candidate.get("role") != "user":
                    continue
                # After a context summary the original prompt marker may be gone.
                # Keep the most recent user turn as the fallback anchor.
                message = candidate
                content = candidate.get("content")
                parts = [{"type":"text", "text":content}] if isinstance(content, str) else list(content or ())
                if any(isinstance(p, dict) and "[Game art screenshots]" in str(p.get("text","")) for p in parts):
                    break
            if message is not None and not is_opencode_compaction(body):
                receipts = []
                for label, data in self.artist_frames:
                    width = int.from_bytes(data[16:20], "big")
                    height = int.from_bytes(data[20:24], "big")
                    # The bounded game frames are below the native resize threshold.
                    # Replace the CPU chat template's one image placeholder with 32px vision tiles.
                    self._image_token_delta += ((width+31)//32)*((height+31)//32)-1
                    parts += [{"type":"text","text":label},
                              {"type":"image_url","image_url":{"url":"data:image/png;base64,"+base64.b64encode(data).decode("ascii")}}]
                    receipts.append({"label":label,"sha256":hashlib.sha256(data).hexdigest()})
                message["content"] = parts
                result["artist_screenshots"] = receipts
        try:
            for event in super()._forward(handler, body, result, started):
                if event.strip() == b"data: [DONE]":
                    result["seppia_timing"] = self.settled_timing(result["usage"])
                yield event
        finally:
            self._image_token_delta = 0

    def settled_timing(self, usage):
        # The SSE handler can send DONE before the engine publishes last_request.
        expected = (usage["prompt_tokens"], usage["completion_tokens"])
        until = time.monotonic() + 10
        while time.monotonic() < until:
            stats = self.get("/v1/stats")
            timing = stats["last_request"]
            if (not stats["queue"]["running"] and not stats["queue"]["waiting"]
                    and (timing["prompt_tokens"], timing["generated_tokens"]) == expected):
                return timing
            time.sleep(0.05)
        raise ValueError("Seppia did not settle with its terminal token counts")


class Backend:
    model, context = MODEL, CONTEXT

    def __init__(self, directory, pin, *, port):
        self.directory, self.pin, self.port = Path(directory), pin, port
        if (pin["model"], pin["context"]) != (MODEL, CONTEXT) or not re.fullmatch(
                r"sha256:[0-9a-f]{64}", pin["counter_image"]):
            raise ValueError("Invalid Seal2 deployment pin")
        self.exe = Path(pin["executable"])
        self.counter = Path(pin["renderer"])
        self.draft = Path(pin["drafter_directory"])
        self.target = Path(pin["weights"][0]["path"])
        self.projector = self.target.parent.parent / "Qwen4-35B-A3B-vision" / "mmproj-F16.gguf"
        self.vision_enabled = self.projector.is_file()
        files = [{key: row[key] for key in ("name", "size_bytes", "sha256")} for row in pin["weights"]]
        if (len(files) != 2 or len({r["name"] for r in files}) != 2
                or digest({"files": sorted(files, key=lambda r: r["name"])}) != pin["model_manifest_sha256"]
                or any(Path(r["path"]) != self.target.parent / r["name"] for r in pin["weights"])
                or not self.target.name.endswith("-00001-of-00002.gguf")):
            raise ValueError("Invalid Seal2 GGUF shard manifest")
        self.bridge = Bridge(f"http://127.0.0.1:{port}", secrets.token_urlsafe(32), model=MODEL,
                             context=CONTEXT, directory=self.directory/"requests", backend_identity=pin)
        self.bridge._identity["name"] = "seppia-v0.5.0-seal2"
        self.bridge.renderer_lock = Lock()
        self.bridge.process = self.renderer = self.owner = None
        self.verified = False
        self.launch = None

    def verify_assets(self):
        files = [(self.exe, self.pin["native_executable_sha256"]), (self.counter, self.pin["cpu_renderer_sha256"])]
        if self.vision_enabled:
            files.append((self.projector, PROJECTOR_SHA256))
        for row in self.pin["weights"]:
            path = Path(row["path"])
            if path.stat().st_size != row["size_bytes"]:
                raise ValueError("Seal2 weight size changed")
            files.append((path, row["sha256"]))
        if {p.name for p in self.draft.iterdir() if p.is_file()} != set(self.pin["drafter_files"]):
            raise ValueError("Seal2 drafter inventory changed")
        files.extend((self.draft/name, value) for name, value in self.pin["drafter_files"].items())
        for path, expected in files:
            if file_hash(path) != expected:
                raise ValueError(f"Seal2 file differs from the deployment pin: {path.name}")
        self.verified = True

    def __enter__(self):
        self.directory.mkdir(parents=True, exist_ok=False)
        self.bridge.__enter__()
        return self

    def activate(self, cancel, deadline):
        if cancel.is_set() or time.monotonic() >= deadline:
            raise InterruptedError("Seal2 activation cancelled")
        if self.bridge.process is not None:
            return self.bridge.resident()
        if not self.verified:
            self.verify_assets()
        if listening_pid(self.port) is not None:
            raise ValueError("Seal2 port already has a listener")
        self.launch = self.directory / uuid4().hex
        self.launch.mkdir()
        try:
            self._start_renderer(cancel, deadline)
            command = [str(self.exe), "serve", str(self.target), "--host", "127.0.0.1", "--port", str(self.port),
                       "--model-id", MODEL, "--ctx", str(CONTEXT), "--quant", "kv=seal2", "--kv-host-budget", "off",
                       "--kv-disk", "off", "--embed-host", "on",
                       *(["--vision", str(self.projector)] if self.vision_enabled else ["--no-vision"]), "--drafter", "dflash2",
                       "--drafter-path", str(self.draft)]
            with (self.launch/"server.log").open("xb") as log:
                process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT,
                                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.bridge.process = process
            self.owner = str(process.pid)
            save(self.launch/"owner.json", {"pid": process.pid, "port": self.port})
            until = min(deadline, time.monotonic()+480)
            while not cancel.is_set() and time.monotonic() < until:
                if process.poll() is not None:
                    raise RuntimeError("Owned Seppia exited during load")
                try:
                    stats = self.bridge.get("/v1/stats")
                except OSError:
                    cancel.wait(1)
                    continue
                if (listening_pid(self.port) != process.pid or stats["model"] != MODEL
                        or stats["kv"]["format"] != "seal2" or stats["kv"]["max_tokens"] != CONTEXT
                        or stats["drafter"]["kind"] != "dflash2" or stats["parking"] != {"host": None, "disk": None}):
                    raise ValueError("Seppia listener or live deployment differs from its pin")
                save(self.launch/"placement.json", stats)
                return self.bridge.resident()
            raise TimeoutError("Seal2 load deadline or cancellation")
        except BaseException:
            self.deactivate()
            raise

    def _start_renderer(self, cancel, deadline):
        args = ["docker", "run", "--pull", "never", "--rm", "--network", "none", "-i",
                "--cidfile", str(self.launch/"renderer.cid"), "-v", f"{self.counter.as_posix()}:/helper/count:ro",
                "-v", f"{self.target.parent.as_posix()}:/weights:ro", "--entrypoint", "/helper/count",
                self.pin["counter_image"], "/weights/"+self.target.name]
        self.renderer = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                         encoding="utf8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        ready = Queue(maxsize=1)
        stdout = self.renderer.stdout
        Thread(target=lambda: ready.put(stdout.readline().strip()), daemon=True).start()
        until = min(deadline, time.monotonic()+120)
        while not cancel.is_set() and time.monotonic() < until:
            try:
                message = ready.get(timeout=0.5)
            except Empty:
                continue
            if message != "ready":
                raise ValueError("Seal2 CPU renderer failed to load")
            self.bridge.renderer = self.renderer
            return
        raise TimeoutError("Seal2 renderer load deadline or cancellation")

    def deactivate(self):
        with self.bridge._dispatch:
            drained = not self.bridge._unsettled
            process = self.bridge.process
            receipt = {"stopped": True, "transport_drained": drained, "pid": None, "exit_code": None}
            if process is not None:
                if process.poll() is None:
                    process.terminate()
                receipt.update(pid=process.pid, exit_code=process.wait(60))
                self.bridge.process = self.owner = None
            if self.renderer is not None:
                try:
                    self.renderer.stdin.close()
                    try:
                        receipt["renderer_exit"] = self.renderer.wait(60)
                    except subprocess.TimeoutExpired:
                        cid = (self.launch/"renderer.cid").read_text().strip()
                        if not re.fullmatch(r"[0-9a-f]{64}", cid):
                            raise ValueError("Missing exact Seal2 renderer ID")
                        subprocess.run(["docker", "stop", "--time", "5", cid], check=True, timeout=30)
                        receipt["renderer_exit"] = self.renderer.wait(15)
                finally:
                    self.renderer.stdout.close()
                self.renderer = self.bridge.renderer = None
            if self.launch is not None:
                save(self.launch/"release.json", receipt)
                self.launch = None
            if not drained or receipt.get("renderer_exit", 0) != 0:
                raise ValueError("Seal2 transport or CPU renderer did not settle")
            return receipt

    def __exit__(self, *args):
        try:
            receipt = self.deactivate()
        finally:
            self.bridge.__exit__(*args)
        save(self.directory/"cleanup.json", {**receipt, "bridge_closed": True})


def verify_closed(directory):
    closed = json.loads((directory/"cleanup.json").read_bytes())
    if not all(closed.get(k) is True for k in ("stopped", "transport_drained", "bridge_closed")):
        raise ValueError("Missing Seal2 cleanup evidence")
    for launch in directory.glob("*/owner.json"):
        owner = json.loads(launch.read_bytes())
        release = json.loads(launch.with_name("release.json").read_bytes())
        cid = launch.with_name("renderer.cid").read_text().strip()
        if (release["pid"] != owner["pid"] or type(release["exit_code"]) is not int or not release["stopped"]
                or not release["transport_drained"] or release["renderer_exit"] != 0
                or not re.fullmatch(r"[0-9a-f]{64}", cid)):
            raise ValueError("Seal2 release differs from its owned launch")
        if subprocess.check_output(["docker", "ps", "-aq", "--no-trunc", "--filter", "id="+cid], text=True).strip():
            raise ValueError("Owned Seal2 renderer is still present")
    return closed
