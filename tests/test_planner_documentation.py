import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from orchestrator import planner_documentation as docs
from orchestrator.store import Store
from orchestrator.whole_project import WholeProjectBuildRun


class PlannerDocumentationTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(Path(directory))
        self.addCleanup(self.store.close)
        self.run_id = str(uuid4())
        self.flow = Mock(state={"run_id": self.run_id}, evidence={}, source_bytes=1000,
                         bundle={"whole_project_workers":{"planner":{"documentation_lookup":docs.POLICY}}})
        self.flow.runtime.store = self.store
        self.fetch = self.enterContext(patch.object(docs.ExaResearch, "_fetch"))

    def plan(self, queries):
        self.flow.ask.side_effect = [{"queries":queries}, {"goal":"local demo"}]
        WholeProjectBuildRun._author_plan(self.flow)
        choose, plan = self.flow.ask.call_args_list[-2:]
        self.assertEqual(choose.args[:3], (docs.QUERY_STAGE,"planner",docs.PlannerQueries))
        self.assertEqual(plan.args[:2], ("build_plan","planner"))
        report = plan.kwargs["planner_documentation"]
        self.assertEqual(report, json.loads(self.store.artifact(self.run_id,"planner_documentation","raw").read_bytes()))
        return report

    def test_empty_decision_sends_nothing(self):
        self.assertEqual(self.plan([])["status"], "skipped")
        self.fetch.assert_not_called()

    def test_excerpts_reach_planner_and_replay_reuses_receipt(self):
        source = "Title: Official docs\nURL: https://docs.python.org/3/library/pathlib.html\nPublished: N/A\nAuthor: N/A\nHighlights:\nPath.walk was added in 3.12."
        self.fetch.return_value = {"retrieved_at":"2026-12-06", "body":json.dumps({"content":[{"type":"text","text":source}]})}
        query = "site:docs.python.org pathlib Path.walk version"
        report = self.plan([query,query])
        self.assertIn("added in 3.12", report["sources"][0]["text"])
        self.assertEqual(self.plan([query]), report)
        self.fetch.assert_called_once_with(query)

    def test_unavailable_search_is_reported_to_the_planner(self):
        self.fetch.return_value = {"error":"provider_rate_limited"}
        report = self.plan(["IndexedDB transaction mode"])
        self.assertEqual((report["sources"],report["errors"]), ([],["provider_rate_limited"]))

    def test_offline_binding_keeps_original_single_planner_call(self):
        self.flow.bundle["whole_project_workers"]["planner"] = {}
        WholeProjectBuildRun._author_plan(self.flow)
        self.assertEqual(self.flow.ask.call_count,1)
        self.assertNotIn("planner_documentation", self.flow.ask.call_args.kwargs)
        self.fetch.assert_not_called()

    def test_invalid_query_count_fails_before_network(self):
        with self.assertRaises(ValueError):
            self.plan(["a","b","c"])
        self.fetch.assert_not_called()

    def test_plan_retry_reuses_the_original_lookup(self):
        self.flow.ask.side_effect = [{"queries":["Canvas API"]}, {"bad":"plan"}, {"goal":"fixed"}]
        self.flow._validated_plan.side_effect = ValueError("missing files")
        self.flow.stages = {"build_plan":{}}
        self.fetch.return_value = {"error":"provider_timeout"}
        WholeProjectBuildRun._author_plan(self.flow)
        query, initial, retry = self.flow.ask.call_args_list
        self.assertEqual([call.args[0] for call in (query, initial, retry)],
                         [docs.QUERY_STAGE, "build_plan", "build_plan_retry"])
        self.assertEqual(initial.kwargs["planner_documentation"], retry.kwargs["planner_documentation"])
        self.fetch.assert_called_once()
