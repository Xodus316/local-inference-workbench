"""CPU checks for the prototype's optional General role mapping."""
from contextlib import closing, nullcontext
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

from agentic_build.config import load
from agentic_build.general_models import GeneralModels, thinking_budget, with_general_lineup


class GeneralRoutingTests(TestCase):
    def test_tool_free_reply_requires_a_completed_matching_native_receipt(self):
        from agentic_build.agents import SessionResult
        router = GeneralModels(self.config, self.root, mock.Mock())
        role = "tester"
        alias, profile = self.config.profile(role)
        router.lineup.models[alias]["package_sha256"] = "verified"
        self.bridge.directory = self.root
        self.bridge._forward = lambda *_: iter([b'data: {"choices":[{"index":0,"delta":{"content":"answer"}}]}\n\n',
                                                b'data: [DONE]\n\n'])
        task = SimpleNamespace(profile_name=alias, role=role, endpoint=SimpleNamespace(model_id=profile.model),
                               extra={}, transcript=self.root / "turn.jsonl", prompt="test prompt")
        for terminal in ["length", "stop"]:
            def client(_):
                receipt = dict(request_id="request", role=role, model=profile.model, stage="agentic_tester",
                               native_model_manifest_sha256="verified", status="completed", http_status=200,
                               done_event=True, finish_reason=terminal)
                list(self.bridge._forward(None, {}, receipt, 0))
                (self.root / "request.json").write_text(json.dumps(receipt))
                self.assertEqual(bool(task.extra["native_reply_ready"]()), terminal == "stop")
                return SessionResult(False, "client interrupted")
            result = router.run_reply(task, SimpleNamespace(run=client))
            self.assertEqual(result.ok, terminal == "stop")
        self.assertEqual(result.reply, "answer")
        self.assertFalse(task.extra)

    def test_reasoning_cap_is_scoped_to_the_session(self):
        calls = []
        def forward(handler, body, receipt, started):
            calls.append((dict(body), dict(receipt)))
            return "stream"

        bridge = SimpleNamespace(_forward=forward)
        with thinking_budget(bridge, 8192):
            self.assertEqual(bridge._forward(None, {}, {}, 0), "stream")
        self.assertEqual(calls, [({"thinking_token_budget": 8192}, {"agentic_thinking_token_budget": 8192})])
        self.assertIs(bridge._forward, forward)

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pin = self.root / "state" / "general-lineup-pin.json"
        self.pin.parent.mkdir()
        self.pin.write_bytes(b"{}")
        self.routes = {"planner": "qwen", "test_author": "qwen", "plan_checker": "gemma",
                       "implementer": "inkling", "repairer": "seal2", "reviewer": "seal2"}
        models = {name: {"model": name + "-id", "reasoning": effort, "context": context}
                  for name, effort, context in [("qwen", "medium", 98304), ("gemma", "medium", 65536),
                                                ("inkling", "high", 98304), ("seal2", "high", 200000)]}
        self.group = mock.MagicMock()
        self.group.acquire.return_value = {"model_manifest_sha256": "verified"}
        self.bridge = mock.Mock(endpoint="http://127.0.0.1:23456", api_key="test-only")
        self.bridge.turn_profile.side_effect = lambda *args: nullcontext()
        self.group.owners.return_value = {name: SimpleNamespace(model=arm["model"], bridge=self.bridge)
                                          for name, arm in models.items()}
        patch = mock.patch("agentic_build.general_models.load_lineup",
                           return_value=SimpleNamespace(routes=self.routes, models=models, group=self.group))
        patch.start()
        self.addCleanup(patch.stop)
        example = Path(__file__).resolve().parents[1] / "agentic_build/examples/snake.config.json"
        self.config = with_general_lineup(load(example), self.pin)

    def test_freeze_and_route_independent_tests_and_disputes(self):
        router = GeneralModels(self.config, self.root, mock.Mock())
        self.assertEqual(self.config.general_lineup.sha256, hashlib.sha256(b"{}").hexdigest())
        self.group.__enter__.assert_not_called()
        with closing(router):
            self.assertEqual(self.config.roles.game_artist, "seal2")
            for role, expected in [("tester", "test_author"), ("arbiter", "plan_checker"), ("repairer", "repairer"),
                                   ("game_artist", "reviewer")]:
                name, profile = self.config.profile(role)
                endpoint = router.ensure(name, role=role)
                self.assertEqual(self.group.acquire.call_args.args[0], expected)
                self.assertEqual(endpoint.model_id, profile.model)
                self.assertEqual(self.bridge.sample_effort, profile.reasoning_effort)
                self.assertEqual(endpoint.agent_base_url, "http://host.docker.internal:23456/v1")
        self.assertEqual(self.bridge.wait_cleanup.call_count, 4)
        self.group.__exit__.assert_called_once()

    def test_changed_pin_or_role_is_rejected_before_opening_a_lease(self):
        self.config.roles.tester = "seal2"
        with self.assertRaisesRegex(ValueError, "tester"):
            GeneralModels(self.config, self.root, mock.Mock())
        self.pin.write_bytes(b"{ }")
        with self.assertRaisesRegex(ValueError, "pin changed"):
            GeneralModels(self.config, self.root, mock.Mock())
        self.group.__enter__.assert_not_called()
