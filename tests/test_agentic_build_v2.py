"""Offline unit and end-to-end tests for the Option B workflow prototype (`agentic_build_v2`)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agentic_build_v2.config import Commands, Config, Limits, ModelProfile, PlannerResearchConfig, Sandbox, TwoModelRoles
from agentic_build_v2.engine import WorkflowRun
from agentic_build_v2.llm import ChatResponse, HttpLLMClient, LLMUsage, ScriptedLLMClient, ToolCall
from agentic_build_v2.plugins import BrowserAppPlugin
from agentic_build_v2.schemas import (
    AcceptanceCriterion,
    ArbitrationOutput,
    DiagnosisOutput,
    FileEntry,
    PlanAndContract,
    PlanCheckResult,
    PlanIssue,
    PlannerDocQueries,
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


class TestAgenticBuildV2(unittest.TestCase):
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
            structured_handlers={"tester": tester_handler},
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


if __name__ == "__main__":
    unittest.main()
