from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agentic_build import junit
from agentic_build_v2 import prompts, red_check
from agentic_build_v2.engine import WorkflowRun
from agentic_build_v2.llm import ChatResponse, ScriptedLLMClient, ToolCall
from agentic_build_v2.runner import CommandResult
from agentic_build_v2.schemas import ChangeIntent, FileEntry, ReviewOutput, TestBatchOutput
from benchmarks.agentic_build_speed.cases import CASES
from test_agentic_build_v2 import _make_config


class GeneralWorkflowRegressionTests(unittest.TestCase):
    def test_seeded_changes(self):
        solutions = {
            "bug": "def tally(rows):\n    totals = {}\n    for k, n in rows:\n        totals[k] = totals.get(k, 0) + n\n    return totals\n",
            "feature": CASES["feature"][1] + "\ndef windows(values, size):\n    if size <= 0:\n        raise ValueError\n    seq = list(values)\n    return [tuple(seq[i:i+size]) for i in range(len(seq)-size+1)]\n",
            "refactor": "def subtotal(lines):\n    return sum(q*p for q,p in lines)\ndef invoice_total(lines):\n    return subtotal(lines)\ndef invoice_balance(lines, paid):\n    return subtotal(lines)-paid\n",
        }
        changes = {
            "bug": "self.assertEqual(project.tally([('x', 2), ('x', -2)]), {'x': 0})",
            "feature": "self.assertTrue(hasattr(project, 'windows')); self.assertEqual(project.windows([1,2,3], 2), [(1,2),(2,3)])",
            "refactor": "self.assertEqual(project.invoice_balance(iter([(2, 7)]), 3), 11)",
        }
        for kind, (request, original, held_out) in CASES.items():
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                seed = root / "seed"
                seed.mkdir()
                (seed / "project.py").write_text(original)
                test_source = (
                    "import unittest, sys\nsys.path.insert(0, '.')\nimport project\nclass Checks(unittest.TestCase):\n"
                    "    def test_contract(self):\n        '''AC-1'''\n        " + changes[kind] + "\n"
                )
                if kind == "feature":
                    test_source += "    def test_preserve_pairs(self):\n        self.assertEqual(project.pairs([1,2]), [(1,2)])\n"

                llm = ScriptedLLMClient(structured_handlers={
                    "planner": lambda _: ChangeIntent(preserve_only=kind == "refactor"),
                    "tester": lambda _: TestBatchOutput(files=[FileEntry(path="test_contract.py", content=test_source)],
                                                        covered_criteria=["AC-1"]),
                    "reviewer": lambda _: ReviewOutput(findings=[]),
                }, tool_handlers={
                    "implementer": lambda _, turn: ChatResponse(tool_calls=[
                        ToolCall(id="edit", name="write_file", arguments={"path": "project.py", "content": solutions[kind]})
                        if turn == 0 else ToolCall(id="done", name="finish", arguments={"summary": "Implemented change."})
                    ])
                })
                cfg = _make_config()
                # These seed projects have no developer-test folder.
                cfg.commands.dev_tests = None
                cfg.commands.build = "{python} -m py_compile project.py"
                run = WorkflowRun.create(root / "run", cfg, request, seed_dir=seed, llm=llm)
                state = run.execute()
                self.assertEqual(state.status, "completed", state.error or state.stop_reason)
                self.assertEqual(len(state.suite_ids), 2 if kind == "feature" else 1)
                self.assertEqual(state.preserve_only, kind == "refactor")
                # Earlier state files recorded the suite count and hash only.
                state.suite_ids = None
                results, _ = run.run_acceptance()
                self.assertEqual(run.suite_mismatch(state, results), [])
                self.assertEqual(sorted(case.id for case in results.cases), state.suite_ids)
                (run.workspace.path / "held_out.py").write_text(held_out)
                self.assertTrue(run.run_command("{python} held_out.py").passed)

    def test_seeded_passing_case_cannot_replace_a_reproduction(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "test_sample.py").write_text("def test_preserve_sample():\n    '''AC-1'''\n    assert True\n")
            def validate(status, preserve_only):
                return red_check.validate_acceptance_suite(
                    acceptance_root=path, expected_criteria=["AC-1"], command_output="", seeded=True,
                    preserve_only=preserve_only, red_results=junit.Results([junit.Case("T.test_preserve_sample", status)]),
                ).ok
            self.assertFalse(validate("passed", False))
            self.assertFalse(validate("failed", True))
            self.assertFalse(validate("skipped", True))
            self.assertTrue(validate("passed", True))

    def test_final_gate_recovery_round_trip_and_budget(self):
        for repaired in (True, False):
            with self.subTest(repaired=repaired), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "run"
                cfg = _make_config()
                cfg.limits.review_rounds = 0
                cfg.commands.dev_tests = None
                cfg.commands.build = None
                llm = ScriptedLLMClient(tool_handlers={"fixer": lambda *_: ChatResponse(tool_calls=[
                    ToolCall(id="done", name="finish", arguments={"summary": "Reviewed missing test."})
                ])})
                run = WorkflowRun.create(root, cfg, "Repair a module", llm=llm)
                state = run.state
                state.suite_ids = ["T.test_a", "T.test_b"]
                state.suite_size = 2
                state.acceptance_hash = run.workspace.tree_hash(run.acceptance_dir)
                state.next_step = "final"
                state.last_verified_commit = state.head
                run.save()
                partial = junit.Results([junit.Case("T.test_a", "passed"), junit.Case("T.test_other", "passed")])
                ok = CommandResult("acceptance", 0, "")
                with patch.object(run, "run_acceptance", return_value=(partial, ok)):
                    incomplete = run.execute()
                self.assertEqual(incomplete.status, "incomplete")
                self.assertEqual(incomplete.resume_at, "final_repair")
                issues = incomplete.report["gates"]["acceptance"]["membership_errors"]
                self.assertEqual(issues, ["Missing test cases: T.test_b", "Unexpected test cases: T.test_other"])
                if repaired:
                    # Older final reports have the delivery SHA but no explicit recovery marker.
                    incomplete.resume_at = None
                    incomplete.recovery_commit = None
                    incomplete.report.pop("recovery_attempts", None)
                    run.save()
                resumed = WorkflowRun(root, cfg, llm=llm)
                complete = junit.Results([junit.Case(name, "passed") for name in state.suite_ids])
                with patch.object(resumed, "run_acceptance", return_value=(complete if repaired else partial, ok)):
                    final = resumed.execute()
                self.assertEqual(final.status, "completed" if repaired else "incomplete")
                self.assertEqual(final.recovery_attempts, 1)
                self.assertEqual(final.counters["implement"], 0)
                self.assertEqual(final.counters["tester_attempts"], 0)
                self.assertEqual(final.counters["game_visuals"], 0)
                self.assertIsNone(final.resume_at)
                self.assertEqual(resumed.execute().recovery_attempts, 1)

    def test_simultaneous_resume_cannot_spend_the_same_checkpoint_twice(self):
        with tempfile.TemporaryDirectory() as temp:
            cfg = _make_config()
            run = WorkflowRun.create(Path(temp) / "run", cfg, "Edit a module")
            other = WorkflowRun(run.dir, cfg)
            with run._own_checkpoint():
                with self.assertRaisesRegex(RuntimeError, "already using"):
                    other.execute()
            self.assertEqual(other.state.status, "created")

    def test_art_direction_comes_from_the_brief(self):
        cfg = _make_config(plugin="browser")
        brief = "Build a hand-drawn garden puzzle"
        system, user = prompts.game_visuals_prompts(cfg, mode="revision", spec_md=brief, critique=None,
                                                   art_subjects=["flowers"], modeled_assets=False, has_blender=False)
        plan = prompts.plan_check_messages(cfg, brief, brief, {})
        text = system + user + plan[0]["content"]
        self.assertIn(brief, text)
        for unrelated in ("shield", "torpedo", "starship", "nebula", "isometric"):
            self.assertNotIn(unrelated, text.lower())
