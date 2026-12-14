"""Host-only subject identity, coverage and vision checks for a general browser project."""
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from agentic_build_v2 import game_art_loop as art, quality, references
from agentic_build_v2.engine import WorkflowRun, WorkflowStopped
from agentic_build_v2.schemas import (
    PlanAndContract, PlannerDocQueries, QualityTargetRepair, QualityVerdict,
    ReferenceBrief, ReferenceReview, VisualSubject,
)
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

    def linked_plan(self):
        self.state.research_intent = PlannerDocQueries(references=[
            dict(title="Atlas", aspect="art"), dict(title="Atlas", aspect="gameplay"),
        ])
        self.state.planner_documentation["sources"] = [
            {"url": "https://example.org/guide", "title": "Atlas guide"},
            {"url": "https://example.org/info", "title": "Luna guide"},
        ]
        return PlanAndContract(
            goal="Example", stack_and_constraints="Browser", public_interface="web/index.html",
            acceptance_criteria=[dict(id="AC-1", description="Move", observable_check="Position")],
            quality_targets=[
                dict(reference_id="R1", title="Atlas map design", aspect="art", source_id="I1", standard="Grid"),
                dict(reference_id="R2", title="Controls", aspect="gameplay", source_id="D1",
                     standard="Drag to move", criterion="AC-1"),
                dict(reference_id="R3", title="Luna silhouette", aspect="art", source_id="I2", standard="Shape"),
            ],
        )

    def test_display_labels_do_not_change_links_or_bypass_validation(self):
        plan = self.linked_plan()
        self.assertEqual(quality.plan_errors(plan, self.state), [])
        for n, changes in [(0, dict(reference_id="R9")), (0, dict(source_id="I2")),
                           (0, dict(aspect="gameplay")), (1, dict(source_id="D2")),
                           (1, dict(criterion="AC-9")), (2, dict(reference_id="R1"))]:
            broken = plan.model_copy(deep=True)
            broken.quality_targets[n] = broken.quality_targets[n].model_copy(update=changes)
            self.assertTrue(quality.plan_errors(broken, self.state), changes)
        verdict = QualityVerdict(reference_id="R1", title="Framing", aspect="art",
                                 evidence="Opening frame shows a grid", verdict="matches")
        self.assertFalse(quality.assessment_errors(plan.quality_targets[:1], [verdict]))
        self.assertTrue(quality.assessment_errors(plan.quality_targets[:1], [verdict, verdict]))
        verdict.reference_id = "R3"
        self.assertTrue(quality.assessment_errors(plan.quality_targets[:1], [verdict]))
        plan.quality_targets.pop(1)
        self.assertTrue(quality.plan_errors(plan, self.state))

    def test_resume_relinks_only_targets_without_repeating_research(self):
        plan = self.linked_plan()
        repair = QualityTargetRepair(quality_targets=plan.quality_targets)
        plan.quality_targets = []
        self.state.status = "incomplete"
        self.state.next_step = "end"
        self.state.counters["plan"] = 1
        self.state.stop_reason = "Contract stubs failed validation: Missing art quality target"
        self.run.save()
        self.run.config.skip_plan_check = True
        self.run.config.approve_plan = True
        with patch.object(self.run, "_run_planner_research") as research, \
             patch.object(self.run.plugin, "validate_contract", return_value=[]), \
             patch.object(self.run, "_structured", side_effect=[plan, repair]) as model:
            result = self.run.execute()
        research.assert_not_called()
        self.assertEqual(result.status, "awaiting_approval", result.error)
        self.assertIn("reference_catalog", str(model.call_args_list[0]))
        self.assertEqual(result.counters["contract_retry"], 1)
        self.assertEqual(result.counters["plan"], 1)
        self.assertEqual(result.recovery_attempts, 0)
        self.assertEqual(len(result.quality_targets), 3)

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

    def test_failed_plan_with_incomplete_evidence_returns_to_research(self):
        self.state.art_research.pop()
        self.state.status = "failed"
        self.state.resume_at = "plan_contract"
        self.run.save()
        with patch.object(self.run, "_find_subject", return_value=None) as find:
            result = self.run.execute()
        find.assert_called_once()
        self.assertEqual(result.status, "incomplete")
        self.assertIn("Luna", result.stop_reason)
        self.assertEqual(result.counters["plan"], 0)

    def test_incomplete_research_can_resume_once_without_losing_evidence(self):
        self.state.art_research.pop(0)
        self.state.status = "incomplete"
        self.state.report = {"gates": {}}
        self.state.next_step = "end"
        self.run.save()
        with patch.object(self.run, "_find_subject", return_value=None) as find:
            for _ in range(2):
                result = self.run.execute()
                self.assertEqual(result.status, "incomplete")
                self.assertIn("Atlas", result.stop_reason)
            self.assertEqual(find.call_count, 1)
            self.assertEqual(result.art_research[0]["subject"], "Luna")
            self.assertEqual(result.counters["research_retry"], 1)
            self.assertEqual(result.recovery_attempts, 0)

    def test_research_retries_only_the_missing_subject_before_planning(self):
        self.state.research_intent = PlannerDocQueries(
            visual_queries=["Luna view", "Atlas view"], references=[
                dict(title="Atlas", aspect="art"), dict(title="Atlas", aspect="gameplay"),
                dict(title="Luna", aspect="gameplay"),
            ])
        self.state.reference_brief.exclude_gameplay = ["Atlas"]
        old = self.state.art_research.pop()
        with patch.object(self.run, "_find_subject", return_value=None) as find, self.assertRaises(WorkflowStopped):
            self.run.step_research(self.state)
        self.assertEqual(find.call_count, 1)
        self.assertEqual([r.aspect for r in self.state.research_intent.references], ["art", "gameplay"])
        terms = references.search_terms(self.state.reference_brief.subjects[1], self.state.research_intent)
        self.assertIn("Luna view", terms)
        self.assertNotIn("Atlas view", terms)
        with patch.object(self.run, "_find_subject", return_value=old):
            self.run.step_research(self.state)
        self.assertEqual(self.state.next_step, "plan_contract")
        self.assertFalse(self.state.planner_documentation["errors"])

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
