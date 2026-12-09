from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from agentic_build import artist_vision, game_art, game_fit, game_review
from agentic_build.agents import ScriptedAgent
from agentic_build.runner import CommandResult, LocalRunner
from agentic_build.tools.game_surface import profile, patch as surface_patch
from agentic_build.workflow import Run
from test_agentic_build import base_scripts, config, out, SPEC, write


def arch(width):
    image = Image.new("L", (64, 64))
    draw = ImageDraw.Draw(image)
    draw.rectangle((4, 4, 59, 59), fill=255)
    draw.rectangle((32-width//2, 19, 31+width//2, 59), fill=0)
    data = BytesIO()
    image.save(data, "PNG")
    return data.getvalue()


class RefinementTests(unittest.TestCase):
    def test_vision_retries_with_new_codes_and_restores_original_frames(self):
        bridge = Mock(artist_frames=(), sample_effort="high")
        frames = [("front", arch(8)), ("back", arch(16))]
        with patch.object(artist_vision.secrets, "randbelow", side_effect=[1, 2, 3, 4]), \
             patch.object(artist_vision, "read_codes", side_effect=[["10002", "10001"], ["10003", "10004"]]):
            result = artist_vision.verify(bridge, frames, 10)
        self.assertTrue(result["passed"])
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(bridge.artist_frames, ())
        self.assertEqual(bridge.sample_effort, "high")
        with patch.object(artist_vision, "read_codes", return_value=[]):
            self.assertFalse(artist_vision.verify(bridge, frames, 10)["passed"])

    def test_shape_measurements_preserve_holes_and_aspect(self):
        self.assertEqual(game_fit.compare(arch(16), arch(16))["iou"], 1)
        self.assertLess(game_fit.compare(arch(16), arch(32))["iou"], .9)
        wide = BytesIO()
        Image.open(BytesIO(arch(16))).resize((128, 64)).save(wide, "PNG")
        self.assertLess(game_fit.compare(arch(16), wide.getvalue())["iou"], .6)

    def test_curved_patch_uses_project_coordinates_and_can_be_mirrored(self):
        curve = profile([(0, 0), (1, 2), (2, 1)])
        self.assertEqual(curve(1), (2,))
        vertices, faces = surface_patch(lambda u, v: (u, v, curve(u)[0]),
                                        [(0, 0, .5), (2, .1, .7)], rows=2, columns=2, reverse=True)
        self.assertEqual(vertices[4][2], 2)
        self.assertEqual(faces[0], (1, 4, 3, 0))
        with self.assertRaises(ValueError):
            profile([(1, 1), (1, 2)])

    def test_arched_gate_recovers_mid_review_and_retains_best_shape_and_finish(self):
        class Runner(LocalRunner):
            def run(self, command, cwd, timeout):
                if command not in ("capture", "node .agentic/in/game_capture.cjs"):
                    return super().run(command, cwd, timeout)
                target = cwd/".agentic/out"
                for name in ("plan.png", "frame-1.png", "frame-2.png", "frame-3.png"):
                    (target/name).write_bytes(arch(20))
                asset = cwd/"gate.png"
                usage = {"gate.png": {"sha256": game_art.digest(asset), "drawn": True}} if asset.exists() else {}
                (target/"art-usage.json").write_text(json.dumps(usage))
                return CommandResult(command, 0, "")

        shapes = iter([4, 14, 8])
        colors = iter(["green", "red"])
        def artist(task):
            root = task.workspace
            self.assertTrue((root/".agentic/in/game_surface.py").is_file())
            if task.title.startswith("Revise"):
                self.assertEqual((root/"gate.obj").read_text(), "14")
                color = next(colors)
            else:
                width = next(shapes)
                if width == 8:
                    self.assertIn("internal gap pixels", task.prompt)
                (root/"gate.obj").write_text(str(width))
                (root/"target.png").write_bytes(arch(24))
                (root/"actual.png").write_bytes(arch(width))
                color = (width, 0, 0)
            Image.new("RGB", (32, 32), color).save(root/"gate.png")
            write(task, "game-art.json", json.dumps({
                "assets": {"gate": "gate.png"}, "geometry": {"gate": "gate.obj"},
                "studies": [{"label": "elevation", "path": "actual.png",
                             "reference_mask": "target.png", "render_mask": "actual.png"}]}))

        interrupted = False
        def review(run, phase, groups, question):
            nonlocal interrupted
            if phase == "shape-refined-2" and not interrupted:
                interrupted = True
                raise ConnectionError("Interrupted during comparison")
            notes = {"first-pass": "SHAPE: READY", "shape-refined": "KEEP: REFINED\nSHAPE: REFINE",
                     "shape-refined-2": "KEEP: REFINED\nSHAPE: READY",
                     "revised": "KEEP: CANDIDATE\nFINISH: REFINE",
                     "revised-2": "KEEP: PRIOR\nFINISH: READY"}.get(phase, "Use the target")
            return {"notes": notes, "sheet": "sample.jpg", "model": "test"}

        with TemporaryDirectory() as tmp, patch.object(game_review, "critique", side_effect=review):
            cfg = config(game_shape_rounds=2)
            cfg.commands.capture_game = "capture"
            cfg.game_artist_web_research = False
            script = ScriptedAgent(base_scripts(
                planner=lambda t: write(t, "SPEC.md", SPEC+'\n```svg\n<svg width="20" height="20"/>\n```'),
                plan_checker=lambda t: out(t, "plan_check.json", {"approved": True, "is_game": True,
                                                                 "modeled_game_assets": True}),
                game_artist=artist))
            run = Run.create(Path(tmp)/"run", cfg, "Make a castle gate", agent=script, runner=Runner())
            result = run.execute()
            self.assertEqual(result["resume_at"], "game_shape_review", result.get("error"))
            result = Run(run.dir, cfg, agent=script, runner=Runner()).execute()
            self.assertEqual(result["status"], "completed", result.get("error") or result.get("stop_reason"))
            self.assertEqual(result["shape_phase"], "shape-refined")
            self.assertEqual(result["shape_outcome"], "limit reached")
            self.assertEqual(result["selected_art_phase"], "revised")
            self.assertEqual(script.calls.count("game_artist"), 5)
            with Image.open(run.workspace.path/"gate.png") as asset:
                self.assertEqual(asset.getpixel((0, 0)), (0, 128, 0))
