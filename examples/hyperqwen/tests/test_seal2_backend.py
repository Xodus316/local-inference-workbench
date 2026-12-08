import json
from pathlib import Path
import sys
import tempfile
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

sys.path[:0] = [str(Path(__file__).resolve().parents[3]), str(Path(__file__).resolve().parents[1])]
from general_lineup import POLICY, LEGACY_POLICY, ROUTES_BY_POLICY
from orchestrator.store import digest
import seal2_backend as seal2


class Seal2Tests(TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        first = "a-00001-of-00002.gguf"
        shards = [{"name": name, "size_bytes": 1, "sha256": "a"*64}
                  for name in (first, "a-00002-of-00002.gguf")]
        self.pin = {"model": seal2.MODEL, "context": seal2.CONTEXT, "counter_image": "sha256:"+"b"*64,
                    "model_manifest_sha256": digest({"files": shards}), "executable": str(self.root/"seppia.exe"),
                    "renderer": str(self.root/"count"), "drafter_directory": str(self.root/"drafter"),
                    "weights": [{**row, "path": str(self.root/row["name"])} for row in shards]}
        self.backend = seal2.Backend(self.root/"backend", self.pin, port=19868)

    def test_only_the_two_selected_routes_change(self):
        old = ROUTES_BY_POLICY[LEGACY_POLICY]
        current = ROUTES_BY_POLICY[POLICY]
        self.assertEqual({r for r in current if current[r] != old[r]}, {"repairer", "reviewer"})
        for role in ("repairer", "reviewer"):
            self.assertEqual((old[role], current[role]), ("qwen4-opt", "seal2"))

    def test_occupied_port_cannot_receive_a_request_or_be_stopped(self):
        with patch.object(self.backend, "verify_assets"), patch.object(seal2, "listening_pid", return_value=54321), \
                patch.object(seal2.subprocess, "Popen") as launch:
            with self.assertRaisesRegex(ValueError, "already has a listener"):
                self.backend.activate(Event(), float("inf"))
            launch.assert_not_called()
            self.assertIsNone(self.backend.deactivate()["pid"])

    def test_incomplete_stream_stops_owned_process_and_denies_handoff(self):
        proc = Mock(pid=99)
        proc.poll.return_value = None
        proc.wait.return_value = 1
        self.backend.launch = self.root
        self.backend.bridge.process = proc
        self.backend.bridge._unsettled = True
        with self.assertRaisesRegex(ValueError, "did not settle"):
            self.backend.deactivate()
        proc.terminate.assert_called_once_with()
        proc.wait.assert_called_once_with(60)
        receipt = json.loads((self.root/"release.json").read_bytes())
        self.assertEqual(receipt["pid"], 99)
        self.assertFalse(receipt["transport_drained"])

    def test_modified_shard_identity_is_rejected_before_lease_creation(self):
        self.pin["weights"][0]["sha256"] = "c"*64
        with self.assertRaisesRegex(ValueError, "shard manifest"):
            seal2.Backend(self.root/"other", self.pin, port=19868)

    def test_terminal_waits_for_the_matching_settled_native_counters(self):
        timing = {"prompt_tokens": 25, "generated_tokens": 8}
        stale = {"prompt_tokens": 22, "generated_tokens": 7}
        bridge = self.backend.bridge
        with patch.object(bridge, "get", side_effect=[
                {"queue": {"running": True, "waiting": 0}, "last_request": timing},
                {"queue": {"running": False, "waiting": 0}, "last_request": stale},
                {"queue": {"running": False, "waiting": 0}, "last_request": timing}]), \
                patch.object(seal2.time, "sleep") as wait:
            self.assertEqual(bridge.settled_timing({"prompt_tokens":25, "completion_tokens":8}), timing)
            self.assertEqual(wait.call_count, 2)
