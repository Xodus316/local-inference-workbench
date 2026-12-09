import base64
import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image
from pydantic import ValidationError

from agentic_build import game_review
from agentic_build.agents import ScriptedAgent
from agentic_build.game_evidence import BrowserReplay, VisualReference
from agentic_build.runner import CommandResult, LocalRunner
from agentic_build.workflow import Run
from orchestrator.agentic_coding import prompt_for, with_references
from orchestrator.schemas import Request
from test_agentic_build import SPEC, base_scripts, config, out, write


def png(color):
    buffer = BytesIO()
    Image.new("RGB", (90, 60), color).save(buffer, "PNG")
    return buffer.getvalue()


class GameEvidenceTests(unittest.TestCase):
    def test_artist_frames_use_original_pixel_hash_and_current_revision(self):
        from types import SimpleNamespace
        import hashlib
        with TemporaryDirectory() as directory:
            run = SimpleNamespace(dir=Path(directory))
            data = png("green")
            (run.dir / "combat.png").write_bytes(data)
            item = {"label":"Weapons exchange", "path":"combat.png", "sha256":hashlib.sha256(data).hexdigest()}
            state = {"next":"game_revision","visual_evidence":{"first-pass":{"images":[item]}}}
            self.assertEqual(game_review.artist_frames(run,state),[("first-pass — Weapons exchange",data)])
            (run.dir / "combat.png").write_bytes(png("red"))
            with self.assertRaisesRegex(ValueError,"changed after capture"):
                game_review.artist_frames(run,state)

    def test_build_request_freezes_reference_pixels_outside_text_prompt(self):
        payload = {"label": "Camera", "png_base64": base64.b64encode(png("navy")).decode()}
        request = Request(prompt="Build a game", mode="build", visual_references=[payload])
        frozen = with_references(config(), request)
        self.assertEqual(frozen.visual_references[0].model_dump(), payload)
        self.assertEqual(prompt_for(request.model_dump()), "Build a game")
        with self.assertRaises(ValidationError):
            Request(prompt="Write a summary", mode="fast", visual_references=[payload])

    def test_review_reads_pixels_at_each_checkpoint_and_only_revises_once(self):
        shots = [{"label": s, "actions": [{"kind": "wait", "ms": 50}]} for s in ("Start", "Action", "Impact")]
        replay = {"entry": "web/index.html", "shots": shots}
        svg = '<svg xmlns="http://www.w3.org/2000/svg"><rect width="5" height="5"/></svg>'
        calls, artist_prompts = [], []
        def plan(task):
            self.assertIn("Reference colours", task.prompt)
            write(task, "SPEC.md", SPEC + "\n  ```svg\n" + svg + "\n  ```\n")

        def paint(task):
            artist_prompts.append(task.prompt)
            write(task, "assets/ship.txt", str(len(artist_prompts)))

        def check_plan(task):
            entry = replay["entry"] if task.title.startswith("Correct gameplay") else "web/initial.html"
            out(task, "plan_check.json", {"approved": True, "is_game": True, "browser_replay": {**replay, "entry": entry}})

        class Runner(LocalRunner):
            def run(self, command, cwd, timeout):
                if command != "node .agentic/in/game_capture.cjs":
                    return super().run(command, cwd, timeout)
                request = json.loads((cwd/".agentic/in/replay.json").read_bytes())
                if request.get("measure"):
                    fps = 4 if (cwd/"assets/ship.txt").exists() else 60
                    (cwd/".agentic/out/pacing.json").write_text(json.dumps(
                        {"fps": fps, "frames": fps*4, "elapsed_ms": 4000, "p95_frame_ms": 1000/fps}))
                elif "mockup" in request:
                    (cwd/".agentic/out/plan.png").write_bytes(png("white"))
                else:
                    if json.loads((cwd/".agentic/in/replay.json").read_bytes())["entry"] != replay["entry"]:
                        return CommandResult(command, 1, "Replay input failed: missing entry")
                    art = cwd/"assets/ship.txt"
                    if art.exists() and art.read_text() == "1":
                        return CommandResult(command, 1, "Replay input failed: first pass removed the helm control")
                    for n in range(1, 4):
                        (cwd/f".agentic/out/frame-{n}.png").write_bytes(png((0, n, 90)))
                    for n in range(1, 7):
                        (cwd/f".agentic/out/motion-{n}.png").write_bytes(png((0, 10*n, 90)))
                    (cwd/".agentic/out/art-usage.json").write_text("{}")
                return CommandResult(command, 0, "")

        interrupted = False
        def vision(url, **kwargs):
            nonlocal interrupted
            if url.endswith("/tags"):
                return {"models": [{"name": "vision-test"}]}
            if url.endswith("/show"):
                return {"capabilities": ["vision"]}
            message = kwargs["body"]["messages"][0]
            with Image.open(BytesIO(base64.b64decode(message["images"][0]))) as sheet:
                self.assertEqual(sheet.format, "JPEG")
            if "Compare matching scenes" in message["content"] and not interrupted:
                interrupted = True
                raise ConnectionError("simulated visual reviewer outage")
            calls.append(message["content"])
            notes = ["Reference colours", "Improve hulls", "Reduce beam glare", "Beam now readable"][len(calls)-1]
            return {"message": {"content": notes}, "done": True, "eval_count": 4, "eval_duration": 1_000_000_000}

        with TemporaryDirectory() as tmp, patch.object(game_review, "_http_json", side_effect=vision):
            cfg = config(approve_plan=True)
            cfg.visual_references = [VisualReference(label="Ship view", png_base64=base64.b64encode(png("blue")).decode())]
            script = ScriptedAgent(base_scripts(planner=plan, game_artist=paint, plan_checker=check_plan))
            run = Run.create(Path(tmp)/"run", cfg, "Build a game", agent=script, runner=Runner())
            state = run.execute()
            self.assertEqual(state["status"], "awaiting_approval", state["error"])
            self.assertTrue((run.dir/state["planning_images"][0]["path"]).is_file())
            run.approve_plan()
            interrupted_state = run.execute()
            self.assertEqual(interrupted_state["resume_at"], "game_feedback", interrupted_state["error"])
            resumed = Run(run.dir, cfg, agent=script, runner=Runner()).execute()
            self.assertEqual(resumed["status"], "completed", resumed["error"])
            self.assertEqual(len(artist_prompts), 2)
            self.assertIn("Improve hulls", artist_prompts[0])
            self.assertIn("Reduce beam glare", artist_prompts[1])
            self.assertIn("first pass removed the helm control", artist_prompts[1])
            self.assertEqual(script.calls[-2:], ["tester", "reviewer"])
            self.assertTrue(resumed["replay_corrected"])
            self.assertEqual(script.calls.count("plan_checker"), 2)
            report = resumed["report"]
            self.assertIn("restored", report["game_visuals"]["status"])
            self.assertEqual(report["visual_review_status"], "compared")
            self.assertEqual(report["visual_evidence"]["revised"]["review"]["notes"], "Beam now readable")
            self.assertEqual(report["visual_evidence"]["revised"]["review"]["tokens_per_second"], 4.0)
            self.assertEqual(len(report["visual_evidence"]["revised"]["pacing"]["samples"]), 2)
            self.assertEqual(report["frame_rate_fallback"]["phase"], "first-pass")
            self.assertFalse((run.workspace.path/"assets/ship.txt").exists())
            self.assertTrue((run.dir/report["visual_evidence"]["revised"]["images"][-1]["animation"]).is_file())

    def test_invalid_reference_and_replay_are_rejected(self):
        with self.assertRaises(ValidationError):
            VisualReference(label="Bad", png_base64=base64.b64encode(b"not a PNG").decode())
        with self.assertRaises(ValidationError):
            BrowserReplay(entry="../outside.html", shots=[{"label": "s"}]*3)
