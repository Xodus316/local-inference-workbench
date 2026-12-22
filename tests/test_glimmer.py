import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from io import BytesIO
import unittest
from unittest.mock import patch

from agentic_build_v2 import glimmer
from agentic_build_v2.__main__ import main
from agentic_build_v2.config import load_config
from agentic_build_v2.lineup_lease import bind_for_start, GeneralLineupLease
from agentic_build_v2.llm import _base_request_body
from orchestrator.agentic_coding import profile
from orchestrator.general_coding import AgenticCodingConfig


ROLES = ("planner", "plan_checker", "tester", "implementer", "repairer",
         "arbiter", "reviewer", "fixer", "game_artist", "visual_critic")


class GlimmerTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pin = self.root / "lineup.json"
        self.arm = glimmer.make_arm(self.root, self.root)
        self.models = {"glimmer": self.arm, "seal2": {
            "backend": "seal2", "model": "qwen4-35b-a3b-ud-iq4-xs", "context": 200000,
            "port": 19868, "reasoning": "high", "package_sha256": "a" * 64, "pin": {}}}
        self.pin.write_text(json.dumps({"models": self.models}))
        local = patch.object(glimmer, "DEFAULT_PIN", self.pin)
        local.start()
        self.addCleanup(local.stop)

    def test_default_workbench_and_browser(self):
        for path in [None, str(glimmer.EXAMPLES / "glimmer-browser.config.json")]:
            cfg = profile(AgenticCodingConfig(workflow_config=path))
            self.assertEqual(set(cfg.models), {"glimmer"})
            self.assertEqual({cfg.roles.model_for(role) for role in ROLES}, {"glimmer"})
            self.assertEqual(cfg.general_lineup_pin, str(self.pin.resolve()))
            self.assertEqual(cfg.sandbox.kind, "docker")
            self.assertEqual(cfg.sandbox.gate_network, "none")
            p = cfg.models["glimmer"]
            self.assertEqual(p.context, 200000)
            body = _base_request_body(p.model, p, [])
            self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": True, "reasoning_effort": "xhigh"})
            self.assertEqual(body["top_k"], 64)
            self.assertNotIn("reasoning_effort", body)

    def test_reviewer_is_the_only_override(self):
        cfg = profile(AgenticCodingConfig(independent_review=True))
        for role in ROLES:
            self.assertEqual(cfg.roles.model_for(role), "seal2" if role == "reviewer" else "glimmer")
        self.assertEqual(cfg.models["seal2"].reasoning_effort, "high")
        with self.assertRaises(ValueError):
            profile(AgenticCodingConfig(independent_review=True, resident_glimmer=True))
        self.pin.write_text(json.dumps({"models": {"glimmer": self.arm}}))
        with self.assertRaisesRegex(ValueError, "Missing seal2"):
            profile(AgenticCodingConfig(independent_review=True))

    def test_cli_uses_default_and_saves_review_selection(self):
        with patch("agentic_build_v2.__main__.WorkflowRun.create") as create:
            create.return_value.execute.return_value = SimpleNamespace(
                status="completed", tier="standard", elapsed_seconds=1, gpu_swaps=1, stop_reason=None)
            self.assertEqual(main(["start", "--run", str(self.root / "job"), "--prompt", "code",
                                   "--independent-review"]), 0)
            self.assertEqual(create.call_args.args[1].roles.reviewer, "seal2")
            self.assertEqual(create.call_args.args[1].roles.builder, "glimmer")

    def test_resident_does_not_acquire_an_owner_or_persist_a_key(self):
        cfg = profile(AgenticCodingConfig(resident_glimmer=True))
        self.assertIsNone(cfg.general_lineup_pin)
        self.assertEqual(cfg.models["glimmer"].api_key_env, "GLIMMER_API_KEY")
        self.assertEqual(set(cfg.models), {"glimmer"})
        with self.assertRaises(ValueError):
            bind_for_start(cfg, self.pin, resident=True)

    def test_old_pin_cannot_redirect_glimmer(self):
        self.pin.write_text(json.dumps({"models": {"seal2": self.models["seal2"]}}))
        with self.assertRaisesRegex(ValueError, "Missing glimmer"):
            profile(AgenticCodingConfig())
        legacy = load_config(glimmer.EXAMPLES / "two-model-python.config.json")
        self.assertEqual(bind_for_start(legacy).roles.verifier, "hyperqwen")

    def test_managed_lease_owns_one_server_across_roles(self):
        cfg = profile(AgenticCodingConfig())
        lease = GeneralLineupLease(cfg, self.root, self.pin, lambda *a: None)
        state = SimpleNamespace(next_step="plan", gpu_swaps=0)
        with patch.object(glimmer.GlimmerOwner, "activate", return_value=self.arm["pin"]) as activate:
            try:
                for role in ROLES:
                    ep = lease.acquire(cfg.roles.model_for(role), state)
                    self.assertEqual(ep.base_url, "http://127.0.0.1:19876/v1")
                    self.assertTrue(ep.api_key)
                    self.assertNotIn(ep.api_key, cfg.model_dump_json())
                    self.assertTrue(lease.has_vision(ep.model_name))
                activate.assert_called_once()
                self.assertEqual(state.gpu_swaps, 0)
            finally:
                lease.close()

    def test_mismatched_files_never_launch(self):
        owner = glimmer.GlimmerOwner(self.root, self.arm["pin"])
        first = next(iter(glimmer.FILES["binaries"]))
        (self.root / first).write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "verification failed"):
            owner.verify_files()
        self.assertFalse(owner.verified)
        self.assertIn("--mmproj", owner.command())
        self.assertIn("draft-dflash", owner.command())
        self.assertEqual(owner.command()[2], "127.0.0.1")

    def test_release_and_avx2_installations_have_distinct_identities(self):
        release = glimmer.make_arm(self.root, self.root, release_cpu=True)
        self.assertNotEqual(release["package_sha256"], self.arm["package_sha256"])
        self.assertEqual(release["pin"]["model_manifest_sha256"], glimmer.RELEASE_DIGEST)
        self.assertEqual(glimmer.FILES["weights"], glimmer.RELEASE_FILES["weights"])

    def test_image_challenge_is_inline_and_has_reasoning_headroom(self):
        from agentic_build.artist_vision import read_codes
        owner = glimmer.GlimmerOwner(self.root, self.arm["pin"])
        owner.artist_frames = [("card", b"frame")]
        data = b'data: {"choices":[{"delta":{"content":"12345"}}]}\n\ndata: [DONE]\n'
        with patch("agentic_build.artist_vision.urlopen", return_value=BytesIO(data)) as send:
            self.assertEqual(read_codes(owner, 10), ["12345"])
            body = json.loads(send.call_args.args[0].data)
            self.assertEqual(body["max_tokens"], 2048)
            self.assertEqual(body["messages"][0]["content"][1]["image_url"]["url"],
                             "data:image/png;base64,ZnJhbWU=")

    def test_failed_readiness_stops_only_the_launched_child(self):
        import threading
        from unittest.mock import Mock
        process = Mock()
        process.poll.return_value = None
        owner = glimmer.GlimmerOwner(self.root, self.arm["pin"])
        owner.verified = True
        with patch("agentic_build_v2.glimmer.socket.socket"), \
                patch("agentic_build_v2.glimmer.subprocess.CREATE_NO_WINDOW", 0, create=True), \
                patch("agentic_build_v2.glimmer.subprocess.Popen", return_value=process), \
                patch("agentic_build_v2.glimmer.urlopen", return_value=BytesIO(b'{"data":[]}')):
            with self.assertRaisesRegex(RuntimeError, "Unexpected Windows Turbo model"):
                owner.activate(threading.Event(), float("inf"))
        process.terminate.assert_called_once()
        process.wait.assert_called_once()
        self.assertIsNone(owner.process)
