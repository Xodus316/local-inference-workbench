"""Docker ownership for the pinned B11 Strata engine and original-terminal bridge."""
from pathlib import Path
from uuid import uuid4
import hashlib
import json
import os
import re
import runpy
import secrets
import subprocess
import time

from strata_backend import Bridge

wrapper = Path(__file__).with_name("strata_replay_server.py")


def docker(*args, env=None, timeout=150):
    return subprocess.check_output(["docker",*args], env=env, text=True, timeout=timeout).strip()


class Backend:
    def __init__(self, directory, pin, *, port):
        self.pin, self.directory, self.port = pin, Path(directory).resolve(), port
        self.model, self.context = pin["model"], pin["context"]
        self.secret = secrets.token_urlsafe(32)
        self.bridge = Bridge(f"http://127.0.0.1:{port}", self.secret, model=self.model,
                             context=self.context,directory=self.directory/"requests",backend_identity=pin)
        self.bridge._identity["name"] = "strata"
        self.container = None
        self.last_exit = None
        self.mounts = {name: Path(path).resolve(strict=True) for name, path in pin["mounts"].items()}
        if set(self.mounts) != {"weights","trunk","pack","mtp","tokenizer","terminal"}:
            raise ValueError("Incomplete Qwen4-opt mount set")
        if hashlib.sha256(wrapper.read_bytes()).hexdigest() != pin["server_wrapper_sha256"]:
            raise ValueError("Qwen4-opt server wrapper differs from its pin")

    @property
    def owner(self):
        return self.container

    def __enter__(self):
        self.directory.mkdir(parents=True,exist_ok=False)
        self.bridge.__enter__()
        return self

    def inspect(self):
        # Only extract ownership and lifecycle fields. Container env contains a private key.
        value = docker("inspect","--format",
            '{{.Id}} {{.Image}} {{index .Config.Labels "workbench.general-qwen4-owner"}} {{json .State}}',self.container)
        ident,image,label,state = value.split(" ",3)
        if (ident,image,label) != (self.container,self.pin["image"],self.label):
            raise RuntimeError("B11 container ownership changed")
        return json.loads(state)

    def activate(self, cancel, deadline):
        try:
            return self._activate(cancel, deadline)
        except RuntimeError:
            if not self.container or self.bridge.instance_id is not None or self.inspect()["Running"]:
                raise
            log = subprocess.run(
                ["docker","logs","--tail","120",self.container],capture_output=True,timeout=30,check=True)
            if b"short read or unreadable shard" not in log.stderr+log.stdout:
                raise
            self.deactivate()
            if cancel.is_set() or time.monotonic() >= deadline:
                raise
            # Read through the same Linux bind mount before a fresh process opens
            # its parallel expert readers. No ready instance or turn is retried.
            checksum = docker("run","--rm","--pull","never","--entrypoint","sha256sum",
                "--mount",f"type=bind,source={self.mounts['trunk']},target=/trunk,readonly",
                self.pin["image"],"/trunk/trunk40.gguf",timeout=600).split()[0]
            if checksum != self.pin["trunk_sha256"]:
                raise ValueError("Failed load: Docker-visible Qwen4 trunk differs from the pin")
            (self.launch/"recovery.json").write_text(json.dumps({"trunk_sha256":checksum,"before_dispatch":True}))
            return self._activate(cancel, deadline)

    def _activate(self, cancel, deadline):
        if cancel.is_set() or time.monotonic() >= deadline:
            raise InterruptedError("B11 activation cancelled")
        if self.container is not None:
            return self.bridge.resident()
        self.label = uuid4().hex
        launch = self.launch = self.directory/self.label[:12]
        launch.mkdir()
        config = Path(self.pin["configuration"])
        raw = config.read_bytes()
        if hashlib.sha256(raw).hexdigest() != self.pin["config_sha256"]:
            raise ValueError("B11 engine configuration changed")
        (launch/"config.json").write_bytes(raw)
        mounts = [(path, name) for name, path in self.mounts.items()] + [(wrapper, "bridge.py")]
        terminal = self.mounts["terminal"]
        args = ["--engine","strata","--config","/runlog/config.json","--port","18081","--host","0.0.0.0",
                "--no-fit-max-tokens","--parallel","1","--owner-fd","0","--shutdown-timeout","30","--ready-file","/runlog/ready.json"]
        key = secrets.token_bytes(32)
        signer = runpy.run_path(str(terminal/"serve/launch_identity.py"))["attestation"]
        self.bridge.launch_attestation = signer(key,raw,args)
        create = ["create","--interactive","--pull","never","--gpus","device=0","--label","workbench.general-qwen4-owner="+self.label,
                  "--name","workbench-general-qwen4-"+self.label,"-p",f"127.0.0.1:{self.port}:18081",
                  "-e","STRATA_API_KEY","-e","STRATA_OWNER_ATTEST_KEY","-e","STRATA_TOOL_MARKUP_RETRY=0",
                  "--entrypoint","python3"]
        for path,dest in mounts:
            create += ["--mount",f"type=bind,source={path.resolve(strict=True)},target=/{dest},readonly"]
        create += ["--mount",f"type=bind,source={launch},target=/runlog",self.pin["image"],
                   "/bridge.py","/terminal","/runlog/events.jsonl",*args]
        self.container = docker(*create,env={**os.environ,"STRATA_API_KEY":self.secret,"STRATA_OWNER_ATTEST_KEY":key.hex()})
        if not re.fullmatch("[0-9a-f]{64}",self.container):
            raise RuntimeError("B11 container ID unavailable")
        self.inspect()
        (launch/"owner.json").write_text(json.dumps(dict(container=self.container,label=self.label,image=self.pin["image"])))
        docker("start",self.container)
        end = min(deadline,time.monotonic()+1200)
        while not (launch/"ready.json").exists():
            if cancel.is_set() or time.monotonic() >= end or not self.inspect()["Running"]:
                raise RuntimeError("Owned B11 server did not become ready")
            time.sleep(2)
        ready = json.loads((launch/"ready.json").read_bytes())
        assert (ready["model_id"],ready["model_state"],ready["bound_port"]) == (self.model,"ready",18081)
        self.bridge.instance_id = ready["instance_id"]
        return self.bridge.resident()

    def deactivate(self):
        try:
            self.bridge.wait_cleanup()
            drained = True
        except Exception:
            drained = False
        if self.container is not None:
            if self.inspect()["Running"]:
                docker("stop","--time","65",self.container)
            state = self.inspect()
            assert not state["Running"] and state["Pid"] == 0
            with (self.launch/"server.log").open("wb") as log:
                subprocess.run(["docker","logs","--tail","100",self.container],stdout=log,stderr=subprocess.STDOUT,timeout=30)
            ledger = self.launch/"events.jsonl"
            events = [json.loads(v) for v in ledger.read_bytes().splitlines()] if ledger.exists() else []
            last = events[-1] if events else {}
            never_ready = (self.bridge.instance_id is None and not events and state["ExitCode"] != 0
                           and not (self.launch/"ready.json").exists())
            drained = bool(drained and (never_ready or (state["ExitCode"]==0 and last.get("event")=="stopped" and
                           last.get("instance_id")==self.bridge.instance_id and last.get("drained") and
                           last.get("cancelled_requests")==0)))
            self.last_exit = {"stopped":True,"transport_drained":drained,"container_pid":0,
                              "never_ready":never_ready,"owner":self.container,"instance_id":self.bridge.instance_id}
            (self.launch/"cleanup.json").write_text(json.dumps(self.last_exit))
            docker("rm",self.container)
            self.container = self.bridge.instance_id = None
        if not drained or self.last_exit and not self.last_exit["transport_drained"]:
            raise RuntimeError("B11 release did not confirm a drained backend")
        return self.last_exit or {"stopped":True,"transport_drained":True,"container_pid":0}

    def __exit__(self,*args):
        try:
            receipt = self.deactivate()
        finally:
            self.bridge.__exit__(*args)
        (self.directory/"cleanup.json").write_text(json.dumps({**receipt,"bridge_closed":True}))
