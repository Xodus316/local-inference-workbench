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

    def test_only_eligible_legacy_final_failures_offer_service_resume(self):
        row = {"status": "failed", "approved": True,
               "bundle": {"agentic_build_v2": {"sandbox": {"kind": "docker", "gate_network": "none"}}},
               "result": {"output": {"report": {"status": "incomplete", "gates": {"acceptance": {"passed": False}}}}}}
        self.assertTrue(Runtime.can_resume(row))
        row["result"]["output"]["report"]["recovery_attempts"] = 1
        self.assertFalse(Runtime.can_resume(row))
        self.assertFalse(Runtime.can_resume({**row, "bundle": {}, "result": {"output": "unrelated"}}))

    def test_service_rejects_local_and_networked_profiles(self):
        from orchestrator.agentic_coding import prepare, profile
        default = profile(AgenticCodingConfig())
        self.assertEqual((default.sandbox.kind, default.sandbox.image, default.sandbox.gate_network),
                         ("docker", "python:3.12-slim", "none"))
        request = SimpleNamespace(control_files=[], build_profile=None)
        runtime = SimpleNamespace(config=SimpleNamespace(build=None))
        for sandbox in ({"kind": "local", "allow_host_shell": True},
                        {"kind": "docker", "image": "test", "gate_network": "bridge"}):
            config = type(default).model_validate({**default.model_dump(), "sandbox": sandbox})
            with self.subTest(sandbox=sandbox), patch("orchestrator.agentic_coding.profile_for_build", return_value=config):
                with self.assertRaisesRegex(ValueError, "offline Docker"):
                    prepare(runtime, request)

    def test_default_general_coding_uses_v2_with_plan_approval_and_delivery(self):
        """Empty build.general_coding defaults to agentic-build-v2 and runs prepare -> approve -> resume -> deliver."""
        from agentic_build_v2.config import Commands, Config as V2Config, Limits, ModelProfile, PlannerResearchConfig, Sandbox, TwoModelRoles
        from agentic_build_v2.engine import WorkflowRun
        from agentic_build_v2.llm import ChatResponse, ScriptedLLMClient, ToolCall
        from agentic_build_v2.schemas import AcceptanceCriterion, FileEntry, PlanAndContract, PlanCheckResult, ReviewOutput, TestBatchOutput

        cfg_default = Config(build={"general_coding": {}})
        self.assertIsInstance(cfg_default.build.general_coding, AgenticCodingConfig)
        self.assertEqual(cfg_default.build.general_coding.policy, "agentic-build-v2")

        v2_profile = V2Config(
            models={
                "hyperqwen": ModelProfile(kind="scripted", model="qwen3.8-27b", context=98304, output_tokens=24576, thinking_token_budget=4096),
                "seal2": ModelProfile(kind="scripted", model="qwen4-35b-a3b-ud-iq4-xs", context=200000, output_tokens=32768, thinking_token_budget=16384),
            },
            roles=TwoModelRoles(verifier="hyperqwen", builder="seal2", phase3="seal2"),
            commands=Commands(
                build="{python} -m compileall -q src",
                dev_tests="{python} .agentic/tools/junit_unittest.py tests/dev .agentic/dev-junit.xml",
                acceptance="{python} .agentic/tools/junit_unittest.py tests/acceptance {junit}",
                acceptance_dir="tests/acceptance",
            ),
            sandbox=Sandbox(kind="docker", image="python:3.12-slim"),
            limits=Limits(review_rounds=1),
            planner_research=PlannerResearchConfig(enabled=False),
            approve_plan=True,
        )

        llm = ScriptedLLMClient(
            structured_handlers={
                "planner": lambda _: PlanAndContract(
                    goal="Add two integers.",
                    stack_and_constraints="Python stdlib.",
                    public_interface="src/adder.py exports add(a: int, b: int) -> int.",
                    acceptance_criteria=[AcceptanceCriterion(id="AC-1", description="Adds two ints", observable_check="add(2, 3) == 5")],
                    contract_files=[
                        FileEntry(path="src/__init__.py", content=""),
                        FileEntry(path="src/adder.py", content="def add(a: int, b: int) -> int:\n    raise NotImplementedError\n"),
                    ],
                ),
                "plan_checker": lambda _: PlanCheckResult(approved=True),
                "tester": lambda _: TestBatchOutput(
                    covered_criteria=["AC-1"],
                    files=[FileEntry(
                        path="tests/acceptance/test_adder.py",
                        content="import sys, unittest\nsys.path.insert(0, '.')\nfrom src.adder import add\nclass T(unittest.TestCase):\n    def test_ac1(self):\n        '''AC-1'''\n        self.assertEqual(add(2, 3), 5)\n",
                    )],
                ),
                "reviewer": lambda _: ReviewOutput(findings=[]),
            },
            tool_handlers={
                "implementer": lambda _m, turn: (
                    ChatResponse(tool_calls=[
                        ToolCall(id="1", name="write_file", arguments={"path": "src/adder.py", "content": "def add(a: int, b: int) -> int:\n    return a + b\n"}),
                        ToolCall(id="2", name="write_file", arguments={"path": "tests/dev/test_d.py", "content": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n"}),
                    ])
                    if turn == 0
                    else ChatResponse(tool_calls=[ToolCall(id="3", name="finish", arguments={"summary": "Implemented add."})])
                ),
            },
        )

        class ScriptedV2Run(WorkflowRun):
            def __init__(self, directory, frozen):
                from agentic_build_v2.runner import LocalRunner
                super().__init__(directory, frozen, llm=llm, runner=LocalRunner())

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            profile_path = root / "v2.config.json"
            profile_path.write_text(v2_profile.model_dump_json(indent=2), encoding="utf-8")
            cfg = Config(build={"general_coding": {"workflow_config": str(profile_path)}})
            runtime = Runtime(root / "service", cfg)
            try:
                with patch("orchestrator.agentic_coding.subprocess.run",
                           return_value=SimpleNamespace(stdout="sha256:" + "b"*64)):
                    row = runtime.prepare({"mode": "build", "prompt": "Build an adder"})
                self.assertEqual(row["bundle"]["agentic_build_v2"]["sandbox"]["image"], "sha256:" + "b"*64)
                self.assertEqual(row["status"], "prepared")
                self.assertIn("agentic_build_v2", row["bundle"])
                self.assertEqual(row["bundle"]["backend"]["name"], "agentic-build-v2")
                with patch("orchestrator.agentic_coding.WorkflowRun", ScriptedV2Run):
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
                self.assertIn("src/adder.py", {f["path"] for f in output["artifact"]["files"]})
            finally:
                runtime.close()

    def test_v2_general_cli_and_default_hq_seal2_lineup_binding(self):
        """general_cli prepares/validates v2 manifests and with_general_lineup defaults to HyperQwen -> Seal2 -> Seal2."""
        import hashlib
        from agentic_build.general_cli import main as general_cli_main
        from agentic_build_v2.config import load_config
        from agentic_build_v2.lineup_lease import with_general_lineup

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pin_path = root / "pin.json"
            pin_path.write_text(json.dumps({
                "models": {
                    "hyperqwen": {"backend": "hyperqwen", "model": "qwen3.8-27b", "context": 98304, "reasoning": "medium", "port": 18031, "package_sha256": "a" * 64, "pin": {}},
                    "seal2": {"backend": "seal2", "model": "qwen4-35b-a3b-ud-iq4-xs", "context": 200000, "reasoning": "high", "port": 19868, "package_sha256": "b" * 64, "pin": {}},
                    "hyperinkling": {"backend": "hyperinkling", "model": "inkling-2-mini", "context": 98304, "reasoning": "high", "port": 18133, "package_sha256": "c" * 64, "pin": {}},
                }
            }), encoding="utf-8")
            base = load_config(Path(__file__).resolve().parents[1] / "agentic_build_v2" / "examples" / "two-model-python.config.json")
            bound = with_general_lineup(base, pin_path)
            self.assertEqual((bound.roles.verifier, bound.roles.builder, bound.roles.phase3), ("hyperqwen", "seal2", "seal2"))
            self.assertEqual(bound.models["hyperqwen"].thinking_token_budget, 8192)

            req_path = root / "request.json"
            req_path.write_text(json.dumps({"mode": "build", "prompt": "Build a CLI"}), encoding="utf-8")
            wb_cfg = root / "wb.json"
            legacy = Path(__file__).resolve().parents[1] / "agentic_build_v2/examples/two-model-python.config.json"
            wb_cfg.write_text(json.dumps({"build": {"enabled": True, "general_coding": {
                "workflow_config": str(legacy)}}}), encoding="utf-8")
            run_dir = root / "run"
            self.assertEqual(general_cli_main(["prepare", "--data", str(run_dir), "--config", str(wb_cfg), "--request", str(req_path), "--pin", str(pin_path)]), 0)
            manifest_bytes = (run_dir / "agentic-manifest.json").read_bytes()
            manifest = json.loads(manifest_bytes)
            self.assertEqual(manifest["engine"], "agentic-build-v2")
            self.assertEqual(manifest["config"]["roles"]["verifier"], "hyperqwen")
            self.assertEqual(manifest["config"]["roles"]["builder"], "seal2")
            self.assertEqual(manifest["config"]["roles"]["phase3"], "seal2")
            sha = hashlib.sha256(manifest_bytes).hexdigest()
            self.assertEqual(general_cli_main(["validate", "--data", str(run_dir), "--manifest-sha256", sha]), 0)
