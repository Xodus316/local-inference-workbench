"""Offline unit and end-to-end tests for the Option B workflow prototype (`agentic_build_v2`)."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from agentic_build_v2.config import Commands, Config, Limits, ModelProfile, PlannerResearchConfig, Sandbox, TwoModelRoles
from agentic_build_v2.engine import WorkflowRun
from agentic_build_v2.llm import ChatResponse, HttpLLMClient, LLMUsage, ScriptedLLMClient, ToolCall
from agentic_build_v2.plugins import BrowserAppPlugin
from agentic_build_v2.schemas import (
    AcceptanceCriterion,
    ChangeIntent,
    ArbitrationOutput,
    DiagnosisOutput,
    FileEntry,
    PlanAndContract,
    PlanCheckResult,
    PlanIssue,
    PlannerDocQueries,
    GraphicsReview,
    LayoutReview,
    MockupDraft,
    ReferenceBrief,
    ReferenceReview,
    ReviewFinding,
    ReviewOutput,
    Ruling,
    TestBatchOutput,
)
from agentic_build_v2.tool_loop import ScopePolicy, run_tool_loop


def _make_config(
    *,
    plugin: str = "python",
    skip_review_localized: bool = False,
    repair_rounds: int = 6,
    planner_research_enabled: bool = False,
) -> Config:
    return Config(
        models={
            "verifier_m": ModelProfile(kind="scripted", model="verifier-test", context=32768, output_tokens=8192, thinking_token_budget=4096),
            "builder_m": ModelProfile(kind="scripted", model="builder-test", context=65536, output_tokens=16384, thinking_token_budget=8192),
        },
        roles=TwoModelRoles(verifier="verifier_m", builder="builder_m"),
        commands=Commands(
            build="{python} -m compileall -q src",
            dev_tests="{python} .agentic/tools/junit_unittest.py tests/dev .agentic/dev-junit.xml",
            acceptance="{python} .agentic/tools/junit_unittest.py tests/acceptance {junit}",
            acceptance_dir="tests/acceptance",
        ),
        sandbox=Sandbox(kind="local", allow_host_shell=True),
        limits=Limits(repair_rounds=repair_rounds, no_progress_rounds=3, review_rounds=1),
        planner_research=PlannerResearchConfig(enabled=planner_research_enabled, provider="exa", max_queries=2),
        plugin=plugin,
        skip_review_for_localized=skip_review_localized,
    )


def passing_visual_review(schema=GraphicsReview):
    return schema(**{k: {"passed": True, "evidence": f"{k} meets the target in the opening view"}
                     for k in schema.model_fields})


class TestAgenticBuildV2(unittest.TestCase):
    def test_research_prefers_linked_subject_to_page_branding(self):
        from agentic_build_v2.game_art_loop import _ArticleImages

        page = _ArticleImages("station platform")
        page.feed('<img src=art.jpg alt="Site header"><img src=unrelated.jpg>'
                  '<a href=images/station.png><img src=small.jpg alt="station platform"></a>')
        ranked = [url for _, url in sorted(page.candidates, key=lambda item: -item[0])]
        self.assertEqual(ranked, ["images/station.png", "small.jpg", "unrelated.jpg"])

    def test_standard_contract_first_end_to_end_two_gpu_swaps(self):
        """Full contract-first flow completes cleanly with exactly 2 GPU swaps and black-box isolation."""
        cfg = _make_config()
        blocked_read_observed = {"denied": False}

        def planner_handler(_):
            return PlanAndContract(
                goal="Provide merge_ranges(rows) returning merged sorted inclusive integer intervals.",
                stack_and_constraints="Python stdlib only.",
                public_interface="src/ranges.py exports merge_ranges(rows: list[list[int]]) -> list[list[int]].",
                acceptance_criteria=[
                    AcceptanceCriterion(id="AC-1", description="Merges overlapping and adjacent ranges", observable_check="merge_ranges([[4,5],[1,3]]) == [[1,5]]"),
                    AcceptanceCriterion(id="AC-2", description="Rejects reversed ranges with ValueError", observable_check="merge_ranges([[5,1]]) raises ValueError"),
                ],
                contract_files=[
                    FileEntry(path="src/__init__.py", content=""),
                    FileEntry(
                        path="src/ranges.py",
                        content="def merge_ranges(rows: list[list[int]]) -> list[list[int]]:\n    raise NotImplementedError\n",
                    ),
                ],
            )

        def plan_check_handler(_):
            return PlanCheckResult(approved=True, issues=[])

        def tester_handler(_):
            return TestBatchOutput(
                covered_criteria=["AC-1", "AC-2"],
                files=[
                    FileEntry(
                        path="tests/acceptance/test_ranges.py",
                        content=(
                            "import sys, unittest\n"
                            "sys.path.insert(0, '.')\n"
                            "from src.ranges import merge_ranges\n\n"
                            "class TestRanges(unittest.TestCase):\n"
                            "    def test_ac_1_merge(self):\n"
                            "        '''AC-1: merge overlapping and adjacent intervals.'''\n"
                            "        self.assertEqual(merge_ranges([[4, 5], [1, 3]]), [[1, 5]])\n\n"
                            "    def test_ac_2_reversed(self):\n"
                            "        '''AC-2: reversed range raises ValueError.'''\n"
                            "        with self.assertRaises(ValueError):\n"
                            "            merge_ranges([[5, 1]])\n"
                        ),
                    )
                ],
            )

        def implementer_handler(messages, turn):
            if turn == 0:
                # Try peeking at acceptance tests (must be blocked by ScopePolicy!)
                return ChatResponse(tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "tests/acceptance/test_ranges.py"})])
            if turn == 1:
                if "PERMISSION DENIED" in messages[-1]["content"]:
                    blocked_read_observed["denied"] = True
                return ChatResponse(tool_calls=[
                    ToolCall(
                        id="c2",
                        name="write_file",
                        arguments={
                            "path": "src/ranges.py",
                            "content": (
                                "def merge_ranges(rows):\n"
                                "    cleaned = []\n"
                                "    for a, b in rows:\n"
                                "        if a > b:\n"
                                "            raise ValueError('reversed')\n"
                                "        cleaned.append([a, b])\n"
                                "    cleaned.sort()\n"
                                "    out = []\n"
                                "    for a, b in cleaned:\n"
                                "        if out and a <= out[-1][1] + 1:\n"
                                "            out[-1][1] = max(out[-1][1], b)\n"
                                "        else:\n"
                                "            out.append([a, b])\n"
                                "    return out\n"
                            ),
                        },
                    ),
                    ToolCall(
                        id="c3",
                        name="write_file",
                        arguments={
                            "path": "tests/dev/test_smoke.py",
                            "content": (
                                "import sys, unittest\n"
                                "sys.path.insert(0, '.')\n"
                                "from src.ranges import merge_ranges\n\n"
                                "class TestSmoke(unittest.TestCase):\n"
                                "    def test_basic(self):\n"
                                "        self.assertEqual(merge_ranges([[1, 2]]), [[1, 2]])\n"
                            ),
                        },
                    ),
                ])
            return ChatResponse(tool_calls=[ToolCall(id="c4", name="finish", arguments={"summary": "Implemented merge_ranges."})])

        def reviewer_handler(_):
            return ReviewOutput(findings=[])

        llm = ScriptedLLMClient(
            structured_handlers={
                "planner": planner_handler,
                "plan_checker": plan_check_handler,
                "tester": tester_handler,
                "reviewer": reviewer_handler,
            },
            tool_handlers={"implementer": implementer_handler},
        )

        with tempfile.TemporaryDirectory() as tmp:
            run = WorkflowRun.create(Path(tmp) / "run1", cfg, "Build merge_ranges(rows)", llm=llm)
            state = run.execute()
            self.assertEqual(state.status, "completed")
            self.assertEqual(state.tier, "standard")
            self.assertEqual(state.gpu_swaps, 2)  # Verifier -> Builder -> Verifier
            self.assertTrue(blocked_read_observed["denied"], "Implementer must be blind to acceptance tests")
            self.assertTrue((Path(tmp) / "run1" / "report.md").is_file())
            self.assertTrue((Path(tmp) / "run1" / "report.json").is_file())

    def test_strict_red_check_rejects_broken_test_and_recovers(self):
        """A test with a NameError must be rejected by red_check instead of passing as a red failure."""
        cfg = _make_config()
        tester_calls = {"n": 0}

        def planner_handler(_):
            return PlanAndContract(
                goal="Double an integer.",
                stack_and_constraints="Python stdlib.",
                public_interface="src/dbl.py exports double(x: int) -> int.",
                acceptance_criteria=[AcceptanceCriterion(id="AC-1", description="Doubles x", observable_check="double(3) == 6")],
                contract_files=[
                    FileEntry(path="src/__init__.py", content=""),
                    FileEntry(path="src/dbl.py", content="def double(x: int) -> int:\n    raise NotImplementedError\n"),
                ],
            )

        def tester_handler(ctx):
            tester_calls["n"] += 1
            if tester_calls["n"] == 1:
                # Broken test: NameError inside test method (v1 red-check would falsely accept this!)
                return TestBatchOutput(
                    covered_criteria=["AC-1"],
                    files=[FileEntry(
                        path="tests/acceptance/test_dbl.py",
                        content=(
                            "import unittest\n"
                            "class TestDbl(unittest.TestCase):\n"
                            "    def test_ac_1(self):\n"
                            "        '''AC-1'''\n"
                            "        self.assertEqual(undefined_symbol(3), 6)\n"
                        ),
                    )],
                )
            # Second attempt uses the real contract stub
            return TestBatchOutput(
                covered_criteria=["AC-1"],
                files=[FileEntry(
                    path="tests/acceptance/test_dbl.py",
                    content=(
                        "import sys, unittest\n"
                        "sys.path.insert(0, '.')\n"
                        "from src.dbl import double\n"
                        "class TestDbl(unittest.TestCase):\n"
                        "    def test_ac_1(self):\n"
                        "        '''AC-1'''\n"
                        "        self.assertEqual(double(3), 6)\n"
                    ),
                )],
            )

        def impl_handler(_messages, turn):
            if turn == 0:
                return ChatResponse(tool_calls=[
                    ToolCall(id="1", name="write_file", arguments={"path": "src/dbl.py", "content": "def double(x: int) -> int:\n    return x * 2\n"}),
                    ToolCall(id="2", name="write_file", arguments={"path": "tests/dev/test_d.py", "content": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n"}),
                ])
            return ChatResponse(tool_calls=[ToolCall(id="3", name="finish", arguments={"summary": "Done."})])

        llm = ScriptedLLMClient(
            structured_handlers={
                "planner": planner_handler,
                "plan_checker": lambda _: PlanCheckResult(approved=True),
                "tester": tester_handler,
                "reviewer": lambda _: ReviewOutput(findings=[]),
            },
            tool_handlers={"implementer": impl_handler},
        )
        with tempfile.TemporaryDirectory() as tmp:
            run = WorkflowRun.create(Path(tmp) / "run", cfg, "Write double(x)", llm=llm)
            state = run.execute()
            self.assertEqual(state.status, "completed")
            self.assertEqual(tester_calls["n"], 2, "First broken NameError test must be rejected and retried")

    def test_repair_regression_rollback_and_failing_set_diagnosis(self):
        """Regression triggers automatic rollback to best_commit; repeated failing set triggers diagnosis even when tree changes."""
        cfg = _make_config(repair_rounds=5)
        repair_round = {"n": 0}
        diag_called = {"n": 0}

        def planner_handler(_):
            return PlanAndContract(
                goal="Math helpers add and sub.",
                stack_and_constraints="Python stdlib.",
                public_interface="src/m.py exports add(a,b) and sub(a,b).",
                acceptance_criteria=[
                    AcceptanceCriterion(id="AC-1", description="add works", observable_check="add(2,3)==5"),
                    AcceptanceCriterion(id="AC-2", description="sub works", observable_check="sub(5,2)==3"),
                ],
                contract_files=[
                    FileEntry(path="src/__init__.py", content=""),
                    FileEntry(path="src/m.py", content="def add(a, b): raise NotImplementedError\ndef sub(a, b): raise NotImplementedError\n"),
                ],
            )

        def tester_handler(_):
            return TestBatchOutput(
                covered_criteria=["AC-1", "AC-2"],
                files=[FileEntry(
                    path="tests/acceptance/test_m.py",
                    content=(
                        "import sys, unittest\nsys.path.insert(0, '.')\nfrom src.m import add, sub\n"
                        "class TestM(unittest.TestCase):\n"
                        "    def test_ac_1_add(self):\n"
                        "        '''AC-1'''\n"
                        "        self.assertEqual(add(2, 3), 5)\n"
                        "    def test_ac_2_sub(self):\n"
                        "        '''AC-2'''\n"
                        "        self.assertEqual(sub(5, 2), 3)\n"
                    ),
                )],
            )

        def impl_handler(_m, turn):
            if turn == 0:
                # Passes AC-1, fails AC-2 -> best_failing = 1
                return ChatResponse(tool_calls=[
                    ToolCall(id="1", name="write_file", arguments={"path": "src/m.py", "content": "def add(a, b): return a + b\ndef sub(a, b): return a + b\n"}),
                    ToolCall(id="2", name="write_file", arguments={"path": "tests/dev/test_dev.py", "content": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n"}),
                ])
            return ChatResponse(tool_calls=[ToolCall(id="3", name="finish", arguments={"summary": "Impl done."})])

        def repair_handler(messages, turn):
            if turn == 0:
                repair_round["n"] += 1
                # Round 1: BREAKS add too (regression 1 -> 2 failing!) -> must trigger rollback!
                return ChatResponse(tool_calls=[ToolCall(id="r1", name="write_file", arguments={"path": "src/m.py", "content": "def add(a, b): return 0\ndef sub(a, b): return 0\n"})])
            if turn == 1:
                return ChatResponse(tool_calls=[ToolCall(id="r1f", name="finish", arguments={"summary": "Bad edit."})])
            if turn == 2:
                repair_round["n"] += 1
                # Round 2: trivial comment edit (changes git tree!) still failing AC-2 -> must trigger step_diagnose!
                return ChatResponse(tool_calls=[ToolCall(id="r2", name="write_file", arguments={"path": "src/m.py", "content": "# comment\ndef add(a, b): return a + b\ndef sub(a, b): return a + b\n"})])
            if turn == 3:
                return ChatResponse(tool_calls=[ToolCall(id="r2f", name="finish", arguments={"summary": "Still broken."})])
            if turn == 4:
                repair_round["n"] += 1
                # Round 3 (after diagnosis): real fix!
                return ChatResponse(tool_calls=[ToolCall(id="r3", name="write_file", arguments={"path": "src/m.py", "content": "def add(a, b): return a + b\ndef sub(a, b): return a - b\n"})])
            return ChatResponse(tool_calls=[ToolCall(id="r3f", name="finish", arguments={"summary": "Fixed sub."})])

        def diag_handler(_ctx):
            diag_called["n"] += 1
            return DiagnosisOutput(
                hypothesis="sub uses + instead of -",
                evidence="test_ac_2_sub expected 3 got 7",
                route="repair",
                tests=["test_m.TestM.test_ac_2_sub"],
            )

        llm = ScriptedLLMClient(
            structured_handlers={
                "planner": planner_handler,
                "plan_checker": lambda _: PlanCheckResult(approved=True),
                "tester": tester_handler,
                "repairer": diag_handler,
                "reviewer": lambda _: ReviewOutput(findings=[]),
            },
            tool_handlers={"implementer": impl_handler, "repairer": repair_handler},
        )
        with tempfile.TemporaryDirectory() as tmp:
            run = WorkflowRun.create(Path(tmp) / "run", cfg, "Build add and sub", llm=llm)
            state = run.execute()
            self.assertEqual(state.status, "completed")
            self.assertEqual(state.counters["rollbacks"], 1, "Regression round must trigger automatic best_commit rollback")
            self.assertGreaterEqual(diag_called["n"], 1, "Repeated failing test IDs must trigger diagnosis even when git tree changed")
            self.assertTrue(state.failed_repair_notes, "Rollback must record negative guidance for next repair")

    def test_plan_check_blocker_ratchet_prevents_minor_escalation(self):
        """A minor issue from round 1 cannot be promoted to blocker in round 2 to abort the run."""
        cfg = _make_config()
        check_calls = {"n": 0}

        def planner_handler(_):
            return PlanAndContract(
                goal="Return 42.",
                stack_and_constraints="Python.",
                public_interface="src/ans.py exports answer() -> int.",
                acceptance_criteria=[AcceptanceCriterion(id="AC-1", description="Returns 42", observable_check="answer()==42")],
                contract_files=[
                    FileEntry(path="src/__init__.py", content=""),
                    FileEntry(path="src/ans.py", content="def answer() -> int:\n    raise NotImplementedError\n"),
                ],
            )

        def plan_check_handler(_):
            check_calls["n"] += 1
            if check_calls["n"] == 1:
                return PlanCheckResult(
                    approved=False,
                    issues=[
                        PlanIssue(severity="blocker", criterion="AC-1", problem="Clarify return type is int"),
                        PlanIssue(severity="minor", problem="Add friendlier docstrings"),
                    ],
                )
            # Round 2 tries to escalate the prior minor into a blocker (Snake-4 failure mode!)
            return PlanCheckResult(
                approved=False,
                issues=[PlanIssue(severity="blocker", problem="Add friendlier docstrings")],
            )

        def tester_handler(_):
            return TestBatchOutput(
                covered_criteria=["AC-1"],
                files=[FileEntry(
                    path="tests/acceptance/test_ans.py",
                    content="import sys, unittest\nsys.path.insert(0, '.')\nfrom src.ans import answer\nclass T(unittest.TestCase):\n    def test_ac_1(self):\n        '''AC-1'''\n        self.assertEqual(answer(), 42)\n",
                )],
            )

        def impl_handler(_m, turn):
            if turn == 0:
                return ChatResponse(tool_calls=[
                    ToolCall(id="1", name="write_file", arguments={"path": "src/ans.py", "content": "def answer() -> int:\n    return 42\n"}),
                    ToolCall(id="2", name="write_file", arguments={"path": "tests/dev/test_d.py", "content": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n"}),
                ])
            return ChatResponse(tool_calls=[ToolCall(id="3", name="finish", arguments={"summary": "Done."})])

        llm = ScriptedLLMClient(
            structured_handlers={
                "planner": planner_handler,
                "plan_checker": plan_check_handler,
                "tester": tester_handler,
                "reviewer": lambda _: ReviewOutput(findings=[]),
            },
            tool_handlers={"implementer": impl_handler},
        )
        with tempfile.TemporaryDirectory() as tmp:
            run = WorkflowRun.create(Path(tmp) / "run", cfg, "Return 42", llm=llm)
            state = run.execute()
            self.assertEqual(state.status, "completed")
            self.assertEqual(check_calls["n"], 2)
            self.assertTrue(any(m.get("ratcheted_from_blocker") for m in state.minor_findings))

    def test_localized_tier_fast_path_skips_planning_and_swaps_once(self):
        """Seeded repo bugfix auto-routes to localized tier: repro test -> patch -> verify with 1 GPU swap."""
        cfg = _make_config(skip_review_localized=True)

        def tester_handler(_):
            return TestBatchOutput(
                covered_criteria=["AC-1"],
                files=[FileEntry(
                    path="tests/acceptance/test_repro.py",
                    content=(
                        "import sys, unittest\nsys.path.insert(0, '.')\nfrom src.buggy import sum_qty\n"
                        "class TestRepro(unittest.TestCase):\n"
                        "    def test_ac_1_zero_retained(self):\n"
                        "        '''AC-1: retain zero total keys.'''\n"
                        "        self.assertEqual(sum_qty([('a', 2), ('a', -2)]), {'a': 0})\n"
                    ),
                )],
            )

        def impl_handler(_m, turn):
            if turn == 0:
                return ChatResponse(tool_calls=[ToolCall(
                    id="e1",
                    name="edit_file",
                    arguments={
                        "path": "src/buggy.py",
                        "old": "    return {k: v for k, v in totals.items() if v != 0}",
                        "new": "    return totals",
                    },
                )])
            return ChatResponse(tool_calls=[ToolCall(id="e2", name="finish", arguments={"summary": "Retained zero totals."})])

        llm = ScriptedLLMClient(
            structured_handlers={"tester": tester_handler, "planner": lambda _: ChangeIntent(preserve_only=False)},
            tool_handlers={"implementer": impl_handler},
        )
        with tempfile.TemporaryDirectory() as tmp:
            seed = Path(tmp) / "seed"
            (seed / "src").mkdir(parents=True)
            (seed / "tests" / "dev").mkdir(parents=True)
            (seed / "src" / "__init__.py").write_text("", encoding="utf-8")
            (seed / "src" / "buggy.py").write_text(
                "def sum_qty(items):\n"
                "    totals = {}\n"
                "    for k, v in items:\n"
                "        totals[k] = totals.get(k, 0) + v\n"
                "    return {k: v for k, v in totals.items() if v != 0}\n",
                encoding="utf-8",
            )
            (seed / "tests" / "dev" / "test_basic.py").write_text(
                "import sys, unittest\nsys.path.insert(0, '.')\nfrom src.buggy import sum_qty\n"
                "class T(unittest.TestCase):\n"
                "    def test_pos(self): self.assertEqual(sum_qty([('a', 2)]), {'a': 2})\n",
                encoding="utf-8",
            )
            run = WorkflowRun.create(Path(tmp) / "run", cfg, "Fix sum_qty so zero totals stay in output", seed_dir=seed, llm=llm)
            state = run.execute()
            self.assertEqual(state.tier, "localized")
            self.assertEqual(state.counters["plan"], 0, "Localized tier must skip full plan_contract ceremony")
            self.assertEqual(state.status, "completed")
            self.assertEqual(state.gpu_swaps, 1)

    def test_tool_loop_immediate_write_denial_and_stuck_guard(self):
        """Tool loop denies out-of-scope writes immediately and stops after 3 identical calls."""
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "tests" / "acceptance").mkdir(parents=True)
            target = ws / "tests" / "acceptance" / "test_locked.py"
            target.write_text("# frozen\n", encoding="utf-8")

            def stuck_handler(_messages, _turn):
                return ChatResponse(tool_calls=[ToolCall(
                    id="bad", name="write_file", arguments={"path": "tests/acceptance/test_locked.py", "content": "# hacked"}
                )])

            llm = ScriptedLLMClient(tool_handlers={"repairer": stuck_handler})
            profile = ModelProfile(kind="scripted", model="m")
            res = run_tool_loop(
                llm=llm, role="repairer", model_name="m", base_url="http://127.0.0.1", model_id="m", api_key=None,
                profile=profile, workspace=ws,
                scope=ScopePolicy(can_read=lambda _: True, can_write=lambda p: not p.startswith("tests/acceptance/")),
                system_prompt="sys", user_prompt="usr", run_cmd=lambda _: (0, ""), max_turns=10,
            )
            self.assertFalse(res.ok)
            self.assertEqual(res.reason, "stuck_loop")
            self.assertEqual(target.read_text(encoding="utf-8"), "# frozen\n")

    def test_http_client_structured_json_schema_and_budget_math(self):
        """HttpLLMClient sends json_schema + thinking_token_budget and Config computes char budget cleanly."""
        captured = []

        def fake_post(url, body, headers, timeout):
            captured.append(body)
            if len(captured) == 1:
                # First response invalid JSON -> triggers automatic retry
                return {"choices": [{"finish_reason": "stop", "message": {"content": "not json"}}], "usage": {}}
            return {
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"approved": True, "issues": []})}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 12},
            }

        client = HttpLLMClient(post_fn=fake_post)
        profile = ModelProfile(
            kind="openai", model="qwen", context=32768, output_tokens=8192,
            thinking_token_budget=4096, send_thinking_budget_in_body=True,
        )
        res = client.complete_structured(
            role="plan_checker", model_name="verifier_m", base_url="http://127.0.0.1:18080/v1",
            model_id="qwen", api_key=None, profile=profile,
            messages=[{"role": "user", "content": "check"}], schema_model=PlanCheckResult, timeout=30,
        )
        self.assertTrue(res.value.approved)
        self.assertEqual(res.retries, 1)
        self.assertEqual(captured[0]["response_format"]["type"], "json_schema")
        self.assertEqual(captured[0]["thinking_token_budget"], 4096)
        self.assertTrue(captured[0]["stream"])

        cfg = _make_config()
        # With 32768 context, 8192 output, and a 3200-byte prompt (~1000 tokens), ~22k tokens (~70k chars) remain
        budget = cfg.inline_char_budget("reviewer", "x" * 3200)
        self.assertGreater(budget, 50_000)

    def test_browser_plugin_installs_shared_harness(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            plugin = BrowserAppPlugin()
            installed = plugin.install_harness(ws)
            self.assertIn(".agentic/tools/browser_harness.py", installed)
            self.assertTrue((ws / ".agentic" / "tools" / "browser_harness.py").is_file())

    def test_planner_research_runs_once_reuses_on_revision_and_keeps_two_gpu_swaps(self):
        """Host-owned Exa/web lookup runs once in Phase 1, feeds plan & plan_check, and is cached across revisions."""
        cfg = _make_config(planner_research_enabled=True)
        search_calls: list[list[str]] = []
        plan_seen_docs: list[bool] = []
        check_seen_docs: list[bool] = []

        class FakeResearcher:
            def available(self):
                return True

            def readiness(self):
                return {"provider": "exa", "available": True, "reason": None}

            def search(self, queries, store, run_id, guard=None, *, stage_prefix="planner_doc_search"):
                search_calls.append(list(queries))
                receipt = {
                    "ok": True,
                    "status": "completed",
                    "provider": "exa",
                    "queries": list(queries),
                    "sources": [{
                        "id": f"web-{run_id}-1",
                        "kind": "source",
                        "title": "Python zoneinfo docs",
                        "url": "https://docs.python.org/3/library/zoneinfo.html",
                        "text": "URL: https://docs.python.org/3/library/zoneinfo.html\nZoneInfo requires tzdata on Windows.",
                    }],
                    "errors": [],
                }
                store.save_artifact(run_id, f"{stage_prefix}_1", "raw", receipt)
                return receipt

        def planner_handler(ctx):
            if ctx["schema"] is PlannerDocQueries:
                return PlannerDocQueries(queries=["python 3.13 zoneinfo docs", "python 3.13 zoneinfo docs", "extra query"])
            user_text = ctx["messages"][-1]["content"]
            plan_seen_docs.append("docs.python.org/3/library/zoneinfo.html" in user_text)
            return PlanAndContract(
                goal="Convert UTC timestamp.",
                stack_and_constraints="Python stdlib.",
                public_interface="src/tz.py exports label() -> str.",
                acceptance_criteria=[AcceptanceCriterion(id="AC-1", description="Returns UTC", observable_check="label() == 'UTC'")],
                contract_files=[
                    FileEntry(path="src/__init__.py", content=""),
                    FileEntry(path="src/tz.py", content="def label() -> str:\n    raise NotImplementedError\n"),
                ],
            )

        check_n = {"n": 0}

        def plan_check_handler(ctx):
            check_n["n"] += 1
            check_seen_docs.append("docs.python.org/3/library/zoneinfo.html" in ctx["messages"][-1]["content"])
            if check_n["n"] == 1:
                return PlanCheckResult(approved=False, issues=[PlanIssue(severity="blocker", criterion="AC-1", problem="Specify exact string")])
            return PlanCheckResult(approved=True, issues=[])

        def tester_handler(_):
            return TestBatchOutput(
                covered_criteria=["AC-1"],
                files=[FileEntry(
                    path="tests/acceptance/test_tz.py",
                    content="import sys, unittest\nsys.path.insert(0, '.')\nfrom src.tz import label\nclass T(unittest.TestCase):\n    def test_ac_1(self):\n        '''AC-1'''\n        self.assertEqual(label(), 'UTC')\n",
                )],
            )

        def impl_handler(_m, turn):
            if turn == 0:
                return ChatResponse(tool_calls=[
                    ToolCall(id="1", name="write_file", arguments={"path": "src/tz.py", "content": "def label() -> str:\n    return 'UTC'\n"}),
                    ToolCall(id="2", name="write_file", arguments={"path": "tests/dev/test_d.py", "content": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n"}),
                ])
            return ChatResponse(tool_calls=[ToolCall(id="3", name="finish", arguments={"summary": "Implemented."})])

        llm = ScriptedLLMClient(
            structured_handlers={
                "planner": planner_handler,
                "plan_checker": plan_check_handler,
                "tester": tester_handler,
                "reviewer": lambda _: ReviewOutput(findings=[]),
            },
            tool_handlers={"implementer": impl_handler},
        )
        with tempfile.TemporaryDirectory() as tmp:
            run = WorkflowRun.create(Path(tmp) / "run", cfg, "Build UTC helper", llm=llm, researcher=FakeResearcher())
            state = run.execute()
            self.assertEqual(state.status, "completed")
            self.assertEqual(state.gpu_swaps, 2, "Planner research must add zero GPU swaps")
            self.assertEqual(len(search_calls), 1, "Plan revision must reuse cached docs without re-searching")
            self.assertEqual(search_calls[0], ["python 3.13 zoneinfo docs", "extra query"])
            self.assertEqual(plan_seen_docs, [True, True])
            self.assertEqual(check_seen_docs, [True, True])
            self.assertEqual(state.report["planner_research"]["sources"], 1)

    def test_planner_research_empty_queries_skips_network(self):
        """If the planner returns no queries, no network search is executed."""
        cfg = _make_config(planner_research_enabled=True)
        called = {"n": 0}

        class ExplodingResearcher:
            def available(self):
                return True

            def search(self, *args, **kwargs):
                called["n"] += 1
                raise AssertionError("Should not search when queries is empty")

        def planner_handler(ctx):
            if ctx["schema"] is PlannerDocQueries:
                return PlannerDocQueries(queries=[])
            return PlanAndContract(
                goal="Simple helper.",
                stack_and_constraints="Python.",
                public_interface="src/h.py exports one() -> int.",
                acceptance_criteria=[AcceptanceCriterion(id="AC-1", description="Returns 1", observable_check="one()==1")],
                contract_files=[
                    FileEntry(path="src/__init__.py", content=""),
                    FileEntry(path="src/h.py", content="def one() -> int:\n    raise NotImplementedError\n"),
                ],
            )

        def tester_handler(_):
            return TestBatchOutput(
                covered_criteria=["AC-1"],
                files=[FileEntry(
                    path="tests/acceptance/test_h.py",
                    content="import sys, unittest\nsys.path.insert(0, '.')\nfrom src.h import one\nclass T(unittest.TestCase):\n    def test_ac_1(self):\n        '''AC-1'''\n        self.assertEqual(one(), 1)\n",
                )],
            )

        def impl_handler(_m, turn):
            if turn == 0:
                return ChatResponse(tool_calls=[
                    ToolCall(id="1", name="write_file", arguments={"path": "src/h.py", "content": "def one() -> int:\n    return 1\n"}),
                    ToolCall(id="2", name="write_file", arguments={"path": "tests/dev/test_d.py", "content": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n"}),
                ])
            return ChatResponse(tool_calls=[ToolCall(id="3", name="finish", arguments={"summary": "Done."})])

        llm = ScriptedLLMClient(
            structured_handlers={
                "planner": planner_handler,
                "plan_checker": lambda _: PlanCheckResult(approved=True),
                "tester": tester_handler,
                "reviewer": lambda _: ReviewOutput(findings=[]),
            },
            tool_handlers={"implementer": impl_handler},
        )
        with tempfile.TemporaryDirectory() as tmp:
            run = WorkflowRun.create(Path(tmp) / "run", cfg, "Return 1", llm=llm, researcher=ExplodingResearcher())
            state = run.execute()
            self.assertEqual(state.status, "completed")
            self.assertEqual(called["n"], 0)
            self.assertEqual(state.planner_documentation["status"], "skipped")

    def test_three_phase_lineup_hyperqwen_hyperinkling_seal2_two_swaps_with_review_fix(self):
        """Phase 1=hyperqwen, Phase 2=hyperinkling, Phase 3=seal2 (review+fix) completes with exactly 2 GPU swaps."""
        cfg = Config(
            models={
                "hyperqwen": ModelProfile(kind="scripted", model="qwen3.8-27b", context=98304, output_tokens=16384, thinking_token_budget=8192, reasoning_effort="medium"),
                "hyperinkling": ModelProfile(kind="scripted", model="inkling-2-mini", context=98304, output_tokens=24576, thinking_token_budget=12288, reasoning_effort="high"),
                "seal2": ModelProfile(kind="scripted", model="qwen4-35b-a3b-seal2", context=200000, output_tokens=32768, thinking_token_budget=16384, reasoning_effort="high"),
            },
            roles=TwoModelRoles(verifier="hyperqwen", builder="hyperinkling", phase3="seal2"),
            commands=Commands(
                build="{python} -m compileall -q src",
                dev_tests="{python} .agentic/tools/junit_unittest.py tests/dev .agentic/dev-junit.xml",
                acceptance="{python} .agentic/tools/junit_unittest.py tests/acceptance {junit}",
                acceptance_dir="tests/acceptance",
            ),
            sandbox=Sandbox(kind="local", allow_host_shell=True),
            limits=Limits(review_rounds=1),
            planner_research=PlannerResearchConfig(enabled=False),
        )
        review_calls = {"n": 0}

        def planner_handler(_):
            return PlanAndContract(
                goal="Greet by name.",
                stack_and_constraints="Python stdlib.",
                public_interface="src/greet.py exports greet(name: str) -> str.",
                acceptance_criteria=[AcceptanceCriterion(id="AC-1", description="Greets name", observable_check="greet('Ada') == 'Hello, Ada!'")],
                contract_files=[
                    FileEntry(path="src/__init__.py", content=""),
                    FileEntry(path="src/greet.py", content="def greet(name: str) -> str:\n    raise NotImplementedError\n"),
                ],
            )

        def tester_handler(_):
            return TestBatchOutput(
                covered_criteria=["AC-1"],
                files=[FileEntry(
                    path="tests/acceptance/test_greet.py",
                    content="import sys, unittest\nsys.path.insert(0, '.')\nfrom src.greet import greet\nclass T(unittest.TestCase):\n    def test_ac_1(self):\n        '''AC-1'''\n        self.assertEqual(greet('Ada'), 'Hello, Ada!')\n",
                )],
            )

        def impl_handler(_m, turn):
            if turn == 0:
                return ChatResponse(tool_calls=[
                    ToolCall(id="1", name="write_file", arguments={"path": "src/greet.py", "content": "def greet(name: str) -> str:\n    return f'Hello, {name}!'\n"}),
                    ToolCall(id="2", name="write_file", arguments={"path": "tests/dev/test_d.py", "content": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n"}),
                ])
            return ChatResponse(tool_calls=[ToolCall(id="3", name="finish", arguments={"summary": "Implemented greet."})])

        def review_handler(_):
            review_calls["n"] += 1
            if review_calls["n"] == 1:
                return ReviewOutput(findings=[ReviewFinding(severity="major", file="src/greet.py", line=1, issue="Validate non-empty name", fix="Reject empty string")])
            return ReviewOutput(findings=[])

        def fixer_handler(_m, turn):
            if turn == 0:
                return ChatResponse(tool_calls=[ToolCall(
                    id="f1", name="write_file",
                    arguments={"path": "src/greet.py", "content": "def greet(name: str) -> str:\n    if not name: raise ValueError('empty')\n    return f'Hello, {name}!'\n"},
                )])
            return ChatResponse(tool_calls=[ToolCall(id="f2", name="finish", arguments={"summary": "Added empty-name guard."})])

        llm = ScriptedLLMClient(
            structured_handlers={
                "planner": planner_handler,
                "plan_checker": lambda _: PlanCheckResult(approved=True),
                "tester": tester_handler,
                "reviewer": review_handler,
            },
            tool_handlers={"implementer": impl_handler, "fixer": fixer_handler},
        )
        with tempfile.TemporaryDirectory() as tmp:
            run = WorkflowRun.create(Path(tmp) / "run", cfg, "Build greet(name)", llm=llm)
            state = run.execute()
            self.assertEqual(state.status, "completed")
            # hyperqwen -> hyperinkling -> seal2 (review + fix + re-review all stay on seal2!)
            self.assertEqual(state.gpu_swaps, 2)
            by_role = {c["role"]: c["model"] for c in llm.calls}
            self.assertEqual(by_role["planner"], "hyperqwen")
            self.assertEqual(by_role["plan_checker"], "hyperqwen")
            self.assertEqual(by_role["tester"], "hyperqwen")
            self.assertEqual(by_role["implementer"], "hyperinkling")
            self.assertEqual(by_role["reviewer"], "seal2")
            self.assertEqual(by_role["fixer"], "seal2")

    def test_red_check_rejects_js_playwright_typeerror(self):
        """Strict red_check must reject JS test-author crashes like nonexistent Playwright APIs."""
        from agentic_build import junit
        from agentic_build_v2 import red_check

        with tempfile.TemporaryDirectory() as tmp:
            acc = Path(tmp) / "tests" / "acceptance"
            acc.mkdir(parents=True)
            (acc / "test_demo.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_ac1(self):\n        '''AC-1'''\n        pass\n",
                encoding="utf-8",
            )
            bad = junit.Results(
                cases=[junit.Case(id="test_demo.T.test_ac1", status="failed", message="TypeError: page.setNavigationTimeout is not a function")],
            )
            rep = red_check.validate_acceptance_suite(acceptance_root=acc, expected_criteria=["AC-1"], red_results=bad, command_output="")
            self.assertFalse(rep.ok)
            self.assertTrue(any("not a function" in p or "TypeError" in p for p in rep.problems))

    def test_http_structured_embeds_json_schema_in_system_prompt(self):
        """HttpLLMClient embeds the compact JSON Schema in the system message for non-xgrammar backends."""
        from agentic_build_v2.llm import HttpLLMClient

        captured: list[dict] = []

        def fake_post(url, body, headers, timeout):
            captured.append(body)
            return {
                "choices": [{"finish_reason": "stop", "message": {"content": '{"findings": []}'}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 5},
            }

        client = HttpLLMClient(post_fn=fake_post)
        prof = ModelProfile(kind="openai", model="seal2", base_url="http://127.0.0.1:1/v1", context=32768, output_tokens=8192, thinking_token_budget=2048)
        res = client.complete_structured(
            role="reviewer",
            model_name="seal2",
            base_url="http://127.0.0.1:1/v1",
            model_id="seal2",
            api_key=None,
            profile=prof,
            messages=[{"role": "system", "content": "Review code."}, {"role": "user", "content": "diff"}],
            schema_model=ReviewOutput,
            timeout=30,
        )
        self.assertEqual(res.value.findings, [])
        sys_msg = captured[0]["messages"][0]["content"]
        self.assertIn("ReviewOutput", sys_msg)
        self.assertIn('"issue"', sys_msg)

    def test_tool_loop_empty_turn_nudge_and_workflow_stopped_propagation(self):
        """Empty stop turns get nudged instead of silently exiting; WorkflowStopped aborts immediately."""
        from agentic_build_v2.engine import WorkflowStopped
        from agentic_build_v2.tool_loop import ScopePolicy, run_tool_loop

        calls = {"n": 0}

        def nudge_handler(_msgs, turn):
            calls["n"] += 1
            if turn == 0:
                return ChatResponse(content="", tool_calls=[])
            return ChatResponse(tool_calls=[ToolCall(id="1", name="finish", arguments={"summary": "Recovered."})])

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            llm = ScriptedLLMClient(tool_handlers={"implementer": nudge_handler})
            prof = ModelProfile(kind="scripted", model="m", context=32768, output_tokens=8192, thinking_token_budget=2048)
            res = run_tool_loop(
                llm=llm, role="implementer", model_name="m", base_url="", model_id="m", api_key=None,
                profile=prof, workspace=ws, system_prompt="sys", user_prompt="usr",
                scope=ScopePolicy(can_read=lambda _: True, can_write=lambda _: True, allow_shell=True),
                run_cmd=lambda _c: (0, "ok"), max_turns=5, max_output_chars=2000, timeout=30,
            )
            self.assertTrue(res.ok)
            self.assertEqual(calls["n"], 2)
            self.assertEqual(res.summary.summary, "Recovered.")

            def cmd_handler(_msgs, _turn):
                return ChatResponse(tool_calls=[ToolCall(id="c1", name="run_command", arguments={"command": "echo hi"})])

            llm2 = ScriptedLLMClient(tool_handlers={"implementer": cmd_handler})
            with self.assertRaises(WorkflowStopped):
                run_tool_loop(
                    llm=llm2, role="implementer", model_name="m", base_url="", model_id="m", api_key=None,
                    profile=prof, workspace=ws, system_prompt="sys", user_prompt="usr",
                    scope=ScopePolicy(can_read=lambda _: True, can_write=lambda _: True, allow_shell=True),
                    run_cmd=lambda _c: (_ for _ in ()).throw(WorkflowStopped("Wall-clock limit reached")),
                    max_turns=5, max_output_chars=2000, timeout=30,
                )

    def test_diagnose_sees_test_sources_and_test_wrong_resets_dispute_quota(self):
        """step_diagnose receives acceptance test sources and test_wrong rulings do not lock out re-disputes."""
        from agentic_build_v2.schemas import ArbitrationOutput, DiagnosisOutput, Ruling

        cfg = Config(
            models={
                "verifier": ModelProfile(kind="scripted", model="v", context=32768, output_tokens=8192, thinking_token_budget=2048),
                "builder": ModelProfile(kind="scripted", model="b", context=32768, output_tokens=8192, thinking_token_budget=2048),
            },
            roles=TwoModelRoles(verifier="verifier", builder="builder"),
            commands=Commands(
                build="{python} -m compileall -q src",
                dev_tests="{python} .agentic/tools/junit_unittest.py tests/dev .agentic/dev-junit.xml",
                acceptance="{python} .agentic/tools/junit_unittest.py tests/acceptance {junit}",
                acceptance_dir="tests/acceptance",
            ),
            sandbox=Sandbox(kind="local", allow_host_shell=True),
            limits=Limits(disputes_per_test=1, max_arbitrations=3, review_rounds=0, repair_rounds=4, no_progress_rounds=4),
            planner_research=PlannerResearchConfig(enabled=False),
        )
        tester_calls = {"n": 0}
        diag_messages_seen: list[str] = []

        def planner_handler(_):
            return PlanAndContract(
                goal="Double integer.",
                stack_and_constraints="Python.",
                public_interface="src/dbl.py exports dbl(x: int) -> int.",
                acceptance_criteria=[AcceptanceCriterion(id="AC-1", description="Doubles", observable_check="dbl(3) == 6")],
                contract_files=[
                    FileEntry(path="src/__init__.py", content=""),
                    FileEntry(path="src/dbl.py", content="def dbl(x: int) -> int:\n    raise NotImplementedError\n"),
                ],
            )

        def tester_handler(_):
            tester_calls["n"] += 1
            expected = 99 if tester_calls["n"] == 1 else (88 if tester_calls["n"] == 2 else 6)
            return TestBatchOutput(
                covered_criteria=["AC-1"],
                files=[FileEntry(
                    path="tests/acceptance/test_dbl.py",
                    content=f"import sys, unittest\nsys.path.insert(0, '.')\nfrom src.dbl import dbl\nclass T(unittest.TestCase):\n    def test_ac1(self):\n        '''AC-1'''\n        self.assertEqual(dbl(3), {expected})\n",
                )],
            )

        def impl_handler(_m, turn):
            if turn == 0:
                return ChatResponse(tool_calls=[
                    ToolCall(id="1", name="write_file", arguments={"path": "src/dbl.py", "content": "def dbl(x: int) -> int:\n    return x * 2\n"}),
                    ToolCall(id="2", name="write_file", arguments={"path": "tests/dev/test_d.py", "content": "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n"}),
                ])
            return ChatResponse(tool_calls=[ToolCall(id="3", name="finish", arguments={"summary": "Implemented dbl."})])

        def repair_handler(_m, _turn):
            return ChatResponse(tool_calls=[ToolCall(id="r", name="finish", arguments={"summary": "No app bug."})])

        def diagnose_handler(req):
            user_text = req["messages"][-1]["content"]
            diag_messages_seen.append(user_text)
            self.assertIn("tests/acceptance/test_dbl.py", user_text)
            n = len(diag_messages_seen)
            return DiagnosisOutput(
                hypothesis=f"Test expects wrong constant (round {n}).",
                evidence=f"test_dbl.py expects wrong value (round {n}).",
                route="dispute",
                tests=["test_dbl.T.test_ac1"],
            )

        def arbitrate_handler(_msgs):
            return ArbitrationOutput(
                rulings=[Ruling(test="test_dbl.T.test_ac1", ruling="test_wrong", explanation="SPEC says dbl(3)==6", clarification="")]
            )

        llm = ScriptedLLMClient(
            structured_handlers={
                "planner": planner_handler,
                "plan_checker": lambda _: PlanCheckResult(approved=True),
                "tester": tester_handler,
                "repairer": diagnose_handler,
                "arbiter": arbitrate_handler,
            },
            tool_handlers={"implementer": impl_handler, "repairer": repair_handler},
        )
        with tempfile.TemporaryDirectory() as tmp:
            run = WorkflowRun.create(Path(tmp) / "run", cfg, "Build dbl", llm=llm)
            state = run.execute()
            self.assertEqual(state.status, "completed", f"error={state.error} stop={state.stop_reason}")
            # Two separate test_wrong arbitrations succeeded for the SAME test despite disputes_per_test=1!
            self.assertEqual(state.counters["arbitrate"], 2)
            self.assertEqual(len(diag_messages_seen), 2)

    def test_browser_harness_leaked_static_server_exits_without_deadlock(self):
        """Even if a test leaks static_server().__enter__() globally, Python exits cleanly without hanging."""
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "web").mkdir()
            (ws / "web" / "index.html").write_text("<h1>hi</h1>", encoding="utf-8")
            BrowserAppPlugin().install_harness(ws)
            script = (
                f"import sys; sys.path.insert(0, {str(ws / '.agentic' / 'tools')!r}); "
                f"from browser_harness import static_server; "
                f"cm = static_server({str(ws / 'web')!r}); url = cm.__enter__(); print(url)"
            )
            done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=5)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("http://127.0.0.1:", done.stdout)

    def test_docker_runner_cleans_up_container_on_timeout(self):
        """DockerRunner assigns a unique --name and invokes docker rm -f when a command times out."""
        import subprocess
        from unittest import mock
        from agentic_build_v2.runner import DockerRunner

        runner = DockerRunner(Sandbox(kind="docker", image="test:latest"))
        removed: list[str] = []

        def fake_run(argv, **kwargs):
            if argv[:2] == ["docker", "rm"]:
                removed.append(argv[-1])
                return mock.Mock(returncode=0, stdout="", stderr="")
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout", 1))

        with tempfile.TemporaryDirectory() as tmp, mock.patch("agentic_build_v2.runner.subprocess.run", side_effect=fake_run):
            res = runner.run("sleep 999", Path(tmp), timeout=1)
        self.assertTrue(res.timed_out)
        self.assertEqual(len(removed), 1)
        self.assertTrue(removed[0].startswith("v2-sandbox-"))

    def test_tool_loop_view_image_attaches_multimodal_and_strips_transcript(self):
        """view_image attaches a workspace PNG as an OpenAI image_url part and strips base64 from transcript JSON."""
        import io
        from PIL import Image
        from agentic_build_v2.tool_loop import ScopePolicy, run_tool_loop

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            buf = io.BytesIO()
            Image.new("RGB", (64, 48), (20, 120, 220)).save(buf, format="PNG")
            png_bytes = buf.getvalue()
            (ws / "preview.png").write_bytes(png_bytes)
            transcript = Path(tmp) / "t.json"
            seen_image_urls: list[int] = []

            def handler(messages, turn):
                img_count = sum(
                    1
                    for m in messages
                    if isinstance(m.get("content"), list)
                    for p in m["content"]
                    if isinstance(p, dict) and p.get("type") == "image_url"
                )
                seen_image_urls.append(img_count)
                if turn == 0:
                    return ChatResponse(tool_calls=[ToolCall(id="1", name="view_image", arguments={"path": "preview.png"})])
                return ChatResponse(tool_calls=[ToolCall(id="2", name="finish", arguments={"summary": "Inspected image."})])

            llm = ScriptedLLMClient(tool_handlers={"game_artist": handler})
            profile = ModelProfile(kind="scripted", model="fake", context=32768, output_tokens=4096, thinking_token_budget=2048)
            res = run_tool_loop(
                llm=llm, role="game_artist", model_name="builder_m", base_url="http://127.0.0.1:1/v1",
                model_id="fake", api_key=None, profile=profile, workspace=ws,
                scope=ScopePolicy(can_read=lambda _: True, can_write=lambda _: True, allow_shell=False),
                system_prompt="Artist", user_prompt="Check preview", run_cmd=lambda _: (0, ""),
                transcript_path=transcript, initial_images=[("baseline", png_bytes)], enable_view_image=True,
            )
            self.assertTrue(res.ok)
            # Turn 0 sees initial_images (1); Turn 1 sees initial_images + view_image (2)
            self.assertEqual(seen_image_urls, [1, 2])
            saved = transcript.read_text(encoding="utf-8")
            self.assertIn("<omitted ", saved)
            self.assertNotIn("data:image/png;base64,", saved)

    def test_phase4_game_art_refinement_zero_extra_gpu_swaps_and_rollback(self):
        """Phase 4 runs baseline -> research -> visuals -> shape -> revision on warm phase3 with 0 extra swaps."""
        import io
        from unittest import mock
        from PIL import Image
        from agentic_build_v2 import game_art_loop
        from agentic_build_v2.config import GameArtConfig
        from agentic_build_v2.schemas import ArtResearchQueries, GameplayAssessment, QualityVerdict, VisualCritiqueResult

        base_cfg = _make_config(planner_research_enabled=True)
        cfg = base_cfg.model_copy(update={
            "plugin": "browser",
            "tier": "interactive",
            "roles": TwoModelRoles(verifier="verifier_m", builder="builder_m", phase3="builder_m"),
            "commands": Commands(
                build=None,
                dev_tests=None,
                acceptance="{python} .agentic/tools/junit_unittest.py tests/acceptance {junit}",
                lint=[],
                acceptance_dir="tests/acceptance",
            ),
            "game_art": GameArtConfig(
                enabled=True, web_research=True, use_blender=False, shape_rounds=1, finish_rounds=2,
            ),
        })

        buf = io.BytesIO()
        Image.new("RGB", (128, 96), (12, 24, 48)).save(buf, format="PNG")
        tiny_png = buf.getvalue()

        def fake_capture(run_dir, workspace, runner, phase, replay, **kwargs):
            rec = game_art_loop.retain_png(run_dir, phase, "frame-1.png", "Opening", tiny_png)
            art_assets = {
                name: {"file": f"web/assets/{name}.png", "sha256": "a" * 64, "drawn": True, "loaded": True,
                       "scene_frames": {"frame-1.png": {"pixels": 4000}}}
                for name in ("galaxy", "vorcha") if (workspace / f"web/assets/{name}.png").is_file()
            }
            return {
                "phase": phase,
                "images": [rec],
                "pacing": {"fps": 60.0, "frames": 240, "elapsed_ms": 4000.0, "p95_frame_ms": 17.0, "severe_slowdown": False},
                "art": {"assets": art_assets, "geometry": {}, "studies": [], "fit": {}, "weakest_iou": None},
            }

        def fake_research(run_dir, queries, **kwargs):
            rec = game_art_loop.retain_png(run_dir, "research", "reference-1.png", "Galaxy ref", tiny_png)
            rec["source"] = "https://commons.wikimedia.org/wiki/File:example.png"
            rec["query"] = queries[0]
            rec["subject"] = kwargs["subject"]
            return [rec]

        critique_calls: list[str] = []

        comparison = QualityVerdict(title="Example", aspect="art", verdict="matches",
                                    evidence="Subject is legible at normal scale in the opening frame.")

        def critic_handler(ctx):
            if ctx["schema"] is MockupDraft:
                return MockupDraft(svg='<svg width="400" height="240"><rect width="50" height="50"/></svg>')
            if ctx["schema"] is LayoutReview:
                return passing_visual_review(LayoutReview)
            if ctx["schema"] is ReferenceReview:
                return {"decisions": [{"image_id": "I1", "verdict": "verified", "evidence": "Distinct dashboard layout"}]}
            if "scene-1" in str(ctx["messages"]):
                return VisualCritiqueResult(status="refine", summary="Silhouette too small")
            if "scene-2" in str(ctx["messages"]):
                return VisualCritiqueResult(status="ready", summary="Scene approved", verdicts=[comparison],
                                            graphics=passing_visual_review())
            if "first-playable" in str(ctx["messages"]):
                return VisualCritiqueResult(keep="candidate", status="ready", summary="The captured subject matches the reference")
            critique_calls.append("called")
            n = len(critique_calls)
            if n == 1:  # baseline
                return VisualCritiqueResult(keep="candidate", status="refine", shape_ready=False, summary="Improve silhouettes", priorities=["Add galaxy saucer"])
            if n == 2:  # first-pass -> request shape_refine
                return VisualCritiqueResult(keep="candidate", status="refine", shape_ready=False, summary="Refine vorcha shape", priorities=["Fix wings"])
            if n == 3:  # shape-refined -> shape ready, move to revision
                return VisualCritiqueResult(keep="candidate", status="refine", shape_ready=True, summary="Shape good; polish HUD", priorities=["Polish HUD"])
            return VisualCritiqueResult(keep="candidate", status="ready", shape_ready=True,
                                        summary="Visuals ready!", verdicts=[comparison], graphics=passing_visual_review())

        def planner_handler(ctx):
            if ctx["schema"] is PlannerDocQueries:
                return PlannerDocQueries(
                    queries=["Example pacing"], visual_queries=["Example subject reference"],
                    references=[{"title": "Example", "aspect": aspect} for aspect in ("gameplay", "art")],
                )
            if ctx["schema"] is ReferenceBrief:
                return ReferenceBrief(subjects=[])
            self.assertIn("reference-1.png", ctx["messages"][-1]["content"])
            return PlanAndContract(
                goal="Starship duel.",
                stack_and_constraints="HTML/JS",
                public_interface="web/index.html + web/app.js",
                acceptance_criteria=[AcceptanceCriterion(id="AC-1", description="Ship works", observable_check="ok")],
                contract_files=[
                    FileEntry(path="web/index.html", content="<canvas id='c'></canvas>"),
                    FileEntry(path="web/app.js", content="// stub\n"),
                ],
                is_game=True,
                modeled_game_assets=True,
                art_subjects=["galaxy", "vorcha"],
                quality_targets=[
                    {"title": "Example", "aspect": "art", "source_id": "I1", "standard": "Readable silhouettes"},
                    {"title": "Example", "aspect": "gameplay", "source_id": "D1", "criterion": "AC-1",
                     "standard": "Match the response time"},
                ],
            )

        def tester_handler(_):
            return TestBatchOutput(
                covered_criteria=["AC-1"],
                files=[FileEntry(
                    path="tests/acceptance/test_game.py",
                    content=(
                        "from pathlib import Path\nimport unittest\n"
                        "class T(unittest.TestCase):\n"
                        "    def test_ac_1(self):\n"
                        "        '''AC-1'''\n"
                        "        self.assertIn('READY', Path('web/app.js').read_text(encoding='utf-8'))\n"
                    ),
                )],
            )

        def impl_handler(_m, turn):
            if turn == 0:
                return ChatResponse(tool_calls=[
                    ToolCall(id="1", name="write_file", arguments={"path": "web/app.js", "content": "// READY v1\n"}),
                ])
            return ChatResponse(tool_calls=[ToolCall(id="2", name="finish", arguments={"summary": "Done"})])

        def reviewer(ctx):
            if ctx["schema"] is GameplayAssessment:
                self.assertIn("test_ac_1", ctx["messages"][-1]["content"])
                return GameplayAssessment(verdicts=[QualityVerdict(
                    title="Example", aspect="gameplay", verdict="matches",
                    evidence="Test confirms response time.", test_id="test_game.T.test_ac_1",
                )])
            return ReviewOutput(findings=[])

        artist_pass = {"n": 0}

        def artist_handler(_m, turn):
            if "visual designer" in _m[0]["content"]:
                if turn % 2 == 0:
                    return ChatResponse(tool_calls=[
                        ToolCall(id=name, name="write_file", arguments={"path": f"web/assets/{name}.png", "content": "png"})
                        for name in ("galaxy", "vorcha")
                    ])
                return ChatResponse(tool_calls=[ToolCall(id="scene", name="finish", arguments={"summary": "Scene ready"})])
            if turn % 2 == 0:
                artist_pass["n"] += 1
                # On pass 3 (first revision) and its in-place gate fix (pass 4), keep acceptance broken
                # to verify automatic rollback safety net + recovery on pass 5 (`revised-2`)!
                if artist_pass["n"] in {3, 4}:
                    return ChatResponse(tool_calls=[
                        ToolCall(id="a1", name="write_file", arguments={"path": "web/app.js", "content": "// BROKEN\n"}),
                    ])
                return ChatResponse(tool_calls=[
                    ToolCall(id="a1", name="write_file", arguments={"path": "web/app.js", "content": f"// READY art-pass-{artist_pass['n']}\n"}),
                    ToolCall(id="a2", name="write_file", arguments={"path": "web/assets/galaxy.png", "content": "png"}),
                ])
            return ChatResponse(tool_calls=[ToolCall(id="a3", name="finish", arguments={"summary": f"Art pass {artist_pass['n']}"})])

        llm = ScriptedLLMClient(
            structured_handlers={
                "planner": planner_handler,
                "plan_checker": lambda _: PlanCheckResult(approved=True, is_game=True, modeled_game_assets=True),
                "tester": tester_handler,
                "reviewer": reviewer,
                "game_artist": lambda _: ArtResearchQueries(queries=["Galaxy class starship"]),
                "visual_critic": critic_handler,
            },
            tool_handlers={"implementer": impl_handler, "game_artist": artist_handler},
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(game_art_loop, "capture_gameplay", side_effect=fake_capture),
            mock.patch.object(game_art_loop, "capture_mockup", side_effect=lambda root, *args, **kw:
                              game_art_loop.retain_png(root, "planning", "plan.png", "Mockup", tiny_png)),
            mock.patch.object(game_art_loop, "research_visual_references", side_effect=fake_research),
        ):
            researcher = mock.Mock()
            researcher.search.return_value = {
                "status": "completed", "sources": [{"url": "https://example.org", "text": "Example pacing"}],
                "errors": [],
            }
            run = WorkflowRun.create(Path(tmp) / "run", cfg, "Match Example gameplay and art", llm=llm,
                                     researcher=researcher)
            state = run.execute()
            self.assertEqual(state.status, "completed", f"error={state.error} stop={state.stop_reason}")
            # Only ONE GPU swap for the ENTIRE 4-phase run (verifier_m -> builder_m)!
            self.assertEqual(state.gpu_swaps, 1)
            self.assertEqual(state.counters["game_art_research"], 0)
            self.assertEqual(len(state.art_research), 1)
            early = state.report["first_playable"]
            self.assertEqual(early["references"], state.art_research)
            self.assertTrue((run.dir / early["comparison"]).is_file())
            steps = [e["step"] for line in (run.dir / "events.jsonl").read_text().splitlines()
                     if (e := json.loads(line))["kind"] == "step_start"]
            self.assertLess(steps.index("research"), steps.index("plan_contract"))
            self.assertEqual(state.reference_checks[-1]["verdict"], "verified")
            self.assertEqual(state.art_research[0]["verified_sha256"], state.art_research[0]["sha256"])
            self.assertEqual(steps.count("scene_assets"), 2)
            self.assertLess(steps.index("scene_assets"), steps.index("implement"))
            self.assertEqual(state.approved_scene, "scene-2")
            self.assertTrue(state.report["mockup_review"]["passed"])
            self.assertEqual(sum(c.get("schema") == "LayoutReview" for c in llm.calls), 1)
            self.assertTrue(state.report["gates"]["visual_quality"]["passed"])
            self.assertEqual(state.visual_evidence["final-visual"]["revision"], state.head)
            self.assertTrue(state.report["gates"]["gameplay_quality"]["passed"])
            self.assertLess(steps.index("first_playable"), steps.index("acceptance"))
            self.assertEqual(state.counters["game_visuals"], 1)
            self.assertEqual(state.counters["game_shape"], 1)
            self.assertEqual(state.counters["game_revision"], 2)  # 1 rolled back on broken acceptance + 1 succeeded!
            self.assertEqual(state.counters["rollbacks"], 1)
            self.assertEqual(state.selected_art_phase, "revised-2")
            self.assertTrue((run.workspace.path / "game-art.lock.json").is_file())
            self.assertIn("READY art-pass-5", (run.workspace.path / "web/app.js").read_text(encoding="utf-8"))
            # A later repair must be assessed again even with a selected, previously approved phase.
            comparison.verdict = "below"
            run.step_final(state)
            self.assertEqual(state.status, "incomplete")
            self.assertTrue(state.report["gates"]["acceptance"]["passed"])
            self.assertFalse(state.report["gates"]["visual_quality"]["passed"])

    def test_red_check_allows_browser_stub_undefined_property_typeerror(self):
        from agentic_build import junit as v1_junit
        from agentic_build_v2.red_check import classify_red_failure

        # Reading window.game.state against a 1-line placeholder stub is a legitimate red-check failure
        stub_case = v1_junit.Case(
            id="test_ac_1",
            status="fail",
            message="AssertionError: Playwright check failed: TypeError: Cannot read properties of undefined (reading 'state')",
        )
        self.assertIsNone(classify_red_failure(stub_case))

        # Real Python TypeError or JS is-not-a-function bugs in test code are still caught!
        py_bug = v1_junit.Case(
            id="test_ac_2",
            status="error",
            message="TypeError: run_playwright_script() got an unexpected keyword argument 'bad_arg'",
        )
        self.assertIsNotNone(classify_red_failure(py_bug))

        js_bug = v1_junit.Case(
            id="test_ac_3",
            status="fail",
            message="TypeError: page.clock.advance is not a function",
        )
        self.assertIsNotNone(classify_red_failure(js_bug))

    def test_vision_challenge_uses_artist_transport_outside_art_phase(self):
        from contextlib import contextmanager
        from unittest import mock
        from agentic_build_v2.lineup_lease import GeneralLineupLease

        active = []

        @contextmanager
        def profile(stage, effort):
            self.assertFalse(active)
            active.append(stage)
            try:
                yield
            finally:
                active.pop()

        def verify(bridge, frames, timeout):
            self.assertEqual(active, ["agentic_game_artist"])
            return {"passed": True}

        with tempfile.TemporaryDirectory() as tmp, mock.patch("agentic_build.artist_vision.verify", verify):
            lease = GeneralLineupLease(_make_config(), Path(tmp), "unused", mock.Mock())
            owner = mock.Mock(vision_enabled=True)
            owner.bridge.turn_profile = profile
            lease._owners["builder_m"] = (owner, {})
            lease._turn_stack.enter_context(profile("v2_scene_review", "medium"))
            self.assertTrue(lease.verify_vision("builder_m", [("example", b"frame")])["passed"])
            self.assertFalse(active)

    def test_reference_quality_needs_evidence_for_the_requested_aspect(self):
        from agentic_build_v2 import quality
        from agentic_build_v2.schemas import QualityTarget, QualityVerdict, WorkflowState

        state = WorkflowState(run_id="test", prompt="Use the pacing of Example", tier="interactive")
        state.research_intent = PlannerDocQueries(references=[{"title": "Example", "aspect": "gameplay"}])
        state.planner_documentation = {"sources": [{"url": "https://example.org/guide"}]}
        plan = PlanAndContract(
            goal="Match pacing", stack_and_constraints="browser", public_interface="input",
            acceptance_criteria=[AcceptanceCriterion(id="AC-2", description="Pace", observable_check="timer")],
        )
        self.assertTrue(quality.plan_errors(plan, state))
        target = QualityTarget(title="Example", aspect="gameplay", source_id="D1", criterion="AC-2",
                               standard="Response within one tick")
        plan.quality_targets = [target]
        self.assertTrue(quality.plan_errors(plan, state))
        state.planner_documentation["sources"][0]["title"] = "Example pacing guide"
        self.assertEqual(quality.plan_errors(plan, state), [])
        plan.quality_targets = [target.model_copy(update={"source_id": "I1"})]
        self.assertTrue(quality.plan_errors(plan, state))
        case = "test_input.Controls.test_response"
        cases = quality.gameplay_tests(
            {"test_input.py": 'class Controls:\n    def test_response(self):\n        "AC-2"\n        assert True'},
            {case}, {"AC-2"},
        )
        verdict = QualityVerdict(title="Example", aspect="gameplay", test_id=case,
                                 verdict="matches", evidence="Input takes effect in one tick.")
        self.assertEqual(quality.assessment_errors([target], [verdict], cases), [])
        for patch in [{"test_id": "other"}, {"aspect": "art"}, {"verdict": "unverified"}, {"verdict": "below"}]:
            self.assertTrue(quality.assessment_errors([target], [verdict.model_copy(update=patch)], cases))
        self.assertTrue(quality.assessment_errors([target], [], cases))

    def test_unapproved_scene_blocks_implementation_and_unapproved_final_blocks_delivery(self):
        from unittest import mock
        from agentic_build_v2 import game_art_loop
        from agentic_build_v2.engine import WorkflowStopped
        from agentic_build_v2.schemas import VisualCritiqueResult

        cfg = _make_config().model_copy(update={"plugin": "browser", "tier": "interactive"})
        cfg.game_art.scene_attempts = 1
        with tempfile.TemporaryDirectory() as tmp:
            run = WorkflowRun.create(Path(tmp) / "run", cfg, "Design an interactive map")
            state = run.state
            state.visual_quality_required = True
            state.vision_verified = True
            state.tier = "localized"
            from PIL import Image
            import io
            buf = io.BytesIO()
            Image.new("RGB", (200, 200), "blue").save(buf, format="PNG")
            state.planning_mockup_image = game_art_loop.retain_png(run.dir, "planning", "plan.png", "Mockup", buf.getvalue())
            run.step_implement(state)
            self.assertEqual(state.next_step, "scene_assets")
            self.assertEqual(state.counters["implement"], 0)
            critique = VisualCritiqueResult(status="refine", summary="Labels overlap.")
            def capture(state, phase, **kwargs):
                ev = {"revision": state.head, "images": [{"label": "Main"}], "art": {}}
                state.visual_evidence[phase] = ev
                return ev
            with (
                mock.patch.object(run, "_tool_session"),
                mock.patch.object(run, "_approve_mockup"),
                mock.patch.object(run, "run_own_gates", return_value=(True, "", None)),
                mock.patch.object(run, "_capture_art_phase", side_effect=capture),
                mock.patch.object(run, "_critique_visuals", return_value=critique),
            ):
                run.step_scene_assets(state)
                self.assertEqual(state.next_step, "scene_review")
                with self.assertRaisesRegex(WorkflowStopped, "Labels overlap"):
                    run.step_scene_review(state)
                self.assertIsNone(state.approved_scene)
                state.visual_evidence["baseline"] = {"critique": critique.model_dump(), "images": [{}]}
                run._finalize_art_lock(state, "baseline")
                self.assertIsNone(state.selected_art_phase)
                self.assertFalse(run._final_visual_gate(state)["passed"])
                critique.status = "ready"
                self.assertFalse(run._final_visual_gate(state)["passed"])
                critique.graphics = passing_visual_review()
                self.assertTrue(run._final_visual_gate(state)["passed"])
                critique.graphics.relative_scale.passed = False
                self.assertFalse(run._final_visual_gate(state)["passed"])
                critique.graphics.relative_scale.passed = True
                state.art_subjects = ["missing"]
                self.assertFalse(run._final_visual_gate(state)["passed"])
        self.assertTrue(game_art_loop.validate_art_checkpoint({"assets": {"icon": {"drawn": False}}}))
        offscreen = {"assets": {"icon": {"drawn": True, "visible_frames": []}}}
        self.assertIn("No visible frame changed", game_art_loop.validate_art_checkpoint(offscreen)[0])

    @unittest.skipUnless(os.getenv("GAME_ART_TEST_IMAGE"), "requires a Docker browser game image")
    def test_browser_checks_pixels_for_each_registered_image(self):
        from agentic_build_v2 import game_art_loop
        from agentic_build_v2.runner import DockerRunner
        from PIL import Image

        runner = DockerRunner(Sandbox(kind="docker", image=os.environ["GAME_ART_TEST_IMAGE"]))
        with tempfile.TemporaryDirectory(dir=os.getenv("GAME_ART_TEST_TEMP")) as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            web = workspace / "web"
            web.mkdir(parents=True)
            assets = {key: f"web/{key}.png" for key in ("main", "hidden", "dom", "unused")}
            for path in assets.values():
                Image.new("RGB", (90, 80), "orange").save(workspace / path)
            (workspace / "game-art.json").write_text(json.dumps({"assets": assets}))
            (web / "index.html").write_text("""<!doctype html><canvas width=800 height=600></canvas>
<img src="dom.png"><script>
const context = document.querySelector("canvas").getContext("2d");
for (const [name, x] of [["main", 150], ["hidden", 1200], ["unused", 20]]) {
  const sprite = new Image();
  sprite.onload = () => { if (name !== "unused") context.drawImage(sprite, x, 135) };
  sprite.src = name + ".png";
}
</script>""")
            replay = game_art_loop.default_browser_replay(workspace)
            evidence = game_art_loop.capture_gameplay(root, workspace, runner, "final-visual", replay)
            observed = evidence["art"]["assets"]
            self.assertTrue(observed["main"]["visible_frames"])
            self.assertTrue(observed["dom"]["visible_frames"])
            self.assertEqual(observed["main"]["scene_frames"]["frame-1.png"]["pixels"], 90 * 80)
            self.assertFalse(observed["dom"]["scene_frames"])
            self.assertTrue(game_art_loop.validate_art_checkpoint(
                {"assets": {"dom": observed["dom"]}}, require_scene=True))
            self.assertFalse(game_art_loop.validate_art_checkpoint(
                {"assets": {"main": observed["main"]}}, require_scene=True))
            self.assertTrue(observed["hidden"]["drawn"])
            self.assertFalse(observed["hidden"]["visible_frames"])
            self.assertTrue(observed["unused"]["loaded"])
            self.assertFalse(observed["unused"]["drawn"])

    def test_validate_art_checkpoint_enforces_blender_assets_and_locked_geometry(self):
        from agentic_build_v2.game_art_loop import validate_art_checkpoint

        # Empty 2D-only fallback is rejected when modeled Blender assets are required
        errs = validate_art_checkpoint({"assets": {}, "geometry": {}, "studies": []}, require_modeled=True)
        self.assertEqual(len(errs), 3)

        # Undrawn sprite or missing .blend geometry is rejected
        undrawn = validate_art_checkpoint(
            {
                "assets": {"galaxy": {"file": "web/assets/galaxy-sheet.png", "sha256": "a" * 64, "drawn": False}},
                "geometry": {"galaxy": "b" * 64},
                "studies": [{"path": "visual-evidence/first-pass/study-1.png", "label": "Galaxy"}],
            },
            require_modeled=True,
        )
        self.assertEqual(len(undrawn), 1)
        self.assertIn("NOT drawn", undrawn[0])

        # Valid drawn sprites + Blender geometry + study passes
        valid_rec = {
            "assets": {"galaxy": {"file": "web/assets/galaxy-sheet.png", "sha256": "a" * 64, "drawn": True}},
            "geometry": {"galaxy": "b" * 64},
            "studies": [{"path": "visual-evidence/first-pass/study-1.png", "label": "Galaxy"}],
        }
        self.assertEqual(validate_art_checkpoint(valid_rec, require_modeled=True), [])

        # Revision pass altering locked .blend geometry is rejected
        changed_geo = {**valid_rec, "geometry": {"galaxy": "c" * 64}}
        lock_errs = validate_art_checkpoint(
            changed_geo,
            require_modeled=True,
            prior_geometry={"galaxy": "b" * 64},
            lock_geometry=True,
        )
        self.assertEqual(len(lock_errs), 1)
        self.assertIn("modified approved", lock_errs[0])


if __name__ == "__main__":
    unittest.main()
