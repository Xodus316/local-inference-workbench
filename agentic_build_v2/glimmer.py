"""Pinned Windows Turbo owner. The optional foreground server spans local jobs."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

MODEL = "muse-glimmer-1.5-30b-int4"
PORT = 19876
CONTEXT = 200_000
EXAMPLES = Path(__file__).resolve().parent / "examples"
DEFAULT_PIN = EXAMPLES.parents[1] / "state" / "glimmer-lineup.json"
FILES = json.loads((EXAMPLES / "glimmer-win.files.json").read_bytes())
DIGEST = hashlib.sha256(json.dumps(FILES, sort_keys=True).encode()).hexdigest()
# The trial PC required a local AVX2 ggml-cpu.dll. Pin the unmodified release
# separately so a downloaded installation cannot change builds after setup.
RELEASE_FILES = {**FILES, "binaries": {**FILES["binaries"],
    "ggml-cpu.dll": "f98a52290bbb77277e377b4c122d7406e183fd7e2996350f47a48fead845761e"}}
RELEASE_DIGEST = hashlib.sha256(json.dumps(RELEASE_FILES, sort_keys=True).encode()).hexdigest()


def make_arm(bin_dir: Path, weights_dir: Path, *, release_cpu=False) -> dict:
    digest = RELEASE_DIGEST if release_cpu else DIGEST
    paths = {"bin_dir": str(bin_dir.resolve(strict=True)), "weights_dir": str(weights_dir.resolve(strict=True))}
    return {"backend": "glimmer", "model": MODEL, "port": PORT, "context": CONTEXT,
            "reasoning": "xhigh", "package_sha256": digest,
            "pin": {**paths, "model_manifest_sha256": digest}}


class GlimmerOwner:
    """A private loopback server. Only the child started here can be stopped here."""

    model = MODEL
    context = CONTEXT
    vision_enabled = True
    inline_vision = True

    def __init__(self, directory, pin, *, port=PORT):
        if pin["model_manifest_sha256"] not in (DIGEST, RELEASE_DIGEST) or port != PORT:
            raise ValueError("Unexpected Windows Turbo build or port")
        self.pin = pin
        self.bin = Path(pin["bin_dir"]).resolve(strict=True)
        self.weights = Path(pin["weights_dir"]).resolve(strict=True)
        self.directory = Path(directory)
        self.endpoint = f"http://127.0.0.1:{port}"
        self.api_key = secrets.token_urlsafe(32)
        self.bridge = self
        self.process = None
        self.artist_frames = ()
        self.sample_effort = "xhigh"
        self.verified = False

    def __enter__(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        return self

    def __exit__(self, *exc):
        self.deactivate()

    def verify_files(self):
        files = RELEASE_FILES if self.pin["model_manifest_sha256"] == RELEASE_DIGEST else FILES
        for group, parent in (("binaries", self.bin), ("weights", self.weights)):
            for filename, expected in files[group].items():
                with (parent / filename).open("rb") as stream:
                    actual = hashlib.file_digest(stream, "sha256").hexdigest()
                if actual != expected:
                    raise ValueError(f"Windows Turbo verification failed for {filename}")
        self.verified = True

    def command(self):
        target = "Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf"
        return [
            str(self.bin / "llama-server.exe"), "--host", "127.0.0.1", "--port", str(PORT),
            "--model", str(self.weights / target), "--alias", MODEL, "--ctx-size", str(CONTEXT),
            "--parallel", "1", "--slots", "--jinja", "--n-gpu-layers", "all", "--fit", "off",
            "--no-context-shift", "--n-predict", "-1", "--cache-type-k", "q8_0", "--cache-type-v", "q8_0",
            "-lv", "4", "--device", "CUDA0", "--override-tensor", "token_embd.weight=CUDA0",
            "--flash-attn", "on", "--spec-type", "draft-dflash",
            "--spec-draft-model", str(self.weights / ("dflash-" + target)), "--spec-draft-ngl", "all",
            "--spec-draft-n-max", "15", "--spec-draft-override-tensor", "token_embd.weight=CUDA0",
            "--temp", "1", "--top-k", "64", "--top-p", "0.95", "--min-p", "0", "--no-webui",
            "--mmproj", str(self.weights / "mmproj-Muse-Glimmer-1.5-30B-INT4.gguf"),
        ]

    def activate(self, cancel, deadline):
        if self.process is not None:
            raise RuntimeError("Glimmer is already active")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", PORT))
        if not self.verified:
            self.verify_files()
        if cancel.is_set() or time.monotonic() >= deadline:
            raise TimeoutError("Glimmer startup cancelled or timed out")
        env = dict(os.environ, LLAMA_API_KEY=self.api_key, SPEC_TREE_N="32", SPEC_TREE_GROW="0.01,0.5,0.8",
                   LLAMA_ARG_BATCH="1536", GLIMMER_MASK_FREE="1", GLIMMER_Q8_ATTN="0")
        with (self.directory / "server.log").open("ab") as log:
            self.process = subprocess.Popen(self.command(), env=env, cwd=self.bin,
                creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        try:
            req = Request(self.endpoint + "/v1/models", headers={"Authorization": "Bearer " + self.api_key})
            while not cancel.is_set() and time.monotonic() < deadline:
                if self.process.poll() is not None:
                    raise RuntimeError("Windows Turbo exited during startup. Check server.log")
                try:
                    with urlopen(req, timeout=3) as response:
                        models = json.load(response)["data"]
                except HTTPError as exc:
                    if exc.code != 503:
                        raise
                except (URLError, TimeoutError, ConnectionError):
                    pass
                else:
                    if [row["id"] for row in models] != [MODEL]:
                        raise RuntimeError("Unexpected Windows Turbo model")
                    return {"model_manifest_sha256": self.pin["model_manifest_sha256"]}
                cancel.wait(0.5)
            raise TimeoutError("Glimmer readiness timed out or was cancelled")
        except BaseException:
            self.deactivate()
            raise

    def wait_cleanup(self):
        # The synchronous vision request has consumed the complete SSE stream.
        if self.process is None or self.process.poll() is not None:
            raise RuntimeError("Windows Turbo is no longer running")

    def deactivate(self):
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
            self.process.wait(timeout=30)
            self.process = None
        return {"stopped": True, "transport_drained": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    setup = sub.add_parser("configure")
    setup.add_argument("--bin-dir", required=True, type=Path)
    setup.add_argument("--weights-dir", required=True, type=Path)
    setup.add_argument("--release-cpu", action="store_true", help="Pin the original Windows v0.3.0 CPU DLL")
    setup.add_argument("--seal2-from", type=Path, help="Copy just Seal2 from a trusted installed lineup")
    setup.add_argument("--output", type=Path, default=DEFAULT_PIN)
    serve = sub.add_parser("serve")
    serve.add_argument("--pin", type=Path, default=DEFAULT_PIN)
    args = parser.parse_args()
    if args.command == "configure":
        models = {"glimmer": make_arm(args.bin_dir, args.weights_dir, release_cpu=args.release_cpu)}
        if args.seal2_from:
            arm = json.loads(args.seal2_from.read_text(encoding="utf-8-sig"))["models"]["seal2"]
            if arm["backend"] != "seal2":
                parser.error("Expected a Seal2 deployment")
            models["seal2"] = arm
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as output:
            json.dump({"models": models}, output, indent=2)
        print(f"Created {args.output}. Files will be verified at launch.")
        return
    key = os.environ.get("GLIMMER_API_KEY")
    if not key or len(key) < 32:
        parser.error("Set GLIMMER_API_KEY to a fresh random value of at least 32 characters")
    arm = json.loads(args.pin.read_text(encoding="utf-8-sig"))["models"]["glimmer"]
    with GlimmerOwner(args.pin.parent / "resident-glimmer", arm["pin"], port=arm["port"]) as owner:
        owner.api_key = key
        try:
            owner.activate(threading.Event(), time.monotonic() + 900)
            print("Glimmer ready. Press Ctrl+C to release the GPU.", flush=True)
            if owner.process.wait():
                raise SystemExit("Windows Turbo exited unexpectedly")
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
