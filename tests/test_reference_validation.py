"""Host-only subject identity, coverage and vision checks for a general browser project."""
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from agentic_build_v2 import game_art_loop as art, references
from agentic_build_v2.engine import WorkflowRun, WorkflowStopped
from agentic_build_v2.schemas import ReferenceBrief, ReferenceReview, VisualSubject
from test_agentic_build_v2 import _make_config


def png(color):
    buffer = io.BytesIO()
    Image.new("RGB", (320, 160), color).save(buffer, format="PNG")
    return buffer.getvalue()


class TestReferenceValidation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "run"
        self.run = WorkflowRun.create(self.root, _make_config(plugin="browser"), "Show Atlas and Luna")
        self.state = self.run.state
        self.state.planner_documentation = {"references": [], "errors": []}
        self.state.reference_brief = ReferenceBrief(subjects=[
            VisualSubject(name=name, query=name, alternate=name + " diagram") for name in ("Atlas", "Luna")
        ])
        for name, color in (("Atlas", "gold"), ("Luna", "red")):
            rec = art.retain_png(self.root, "research", name + ".png", name, png(color))
            rec.update(subject=name, source="https://example.org/" + name)
            self.state.art_research.append(rec)

    def test_search_ignores_misleading_query_and_repeated_pixels(self):
        self.assertTrue(references.identity_match("D'Arc", "D-Arc Model"))
        rows = [
            ("Other", "https://example.org/b.png?q=Luna", "https://example.org/catalog"),
            ("Luna", "https://example.org/one.png", ""),
            ("Luna", "https://example.org/two.png", ""),
        ]
        audit = []
        with patch.object(art, "_search_exa_reference_images", return_value=rows), \
             patch.object(art, "_download_image_as_png", side_effect=[png("red"), png("blue")]) as get:
            records = art.research_visual_references(self.root, ["Luna photo"], subject="Luna",
                                                      excluded={self.state.art_research[1]["sha256"]}, audit=audit)
        self.assertEqual(records[0]["source"], rows[-1][1])
        self.assertEqual(get.call_count, 2)
        self.assertEqual(audit[0]["verdict"], "unconfirmed identity")

    def test_incomplete_coverage_blocks_artist(self):
        self.state.art_research.pop()
        with patch.object(self.run, "_tool_session") as artist, self.assertRaisesRegex(WorkflowStopped, "Luna"):
            self.run.step_scene_assets(self.state)
        artist.assert_not_called()

    def test_replaces_only_wrong_subject_and_rechecks_hash(self):
        keep = self.state.art_research[0].copy()
        answer = lambda i, v: dict(image_id=i, verdict=v, evidence="Distinctive design")
        with patch.object(self.run, "_structured", side_effect=[
            ReferenceReview(decisions=[answer("I1", "verified"), answer("I2", "wrong")]),
            ReferenceReview(decisions=[answer("I2", "verified")]),
        ]) as review, patch.object(art, "_search_exa_reference_images",
                                  return_value=[("Luna", "https://example.org/new.png", "")]) as search, \
                patch.object(art, "_download_image_as_png", return_value=png("blue")):
            self.run._validate_references(self.state)
            self.run._validate_references(self.state)
        self.assertEqual(review.call_count, 2)
        self.assertEqual(search.call_count, 1)
        self.assertEqual(self.state.art_research[0]["sha256"], keep["sha256"])
        self.assertEqual(self.state.planner_documentation["visual_references"][1]["source"],
                         "https://example.org/new.png")
        (self.root / keep["path"]).write_bytes(png("white"))
        with self.assertRaisesRegex(ValueError, "changed"):
            self.run._validate_references(self.state)

    def test_missing_or_duplicate_review_blocks_asset_turn(self):
        yes = dict(image_id="I1", verdict="verified", evidence="The shape matches")
        with patch.object(self.run, "_structured", return_value=ReferenceReview(decisions=[yes, yes])), \
             patch.object(self.run, "_find_subject", return_value=None), \
             self.assertRaisesRegex(WorkflowStopped, "Unverified"):
            self.run.step_scene_assets(self.state)
        self.assertEqual([r["verdict"] for r in self.state.reference_checks], ["uncertain"] * 2)
