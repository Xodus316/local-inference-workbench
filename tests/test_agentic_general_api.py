import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from agentic_build.agents import ScriptedAgent
from agentic_build.workflow import Run
from orchestrator.config import Config
from orchestrator.general_coding import AgenticCodingConfig
from orchestrator.runtime import Runtime
from test_agentic_build import base_scripts, config


class AgenticGeneralApiTests(unittest.TestCase):
    def test_cli_validates_pre_graphics_manifest_and_rejects_an_added_role(self):
        import hashlib
        from agentic_build.general_cli import main

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = config().model_dump(mode="json")
            old["roles"].pop("game_artist")
            manifest = json.dumps({"config": old, "prompt": "Build a calculator"}).encode()
            (root / "agentic-manifest.json").write_bytes(manifest)
            (root / "config.json").write_text(json.dumps(old))
            (root / "state.json").write_text(json.dumps({"prompt": "Build a calculator", "run_id": "old"}))
            args = ["validate", "--data", str(root), "--manifest-sha256", hashlib.sha256(manifest).hexdigest()]
            self.assertEqual(main(args), 0)
            old["roles"]["game_artist"] = "m"
            (root / "config.json").write_text(json.dumps(old))
            with self.assertRaises(SystemExit):
                main(args)

    def test_prepare_approve_pause_for_plan_resume_and_deliver(self):
        agent = ScriptedAgent(base_scripts())

        class LocalRun(Run):
            # Exercise the real graph, Git checkpoints and gates with a local test transport.
            def __init__(self, directory, frozen):
                local = config(approve_plan=True)
                super().__init__(directory, local, agent=agent)

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            profile = config(approve_plan=True).model_dump(mode="json")
            profile.update(sandbox={"kind": "docker", "image": "test:local"}, agent={"kind": "opencode"})
            path = root / "profile.json"
            path.write_text(json.dumps(profile), encoding="utf-8")
            cfg = Config(build={"general_coding": {"workflow_config": str(path)}})
            self.assertIsInstance(cfg.build.general_coding, AgenticCodingConfig)
            runtime = Runtime(root / "service", cfg)
            try:
                with patch("orchestrator.agentic_coding.subprocess.run",
                           return_value=SimpleNamespace(stdout="sha256:" + "a"*64)):
                    row = runtime.prepare({"mode": "build", "prompt": "Build a calculator",
                                           "sources": [{"id": "brief", "kind": "source", "title": "Contract",
                                                        "text": "Use integer arithmetic."}]})
                self.assertEqual(row["status"], "prepared")
                self.assertEqual(row["bundle"]["agentic_build"]["sandbox"]["image"], "sha256:" + "a"*64)
                self.assertEqual(agent.calls, [])
                path.write_text("{}", encoding="utf-8")
                with patch("orchestrator.agentic_coding.Run", LocalRun):
                    runtime.approve(row["id"], row["digest"])
                    runtime.queue.join()
                    paused = runtime.store.get(row["id"])
                    self.assertEqual(paused["status"], "paused", paused.get("error"))
                    self.assertIn("AC-1", paused["result"]["output"]["plan"])
                    runtime.approve(row["id"], row["digest"], resume=True)
                    runtime.queue.join()
                done = runtime.store.get(row["id"])
                self.assertEqual(done["status"], "completed", done.get("error"))
                self.assertIn("reviewer", {m["role"] for m in done["result"]["metrics"]})
                output = done["result"]["output"]
                self.assertTrue(output["report"]["gates"]["acceptance"]["passed"])
                self.assertIn("src/calc.py", {f["path"] for f in output["artifact"]["files"]})
                saved = json.loads((root/"service"/"agentic-build"/row["id"]/"state.json").read_bytes())
                self.assertIn("Use integer arithmetic.", saved["prompt"])
                self.assertEqual(agent.calls.count("planner"), 1)
            finally:
                runtime.close()
