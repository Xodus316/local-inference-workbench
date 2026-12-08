import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from agentic_build import junit, work_units
from agentic_build.agents import ScriptedAgent, SessionResult
from agentic_build.runner import CommandResult
from agentic_build.workflow import Run
from agentic_build.workspace import Workspace
from test_agentic_build import BUGGY, HEADER, TEST_ADD, TEST_DIV, TEST_ZERO, base_scripts, config, fix_code, implementer, no_change


class WorkUnitTests(unittest.TestCase):
    def test_interrupted_gate_reuses_implementation(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = ScriptedAgent(base_scripts())
            run = Run.create(Path(tmp) / "run", config(), "Build calculator", agent=agent)
            gates = run.own_gates
            run.own_gates = Mock(side_effect=RuntimeError("runner unavailable"))
            failed = run.execute()
            self.assertEqual(failed["resume_at"], "implement")
            self.assertEqual(failed["implementation_awaiting_gates"]["head"], failed["head"])
            run.own_gates = gates
            resumed = run.execute()
            self.assertEqual(resumed["status"], "completed", resumed.get("error"))
            self.assertEqual(agent.calls.count("implementer"), 1)

    def test_dependencies_are_kept_together(self):
        spec = "- AC-1: read\n- AC-2: render\n- AC-3: aggregate the values from AC-1\n"
        self.assertEqual(work_units.criterion_groups(["AC-1", "AC-2", "AC-3"], spec, 2),
                         [["AC-1", "AC-3"], ["AC-2"]])

    def test_only_new_test_files_within_scope(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "existing.py").write_text("preserve")
            for path in ("existing.py", "../app.py", "a/../../b", ".git/config", "C:/escape", "a\\b", "/root"):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    work_units.test_files(json.dumps({path: "# AC-1"}), root, ["AC-1"])
            with self.assertRaises(ValueError):
                work_units.test_files('{"new.py": "# AC-10"}', root, ["AC-1"])

    def test_group_allows_empty_support_files_alongside_covered_cases(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            draft = {"__init__.py": "", "test_public.py": "# AC-1"}
            files = work_units.test_files(json.dumps(draft), root, ["AC-1"])
            self.assertEqual(files, {root / name: body for name, body in draft.items()})
            with self.assertRaises(ValueError):
                work_units.test_files('{"__init__.py":""}', root, ["AC-1"])

    def test_resume_skips_red_verified_groups(self):
        with tempfile.TemporaryDirectory() as temp:
            w = Workspace(Path(temp) / "app")
            w.init()
            (w.path / "SPEC.md").write_text("- AC-1: first\n- AC-2: second")
            run = Mock(workspace=w, config=config(test_group_size=1), acceptance_dir="tests/acceptance")
            state = {"criteria": ["AC-1", "AC-2"], "scaffold": w.commit("Plan")}
            run.commit.side_effect = lambda s, msg: w.commit(msg)
            cases = [junit.Case("a", "error"), junit.Case("b", "failed")]
            fail = CommandResult("test", 1, "")
            run.run_acceptance.side_effect = [(junit.Results(cases[:1]), fail), (junit.Results(cases), fail)]
            run.session.side_effect = [SessionResult(True, reply='{"a.py":"# AC-1"}'), KeyboardInterrupt(),
                                       SessionResult(True, reply='{"b.py":"# AC-2"}')]
            with self.assertRaises(KeyboardInterrupt):
                work_units.author_groups(run, state)
            self.assertEqual([g["criteria"] for g in state["accepted_test_groups"]], [["AC-1"]])
            state["tester_feedback"] = "These acceptance criteria are not referenced by any test: AC-2"
            self.assertTrue(work_units.can_author_groups(run, state))
            partial = w.path / "tests/acceptance/partial.py"
            partial.write_text("# unfinished second group")
            self.assertFalse(work_units.can_author_groups(run, state))
            partial.unlink()
            work_units.author_groups(run, state)
            self.assertEqual([g["criteria"] for g in state["accepted_test_groups"]], [["AC-1"], ["AC-2"]])
            self.assertFalse(work_units.can_author_groups(run, state))
            self.assertEqual(run.save.call_count, 2)

    def test_focused_check_cannot_award_full_pass(self):
        run = Mock(config=config(), acceptance_dir="tests/acceptance")
        run.config.commands.focused_tests = "run-selected"
        state = {"last_failing": ["suite.a"], "suite_size": 3, "last_tested_suite": "sha", "acceptance_hash": "sha"}
        good = CommandResult("test", 0, "")
        for cases in ([junit.Case("suite.a", "passed")], [junit.Case("different", "failed")], []):
            run.run_acceptance.return_value = (junit.Results(cases), good)
            self.assertIsNone(Run.focused_failure(run, state))
        run.run_acceptance.return_value = (junit.Results([junit.Case("suite.a", "failed")]), CommandResult("test", 1, ""))
        self.assertIsNotNone(Run.focused_failure(run, state))

    def test_unchanged_failure_needs_a_new_decision_then_full_gates(self):
        count = 0
        def respond(task):
            nonlocal count
            if task.title == "Diagnose unchanged failure":
                return json.dumps({"route": "implementation", "evidence": "Zero gives infinity",
                                   "hypothesis": "Check zero before division", "tests": ["test_calc.Calc.test_zero"]})
            count += 1
            return no_change(task) if count == 1 else fix_code(task)
        settings = config()
        settings.agent.kind = "opencode"
        agent = ScriptedAgent(base_scripts(implementer=implementer(BUGGY), repairer=respond,
            tester=lambda task: json.dumps({"test_calc.py": HEADER + TEST_ADD + TEST_DIV + TEST_ZERO})))
        with tempfile.TemporaryDirectory() as tmp:
            run = Run.create(Path(tmp) / "run", settings, "Build calculator", agent=agent)
            state = run.execute()
            self.assertEqual(state["status"], "completed", state.get("error") or state.get("stop_reason"))
            events = [json.loads(line) for line in (run.dir / "events.jsonl").read_text().splitlines()]
            self.assertIn("failure_routed", [e["kind"] for e in events])
            self.assertIn("focused_failure", [e["kind"] for e in events])
            self.assertEqual(state["report"]["gates"]["acceptance"]["tests"], 3)
