"""Checks for the shared browser design and asset gates, independent of any particular game."""
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from agentic_build_v2 import game_art_loop as art, prompts, quality
from agentic_build_v2.engine import WorkflowRun, WorkflowStopped
from agentic_build_v2.schemas import (
    AcceptanceCriterion, GraphicsReview, LayoutReview, MockupDraft, PlanAndContract, PlanCheckResult,
)
from test_agentic_build_v2 import _make_config, passing_visual_review


SKETCH = '<svg viewBox="0 0 800 600"><rect width="300" height="200" fill="orange"/></svg>'


class TestVisualContract(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.run = WorkflowRun.create(self.root / "run", _make_config(plugin="browser"), "A garden puzzle")
        self.state = self.run.state
        self.state.visual_quality_required = True

    def sketch(self):
        image = io.BytesIO()
        Image.new("RGB", (320, 200), "navy").save(image, format="PNG")
        return art.retain_png(self.run.dir, "planning", "plan.png", "Layout", image.getvalue())

    def test_no_assets_after_missing_or_malformed_mockup(self):
        with patch.object(self.run, "_structured", return_value=MockupDraft(svg="<svg xmlns=")) as draft, \
             patch.object(self.run, "_tool_session") as artist, self.assertRaisesRegex(WorkflowStopped, "SVG"):
            self.run.step_scene_assets(self.state)
        self.assertEqual(draft.call_count, 2)
        artist.assert_not_called()
        self.assertFalse(self.state.counters.get("scene"))

    def test_layout_failure_requests_redraft_before_asset_creation(self):
        self.state.planning_mockup_image = self.sketch()
        failed = passing_visual_review(LayoutReview)
        failed.relative_scale.passed = False
        failed.relative_scale.evidence = "No room for the main interaction"
        with patch.object(self.run, "_structured", side_effect=[
            failed, MockupDraft(svg=SKETCH), passing_visual_review(LayoutReview)
        ]) as structured, patch.object(art, "capture_mockup", return_value=self.sketch()):
            self.run._approve_mockup(self.state, [])
            self.run._approve_mockup(self.state, [])
        self.assertEqual(structured.call_count, 3)
        self.assertIn("No room", str(structured.call_args_list[1]))
        self.assertTrue(self.state.mockup_review["passed"])
        (self.run.dir / self.state.planning_mockup_image["path"]).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.run._approve_mockup(self.state, [])

    def test_graphics_failures_cannot_be_offset_by_other_checks(self):
        for field in GraphicsReview.model_fields:
            review = passing_visual_review()
            getattr(review, field).passed = False
            self.assertIn(field.replace("_", " "), quality.visual_check_errors(review)[0])
        self.assertTrue(quality.visual_check_errors(None))

    def test_rendering_choices_follow_request_and_environment(self):
        plan = PlanAndContract(
            goal="Interactive map", stack_and_constraints="No external game engines or frameworks.",
            public_interface="main", non_goals=["No camera panning, zooming or scrolling"],
            acceptance_criteria=[AcceptanceCriterion(id="AC-1", description="Open", observable_check="Visible")],
        )
        self.assertEqual(len(quality.rendering_errors(plan, "Show a map", "", False)), 2)
        self.assertFalse(quality.rendering_errors(plan, "No camera panning", "No external game engines", False))
        self.assertFalse(quality.rendering_errors(plan, "Build a fixed camera view with vanilla JS", "", False))
        plan.non_goals = []
        plan.stack_and_constraints = "All assets are procedurally drawn (canvas paths and gradients)."
        self.assertTrue(quality.rendering_errors(plan, "", "", True))
        self.assertFalse(quality.rendering_errors(plan, "", "", False))
        _, message = prompts.scene_prompts(self.run.config, self.state.prompt, [], [], False)
        self.assertTrue(message.startswith(self.state.prompt))

    def test_failed_perspective_blocks_asset_production(self):
        self.state.planning_mockup_image = self.sketch()
        rejected = passing_visual_review(LayoutReview)
        rejected.perspective.passed = False
        rejected.perspective.evidence = "Actors are flat while the ground plane is in perspective"
        with patch.object(self.run, "_structured", side_effect=[rejected, MockupDraft(svg=SKETCH), rejected]), \
             patch.object(art, "capture_mockup", return_value=self.sketch()), \
             patch.object(self.run, "_tool_session") as artist, self.assertRaisesRegex(WorkflowStopped, "perspective"):
            self.run.step_scene_assets(self.state)
        artist.assert_not_called()
        self.assertFalse(self.state.mockup_review["passed"])

    def test_checker_blocks_contextual_restrictions_even_on_a_revision(self):
        (self.run.workspace.path / "SPEC.md").write_text("Design")
        self.state.plan_checked_once = True
        self.state.counters["plan"] = 1
        check = PlanCheckResult(approved=True, unsupported_rendering_constraints=["Invented map extent"])
        with patch.object(self.run, "_structured", return_value=check):
            self.run.step_plan_check(self.state)
        self.assertEqual(self.state.next_step, "plan_contract")
        self.assertEqual(self.state.active_plan_blockers[0]["problem"], "Invented map extent")

    def test_preserves_replay_inputs_written_with_type(self):
        (self.root / "index.html").touch()
        raw = {"entry": "index.html", "shots": [
            {"label": "Action", "actions": [{"type": "right", "x": 123, "y": 45}]}
        ] * 3}
        self.assertEqual(art.normalize_replay(raw, self.root)["shots"][0]["actions"],
                         [{"kind": "right", "x": 123, "y": 45}])

    @unittest.skipUnless(os.getenv("GAME_ART_TEST_IMAGE"), "requires a Docker browser game image")
    def test_real_mockup_and_dom_scene_exclude_overlay_and_sidebar(self):
        from agentic_build_v2.config import Sandbox
        from agentic_build_v2.runner import DockerRunner
        runner = DockerRunner(Sandbox(kind="docker", image=os.environ["GAME_ART_TEST_IMAGE"]))
        with tempfile.TemporaryDirectory(dir=os.getenv("GAME_ART_TEST_TEMP")) as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            web = workspace / "web"
            web.mkdir(parents=True)
            for name in ("sprite", "panel", "hud"):
                Image.new("RGB", (60, 50), "navy").save(web / f"{name}.png")
            (web / "index.html").write_text("""
                <main data-scene-root style="width:800px;height:600px">
                <img src="sprite.png"><div data-scene-ui><img src="hud.png"></div>
                <aside><img src="panel.png"></aside></main>""")
            (workspace / "game-art.json").write_text(json.dumps({
                "assets": {k: f"web/{k}.png" for k in ["sprite", "panel", "hud"]}}))
            self.assertFalse(art.capture_mockup(root, workspace, runner, '<svg xmlns="http://www.w3.org/2000/svg"/>'))
            self.assertTrue(art.capture_mockup(root, workspace, runner, art.extract_svg_mockup("", SKETCH)))
            rec = art.capture_gameplay(root, workspace, runner, "scene-1", art.default_browser_replay(workspace))
            assets = rec["art"]["assets"]
            self.assertTrue(assets["sprite"]["scene_frames"])
            for name in ["panel", "hud"]:
                self.assertTrue(assets[name]["visible_frames"])
                self.assertFalse(assets[name]["scene_frames"])
