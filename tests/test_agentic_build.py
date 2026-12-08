"""CPU-only tests of the agentic build loop with scripted agents and a tiny Python project.

No model, OpenCode or Docker is used. Scripted agents edit the run workspace the
way a real session would; the host gates, scope checks, red check, loops,
arbitration, review and resume all run for real.
"""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from agentic_build import junit
from agentic_build.agents import OpenCodeAgent, ScriptedAgent, SessionResult, opencode_config, parse_events, Task
from agentic_build.config import Agent, Commands, Config, Limits, ModelProfile, Roles, Sandbox
from agentic_build.models import Endpoint, GpuArbiter, HyperQwenServer, OllamaServer, pinned_hyperqwen
from agentic_build.runner import DockerRunner
from agentic_build.workflow import Run

SPEC = """# Calculator
## Goal
A tiny calculator module.
## Files
- src/calc.py
## Public interface
`calc.add(a, b)` and `calc.divide(a, b)` in src/calc.py.
## Acceptance criteria
- AC-1: add(2, 3) returns 5.
- AC-2: divide(6, 3) returns 2.
- AC-3: divide(1, 0) raises ValueError.
"""
GOOD = "def add(a, b):\n    return a + b\n\n\ndef divide(a, b):\n    if b == 0:\n        raise ValueError('zero')\n    return a / b\n"
BUGGY = "def add(a, b):\n    return a + b\n\n\ndef divide(a, b):\n    return a / b if b else float('inf')\n"
DEV_TEST = ("import os, sys, unittest\nsys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))\n"
            "import calc\n\nclass Dev(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(calc.add(1, 1), 2)\n")
HEADER = ("import os, sys, unittest\nsys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))\n\n"
          "class Calc(unittest.TestCase):\n")
TEST_ADD = "    def test_add(self):\n        \"\"\"AC-1\"\"\"\n        from calc import add\n        self.assertEqual(add(2, 3), 5)\n\n"
TEST_DIV = "    def test_divide(self):\n        \"\"\"AC-2\"\"\"\n        from calc import divide\n        self.assertEqual(divide(6, 3), 2)\n\n"
TEST_ZERO = ("    def test_zero(self):\n        \"\"\"AC-3\"\"\"\n        from calc import divide\n"
             "        with self.assertRaises(ValueError):\n            divide(1, 0)\n\n")
WRONG_ZERO = ("    def test_zero(self):\n        \"\"\"AC-3\"\"\"\n        from calc import divide\n"
              "        with self.assertRaises(ZeroDivisionError):\n            divide(1, 0)\n\n")
VACUOUS = "    def test_always(self):\n        \"\"\"AC-1 smoke\"\"\"\n        self.assertTrue(True)\n\n"


def write(task, path, text):
    target = task.workspace / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def out(task, name, value):
    write(task, f".agentic/out/{name}", json.dumps(value))


def planner(task):
    write(task, "SPEC.md", SPEC)


def approve(task):
    out(task, "plan_check.json", {"approved": True, "issues": []})


def implementer(code=GOOD):
    def run(task):
        write(task, "src/calc.py", code)
        write(task, "tests/dev/test_dev.py", DEV_TEST)
        out(task, "done.json", {"summary": "built"})
    return run


def tester(*tests):
    def run(task):
        write(task, "tests/acceptance/test_calc.py", HEADER + "".join(tests))
        out(task, "done.json", {"summary": "suite"})
    return run


def reviewer(*rounds):
    queue = list(rounds)

    def run(task):
        out(task, "review.json", {"findings": queue.pop(0) if queue else []})
    return run


def repairer(*steps):
    queue = list(steps)

    def run(task):
        queue.pop(0)(task) if queue else None
    return run


def fix_code(task):
    write(task, "src/calc.py", GOOD)
    out(task, "done.json", {"summary": "fixed"})


def no_change(task):
    out(task, "done.json", {"summary": "tried"})


def base_scripts(**overrides):
    scripts = {"planner": planner, "plan_checker": approve, "implementer": implementer(), "tester":
               tester(TEST_ADD, TEST_DIV, TEST_ZERO), "repairer": repairer(fix_code), "reviewer": reviewer(),
               "arbiter": lambda task: out(task, "rulings.json", {"rulings": []})}
    scripts.update(overrides)
    return scripts


def config(lint=(), approve_plan=False, **limits):
    commands = Commands(build="{python} -m compileall -q src",
                        dev_tests="{python} -m unittest discover -s tests/dev -q",
                        acceptance="{python} .agentic/tools/junit_unittest.py tests/acceptance {junit}",
                        lint=list(lint))
    return Config(models={"m": ModelProfile(kind="scripted")}, roles=Roles(**{r: "m" for r in Roles.model_fields}),
                  commands=commands, sandbox=Sandbox(kind="local"), agent=Agent(kind="scripted"),
                  limits=Limits(**limits), approve_plan=approve_plan)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agentic-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def build(self, scripts, **settings):
        self.agent = ScriptedAgent(scripts)
        self.run_ = Run.create(self.tmp / "run", config(**settings), "Build a calculator", agent=self.agent)
        return self.run_.execute()

    def commits(self):
        return self.run_.workspace._git("log", "--format=%s").splitlines()[::-1]


class HappyPathTests(Base):
    def test_game_visuals_run_before_independent_tests_and_protect_the_spec_and_tests(self):
        def visual_pass(task):
            write(task, "assets/hud.css", ".hud { color: white }")
            write(task, "tests/dev/test_dev.py", "")
            write(task, "SPEC.md", "Changed specification")

        state = self.build(base_scripts(
            plan_checker=lambda task: out(task, "plan_check.json", {"approved": True, "is_game": True}),
            game_artist=visual_pass))
        self.assertEqual(self.agent.calls, ["planner", "plan_checker", "implementer", "game_artist", "tester", "reviewer"])
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(state["report"]["game_visuals"]["status"], "passed host checks")
        self.assertTrue((self.run_.workspace.path / "assets/hud.css").is_file())
        self.assertEqual((self.run_.workspace.path / "tests/dev/test_dev.py").read_text(), DEV_TEST)
        self.assertIn("AC-1", (self.run_.workspace.path / "SPEC.md").read_text())

    def test_regressing_game_visuals_restore_the_playable_revision(self):
        state = self.build(base_scripts(
            plan_checker=lambda task: out(task, "plan_check.json", {"approved": True, "is_game": True}),
            game_artist=lambda task: write(task, "src/calc.py", "invalid Python syntax")))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(state["game_visuals"]["status"], "restored implementation after failed host checks")
        self.assertEqual((self.run_.workspace.path / "src/calc.py").read_text(), GOOD)
        self.assertEqual(self.agent.calls.count("game_artist"), 1)

    def test_resume_game_visuals_rechecks_saved_art_without_repeating_model_turn(self):
        original = Run.own_gates
        def interrupt_visual_check(run, *args, **kwargs):
            if run.state.get("visuals_awaiting_gates"):
                raise RuntimeError("simulated gate interruption")
            return original(run, *args, **kwargs)

        with mock.patch.object(Run, "own_gates", interrupt_visual_check):
            state = self.build(base_scripts(
                plan_checker=lambda task: out(task, "plan_check.json", {"approved": True, "is_game": True}),
                game_artist=lambda task: write(task, "hud.css", "button { color: white }")))
        self.assertEqual(state["resume_at"], "game_visuals")
        candidate = state["visuals_awaiting_gates"]["candidate"]
        resumed = Run(self.tmp / "run", config(), agent=self.agent).execute()
        self.assertEqual(resumed["status"], "completed", resumed["stop_reason"])
        self.assertEqual(resumed["game_visuals"]["candidate"], candidate)
        self.assertEqual(self.agent.calls.count("game_artist"), 1)

    def test_clean_build_passes_every_step_once(self):
        state = self.build(base_scripts())
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(self.agent.calls, ["planner", "plan_checker", "implementer", "tester", "reviewer"])
        self.assertEqual(state["counters"]["repair"], 0)
        self.assertEqual(state["criteria"], ["AC-1", "AC-2", "AC-3"])
        report = json.loads((self.tmp / "run" / "report.json").read_text())
        self.assertTrue(report["gates"]["acceptance"]["passed"])
        self.assertEqual(report["gates"]["acceptance"]["tests"], 3)
        self.assertIn("Acceptance tests", self.commits())

    def test_dependency_folders_are_never_committed(self):
        def with_deps(task):
            implementer()(task)
            write(task, "node_modules/left-pad/index.js", "module.exports = 1")
        self.build(base_scripts(implementer=with_deps))
        tracked = self.run_.workspace._git("ls-files").splitlines()
        self.assertFalse(any(p.startswith("node_modules/") for p in tracked))
        self.assertTrue((self.run_.workspace.path / "node_modules/left-pad/index.js").exists())

    def test_red_check_runs_against_the_plan_not_the_implementation(self):
        # Tests import calc inside each test, so on the plan-only tree they all error: a valid suite.
        state = self.build(base_scripts())
        self.assertEqual(state["suite_size"], 3)
        events = [json.loads(l) for l in (self.tmp / "run" / "events.jsonl").read_text().splitlines()]
        self.assertTrue(any(e["kind"] == "red_check" and e["ok"] for e in events))


class LoopTests(Base):
    def test_failing_acceptance_goes_to_repair_then_back_to_testing(self):
        state = self.build(base_scripts(implementer=implementer(BUGGY)))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(state["counters"]["repair"], 1)
        self.assertEqual([h["failing"] for h in state["history"]], [1, 0])

    def test_repairer_edits_to_acceptance_tests_are_reverted(self):
        def cheat(task):
            write(task, "tests/acceptance/test_calc.py", HEADER + TEST_ADD + TEST_DIV)
            out(task, "done.json", {"summary": "deleted the failing test"})
        state = self.build(base_scripts(implementer=implementer(BUGGY), repairer=repairer(cheat, fix_code)))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(state["counters"]["repair"], 2)
        self.assertEqual(state["scope_violations"][0]["paths"], ["tests/acceptance/test_calc.py"])
        suite = (self.run_.workspace.path / "tests/acceptance/test_calc.py").read_text()
        self.assertIn("test_zero", suite)

    def test_tester_cannot_edit_application_code(self):
        def overreach(task):
            tester(TEST_ADD, TEST_DIV, TEST_ZERO)(task)
            write(task, "src/calc.py", "def add(a, b):\n    return 0\n")
        state = self.build(base_scripts(tester=overreach))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(state["scope_violations"][0]["role"], "tester")

    def test_no_progress_stops_with_a_report(self):
        state = self.build(base_scripts(implementer=implementer(BUGGY),
                                        repairer=repairer(no_change, no_change, no_change, no_change)),
                           no_progress_rounds=3)
        self.assertEqual(state["status"], "incomplete")
        self.assertIn("No progress for 3 repair rounds", state["stop_reason"])
        self.assertEqual(state["counters"]["repair"], 3)
        self.assertTrue((self.tmp / "run" / "report.md").read_text().startswith("# Build incomplete"))

    def test_repair_round_limit_is_a_hard_stop(self):
        state = self.build(base_scripts(implementer=implementer(BUGGY), repairer=repairer(no_change, no_change)),
                           repair_rounds=1, no_progress_rounds=5)
        self.assertEqual(state["status"], "incomplete")
        self.assertIn("Repair round limit", state["stop_reason"])


class TestValidityTests(Base):
    def test_vacuous_test_is_sent_back_to_the_tester(self):
        attempts = []

        def tester_once_vacuous(task):
            attempts.append(task.prompt)
            tests = (TEST_ADD, TEST_DIV, TEST_ZERO, VACUOUS) if len(attempts) == 1 else (TEST_ADD, TEST_DIV, TEST_ZERO)
            tester(*tests)(task)
        state = self.build(base_scripts(tester=tester_once_vacuous))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(len(attempts), 2)
        self.assertIn("pass or skip on an empty project", attempts[1])
        self.assertIn("test_always", attempts[1])

    def test_missing_criterion_coverage_is_sent_back(self):
        attempts = []

        def tester_missing(task):
            attempts.append(task.prompt)
            (tester(TEST_ADD, TEST_DIV) if len(attempts) == 1 else tester(TEST_ADD, TEST_DIV, TEST_ZERO))(task)
        state = self.build(base_scripts(tester=tester_missing))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertIn("AC-3", attempts[1])

    def test_dispute_upheld_as_test_wrong_goes_to_tester_then_retest(self):
        tester_prompts = []

        def tester_with_wrong_test(task):
            tester_prompts.append(task.prompt)
            tests = (TEST_ADD, TEST_DIV, WRONG_ZERO) if len(tester_prompts) == 1 else (TEST_ADD, TEST_DIV, TEST_ZERO)
            tester(*tests)(task)

        def dispute(task):
            out(task, "done.json", {"summary": "app follows SPEC", "disputes": [
                {"test": "Calc.test_zero", "reason": "SPEC AC-3 says ValueError"}]})

        def arbiter(task):
            out(task, "rulings.json", {"rulings": [{"test": "test_calc.Calc.test_zero", "ruling": "test_wrong",
                                                    "explanation": "AC-3 requires ValueError"}]})
        state = self.build(base_scripts(tester=tester_with_wrong_test, repairer=repairer(dispute), arbiter=arbiter))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(state["disputes"], {"test_calc.Calc.test_zero": 1})
        self.assertIn("ruled that these acceptance tests are wrong", tester_prompts[1])
        self.assertEqual(self.agent.calls.count("arbiter"), 1)

    def test_app_wrong_ruling_keeps_the_test_and_tells_the_repairer(self):
        repair_prompts = []

        def dispute_then_fix(task):
            repair_prompts.append(task.prompt)
            if len(repair_prompts) == 1:
                out(task, "done.json", {"summary": "", "disputes": [{"test": "Calc.test_zero", "reason": "inf is fine"}]})
            else:
                fix_code(task)

        def arbiter(task):
            out(task, "rulings.json", {"rulings": [{"test": "Calc.test_zero", "ruling": "app_wrong",
                                                    "explanation": "AC-3 is explicit"}]})
        state = self.build(base_scripts(implementer=implementer(BUGGY), repairer=dispute_then_fix, arbiter=arbiter),
                           no_progress_rounds=3)
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(state["upheld"], ["test_calc.Calc.test_zero"])
        self.assertIn("already ruled these tests correct", repair_prompts[1])


class PlanAndReviewTests(Base):
    def test_plan_blockers_go_back_to_the_planner(self):
        checks = []

        def checker(task):
            checks.append(1)
            out(task, "plan_check.json", {"approved": len(checks) > 1, "issues": [] if len(checks) > 1 else [
                {"severity": "blocker", "criterion": "AC-2", "problem": "Rounding unspecified", "suggestion": "Say exact"}]})
        plans = []

        def planner_recording(task):
            plans.append(task.prompt)
            planner(task)
        state = self.build(base_scripts(planner=planner_recording, plan_checker=checker))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(len(plans), 2)
        self.assertIn("Rounding unspecified", plans[1])

    def test_unresolved_plan_blockers_stop_before_building(self):
        reject = lambda task: out(task, "plan_check.json", {"approved": False, "issues": [
            {"severity": "blocker", "problem": "Unbuildable"}]})
        state = self.build(base_scripts(plan_checker=reject), plan_revisions=1)
        self.assertEqual(state["status"], "incomplete")
        self.assertNotIn("implementer", self.agent.calls)

    def test_review_findings_are_fixed_and_retested(self):
        major = [{"severity": "major", "file": "src/calc.py", "line": 1, "issue": "No docstring", "fix": "Add one"}]

        def fixer_or_repairer(task):
            text = (task.workspace / "src/calc.py").read_text()
            write(task, "src/calc.py", '"""Calculator."""\n' + text)
            out(task, "done.json", {"summary": "documented"})
        state = self.build(base_scripts(reviewer=reviewer(major, []), repairer=fixer_or_repairer))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(state["counters"]["review"], 2)
        self.assertEqual(state["counters"]["fix"], 1)
        self.assertEqual([h["failing"] for h in state["history"]], [0, 0])  # Retested after the fix

    def test_regression_from_a_review_fix_gets_fresh_repair_rounds(self):
        major = [{"severity": "major", "file": "src/calc.py", "issue": "Simplify divide"}]
        steps = []

        def repairer_steps(task):
            steps.append(task.title)
            if task.title == "Fix review findings":
                write(task, "src/calc.py", BUGGY)  # The fix breaks AC-3
            elif len([s for s in steps if s == "Repair"]) < 2:
                out(task, "done.json", {"summary": "not yet"})
            else:
                fix_code(task)
        state = self.build(base_scripts(reviewer=reviewer(major, []), repairer=repairer_steps), no_progress_rounds=2)
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(steps, ["Fix review findings", "Repair", "Repair"])

    def test_remaining_majors_after_review_rounds_make_the_build_incomplete(self):
        major = [{"severity": "major", "issue": "Still wrong"}]
        state = self.build(base_scripts(reviewer=reviewer(major, major, major), repairer=repairer(no_change, no_change)),
                           review_rounds=1)
        self.assertEqual(state["status"], "incomplete")
        self.assertIn("review finding", state["stop_reason"])

    def test_linter_failures_become_review_findings(self):
        lint = '{python} -c "import sys,pathlib; sys.exit(1 if \'TODO\' in pathlib.Path(\'src/calc.py\').read_text() else 0)"'

        def todo(task):
            implementer(GOOD + "# TODO\n")(task)

        def clean(task):
            write(task, "src/calc.py", GOOD)
            out(task, "done.json", {"summary": "removed TODO"})
        state = self.build(base_scripts(implementer=todo, repairer=repairer(clean)), lint=[lint])
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(state["counters"]["fix"], 1)

    def test_invalid_output_gets_one_fix_request(self):
        attempts = []

        def checker(task):
            attempts.append(task.title)
            if len(attempts) == 1:
                write(task, ".agentic/out/plan_check.json", "not json")
            else:
                approve(task)
        state = self.build(base_scripts(plan_checker=checker))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(attempts, ["Plan check", "Fix plan_check.json"])


class ControlTests(Base):
    def test_plan_approval_pauses_then_continues(self):
        state = self.build(base_scripts(), approve_plan=True)
        self.assertEqual(state["status"], "awaiting_approval")
        self.assertNotIn("implementer", self.agent.calls)
        run = Run(self.tmp / "run", config(approve_plan=True), agent=self.agent)
        run.approve_plan()
        state = run.execute()
        self.assertEqual(state["status"], "completed", state["stop_reason"])

    def test_crash_mid_step_resumes_from_the_last_commit(self):
        def crash(task):
            write(task, "src/partial.py", "half written")
            raise RuntimeError("OpenCode died")
        state = self.build(base_scripts(implementer=crash))
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["resume_at"], "implement")
        self.assertIn("OpenCode died", state["error"])
        agent = ScriptedAgent(base_scripts())
        run = Run(self.tmp / "run", config(), agent=agent)
        state = run.execute()
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertFalse((run.workspace.path / "src/partial.py").exists())
        self.assertEqual(agent.calls[0], "implementer")

    def test_wall_clock_limit_stops_the_run(self):
        ticks = iter(range(0, 100000, 100))
        self.agent = ScriptedAgent(base_scripts(implementer=implementer(BUGGY), repairer=repairer(no_change)))
        cfg = config(wall_clock_seconds=250, no_progress_rounds=9)
        self.run_ = Run.create(self.tmp / "run", cfg, "Build", agent=self.agent, clock=lambda: next(ticks))
        state = self.run_.execute()
        self.assertEqual(state["status"], "incomplete")
        self.assertIn("Wall-clock limit", state["stop_reason"])

    def test_session_and_format_retry_share_remaining_wall_clock(self):
        now = 0
        timeouts = []

        def plan(task):
            nonlocal now
            timeouts.append(task.timeout)
            now += 40
            return planner(task)

        def check(task):
            nonlocal now
            timeouts.append(task.timeout)
            if len(timeouts) == 2:
                now += 18
                return "Missing verdict"
            now += 2
            return '{"approved": true, "issues": []}'

        agent = ScriptedAgent(base_scripts(planner=plan, plan_checker=check))
        cfg = config(wall_clock_seconds=60, session_timeout_seconds=45)
        self.run_ = Run.create(self.tmp / "run", cfg, "Build", agent=agent, clock=lambda: now)
        state = self.run_.execute()
        self.assertEqual(timeouts, [45, 20, 2])
        self.assertEqual(state["status"], "incomplete")
        self.assertIn("Wall-clock limit", state["stop_reason"])


class AdapterTests(unittest.TestCase):
    def test_gpu_arbiter_stops_before_starting_another_model(self):
        log = []

        class Fake:
            def __init__(self, name):
                self.name = name

            def activate(self):
                log.append(("start", self.name))
                return Endpoint("http://x/v1", self.name, None)

            def deactivate(self):
                log.append(("stop", self.name))

            def close(self):
                log.append(("close", self.name))
        arbiter = GpuArbiter({"qwen": Fake("qwen"), "gemma": Fake("gemma")})
        arbiter.ensure("qwen"); arbiter.ensure("qwen"); arbiter.ensure("gemma"); arbiter.close()
        self.assertEqual(log, [("start", "qwen"), ("stop", "qwen"), ("start", "gemma"), ("close", "qwen"), ("close", "gemma")])

    def test_hyperqwen_profiles_share_one_container_across_reasoning_levels(self):
        from agentic_build.models import make_servers
        models = {"hq-xhigh": ModelProfile(kind="hyperqwen", reasoning_effort="xhigh"),
                  "hq-medium": ModelProfile(kind="hyperqwen", reasoning_effort="medium"),
                  "gemma": ModelProfile(kind="ollama", model="gemma4:31b-iq4_xs", base_url="http://127.0.0.1:11434")}
        servers = make_servers(models, models, "run1")
        self.assertIs(servers["hq-xhigh"], servers["hq-medium"])
        starts = []
        servers["hq-xhigh"].activate = lambda: starts.append(1) or Endpoint("u", "qwen3.8-27b", None)
        arbiter = GpuArbiter(servers)
        arbiter.ensure("hq-medium"); arbiter.ensure("hq-xhigh")
        self.assertEqual(len(starts), 1)

    def test_hyperqwen_uses_the_pinned_profile_and_keeps_the_key_out_of_argv(self):
        calls = []

        def docker(*args, env=None, timeout=None):
            calls.append((args, env))
            return "" if args[0] == "ps" else "running"

        def http(url, key=None, timeout=None, **_):
            return {"data": [{"id": "qwen3.8-27b"}]}
        profile = ModelProfile(kind="hyperqwen", reasoning_effort="xhigh", context=98304, output_tokens=65536)
        server = HyperQwenServer("hyperqwen", profile, "run123456789", docker=docker, http=http, sleep=lambda _: None)
        endpoint = server.activate()
        create = next(args for args, _ in calls if args[0] == "create")
        pinned = pinned_hyperqwen()
        self.assertIn(pinned["image"], create)
        self.assertTrue(pinned["image"].startswith("ghcr.io/syv-ai/hyperqwen@sha256:"))
        self.assertIn("MODEL=/app/models/Qwen3.8-27B-W4A16-AutoRound-fast", create)
        self.assertIn("MAX_LEN=98304", create)
        self.assertNotIn(server.key, " ".join(create))
        self.assertEqual(endpoint.model_id, "qwen3.8-27b")
        self.assertEqual(endpoint.api_key_env, HyperQwenServer.KEY_ENV)

    def test_starting_hyperqwen_unloads_ollama_first(self):
        order = []

        def ollama_http(url, method="GET", body=None, **_):
            order.append(("ollama", url.rsplit("/", 1)[-1], (body or {}).get("keep_alive")))
            return {"models": [{"name": "gemma4:31b-iq4_xs"}]} if url.endswith("/api/ps") else {}
        gemma = OllamaServer("gemma", ModelProfile(kind="ollama", model="gemma4:31b-iq4_xs",
                                                   base_url="http://127.0.0.1:11434"), http=ollama_http)

        def docker(*args, **_):
            order.append(("docker", args[0]))
            return "" if args[0] == "ps" else "running"
        qwen = HyperQwenServer("hyperqwen", ModelProfile(kind="hyperqwen"), "run1", docker=docker,
                               http=lambda *a, **k: {"data": [{"id": "qwen3.8-27b"}]}, sleep=lambda _: None)
        GpuArbiter({"gemma": gemma, "hyperqwen": qwen}).ensure("hyperqwen")
        self.assertEqual(order[:2], [("ollama", "ps", None), ("ollama", "generate", 0)])
        self.assertIn(("docker", "start"), order)

    def test_opencode_permissions_match_each_role(self):
        run = Run.__new__(Run)
        run.config = config()
        tester_edit, _ = run.edit_scope("tester")
        builder_edit, builder_allowed = run.edit_scope("builder")
        self.assertEqual(tester_edit["*"], "deny")
        self.assertEqual(tester_edit["tests/acceptance/**"], "allow")
        self.assertEqual(builder_edit["tests/acceptance/**"], "deny")
        self.assertFalse(builder_allowed("tests/acceptance/test_x.py"))
        self.assertTrue(builder_allowed("src/app.py"))
        profile = ModelProfile(kind="hyperqwen", reasoning_effort="xhigh", context=98304, output_tokens=65536)
        task = Task(role="implementer", title="t", prompt="p", workspace=Path("."), edit=builder_edit, bash=True,
                    timeout=10, steps=50, transcript=Path("t"), profile_name="hyperqwen", profile=profile,
                    endpoint=Endpoint("http://agentic-hyperqwen:18031/v1", "qwen3.8-27b", "AGENTIC_HYPERQWEN_KEY"))
        value = opencode_config(task)
        provider = value["provider"]["agentic"]
        self.assertEqual(provider["models"]["hyperqwen"]["id"], "qwen3.8-27b")
        self.assertEqual(provider["options"]["apiKey"], "{env:AGENTIC_HYPERQWEN_KEY}")
        self.assertEqual(provider["models"]["hyperqwen"]["options"], {"reasoningEffort": "xhigh"})
        self.assertEqual(provider["models"]["hyperqwen"]["limit"], {"context": 98304, "output": 65536})
        self.assertEqual(value["permission"]["bash"], "allow")
        self.assertTrue(value["compaction"]["auto"])
        root_permissions = opencode_config(task, "work")["permission"]
        self.assertEqual(root_permissions["edit"]["*"], "deny")
        self.assertEqual(root_permissions["edit"]["work/*"], "allow")
        self.assertEqual(root_permissions["edit"]["work/tests/acceptance/**"], "deny")
        self.assertEqual(root_permissions["read"]["work/.git/**"], "deny")
        task.edit = tester_edit
        edit = opencode_config(task, "work")["permission"]["edit"]
        self.assertEqual(edit["work/tests/acceptance/**"], "allow")
        self.assertNotIn("tests/acceptance/**", edit)
        run.config.sandbox = Sandbox(kind="docker", image="verifier", opencode_binary="/tools/opencode")
        argv, _ = OpenCodeAgent(run.config, "probe").argv(task)
        self.assertEqual(argv[argv.index("verifier") - 1:argv.index("verifier") + 2],
                         ["--entrypoint=/usr/local/bin/opencode", "verifier", "run"])

    def test_session_events_need_a_normal_stop(self):
        stop = '{"type":"step_finish","sessionID":"s","part":{"reason":"stop"}}'
        length = '{"type":"step_finish","sessionID":"s","part":{"reason":"length"}}'
        self.assertTrue(parse_events(stop).ok)
        self.assertFalse(parse_events(length).ok)
        self.assertFalse(parse_events('{"type":"error","error":{"name":"x"}}\n' + stop).ok)
        self.assertFalse(parse_events("plain text").ok)

    def test_docker_gates_have_no_network_by_default(self):
        runner = DockerRunner(Sandbox(kind="docker", image="example/image@sha256:" + "a" * 64))
        argv = runner.argv("{python} -m unittest", Path("/tmp/ws"))
        self.assertIn("--network=none", argv)
        self.assertEqual(argv[-4:-1], ["--entrypoint=sh", runner.sandbox.image, "-c"])
        self.assertEqual(argv[-1], "python3 -m unittest")

    def test_junit_reader_reports_failures_errors_and_skips(self):
        path = Path(tempfile.mkdtemp()) / "j.xml"
        self.addCleanup(shutil.rmtree, path.parent)
        path.write_text('<testsuite><testcase classname="m.C" name="a"/><testcase classname="m.C" name="b">'
                        '<failure message="boom">trace</failure></testcase><testcase classname="m.C" name="c">'
                        '<error message="err"/></testcase><testcase classname="m.C" name="d"><skipped/></testcase></testsuite>')
        results = junit.read(path)
        self.assertEqual([c.id for c in results.failing], ["m.C.b", "m.C.c"])
        self.assertEqual([c.id for c in results.skipped], ["m.C.d"])
        self.assertIsNone(junit.read(path.parent / "missing.xml"))



FIXTURES = Path(__file__).resolve().parent / "fixtures" / "agentic_build"
FENCED_SPEC = "Here is the specification.\n\n```markdown\n" + SPEC + "\nUsage:\n```bash\npython -m calc\n```\n```\n"


def reply(value):
    """A scripted session whose final message is `value` (JSON-encoded unless it is already text)."""
    return lambda task: value if isinstance(value, str) else json.dumps(value)


class ReplyContractTests(Base):
    """Documents and verdicts come from the final reply; the host writes the files (wordfreq-1 regression)."""

    def spec_at_head(self):
        return self.run_.workspace._git("show", "HEAD:SPEC.md")

    def test_replayed_wordfreq_planner_reply_becomes_spec_md(self):
        recorded = parse_events((FIXTURES / "wordfreq-1-planner.jsonl").read_text(encoding="utf-8"))
        self.assertTrue(recorded.ok)
        block = reply({"approved": False, "issues": [{"severity": "blocker", "problem": "Stop here"}]})
        state = self.build(base_scripts(planner=lambda task: recorded.reply, plan_checker=block), plan_revisions=0)
        self.assertEqual(state["criteria"], [f"AC-{n}" for n in range(1, 11)])
        self.assertEqual(self.agent.calls, ["planner", "plan_checker"])
        spec = self.spec_at_head()
        self.assertTrue(spec.startswith("# SPEC.md\n\n## 1. Goal"))
        self.assertNotIn("```markdown", spec)
        self.assertIn("## 6. Non-goals", spec)
        self.assertEqual(state["counters"]["output_fixes"], 0)
        self.assertIn("still had 1 blocker", state["stop_reason"])

    def test_whole_build_with_replies_instead_of_output_files(self):
        state = self.build(base_scripts(planner=reply(FENCED_SPEC),
                                        plan_checker=reply("Looks buildable.\n```json\n{\"approved\": true, \"issues\": []}\n```"),
                                        reviewer=reply({"findings": []})))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        spec = self.spec_at_head()
        self.assertTrue(spec.startswith("# Calculator"))
        self.assertIn("```bash\npython -m calc\n```", spec)  # An inner fence survives unwrapping
        self.assertNotIn("Here is the specification", spec)
        self.assertEqual(state["criteria"], ["AC-1", "AC-2", "AC-3"])

    def test_spec_reply_without_criteria_is_retried_with_the_previous_reply(self):
        prompts_seen = []

        def planner_session(task):
            prompts_seen.append(task.prompt)
            return "I will write the spec now." if len(prompts_seen) == 1 else FENCED_SPEC
        state = self.build(base_scripts(planner=planner_session), plan_revisions=0)
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(len(prompts_seen), 2)
        self.assertIn("no acceptance criteria", prompts_seen[1])
        self.assertIn("I will write the spec now.", prompts_seen[1])
        self.assertEqual(state["counters"]["plan"], 1)  # The format retry did not use a plan revision
        self.assertEqual(state["counters"]["output_fixes"], 1)

    def test_planner_that_never_gives_a_spec_stops_before_building(self):
        state = self.build(base_scripts(planner=reply("Sure, here is a summary of the plan.")))
        self.assertEqual(state["status"], "incomplete")
        self.assertIn("did not produce a SPEC.md", state["stop_reason"])
        self.assertEqual(self.agent.calls, ["planner", "planner"])
        self.assertNotIn("implementer", self.agent.calls)

    def test_revision_without_criteria_does_not_reuse_the_old_spec(self):
        plans = []

        def planner_session(task):
            plans.append(1)
            return FENCED_SPEC if len(plans) == 1 else "I agree with the checker."
        block = reply({"approved": False, "issues": [{"severity": "blocker", "problem": "Rounding"}]})
        state = self.build(base_scripts(planner=planner_session, plan_checker=block), plan_revisions=1)
        self.assertEqual(state["status"], "incomplete")
        self.assertIn("did not produce a SPEC.md", state["stop_reason"])
        self.assertEqual(self.agent.calls, ["planner", "plan_checker", "planner", "planner"])

    def test_spec_written_with_a_tool_is_still_accepted(self):
        state = self.build(base_scripts(planner=lambda task: planner(task) or "Done, SPEC.md is written."))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(self.spec_at_head(), SPEC)

    def test_planner_writes_outside_spec_are_reverted(self):
        def planner_session(task):
            write(task, "src/calc.py", GOOD)
            return FENCED_SPEC
        state = self.build(base_scripts(planner=planner_session))
        self.assertEqual(state["scope_violations"][0], {"role": "planner", "paths": ["src/calc.py"]})

    def test_invalid_verdict_reply_is_retried_with_the_task_and_previous_reply(self):
        sessions = []

        def reviewer_session(task):
            sessions.append(task)
            if len(sessions) == 1:
                return "The code looks fine overall, no real problems."
            return json.dumps({"findings": []})
        state = self.build(base_scripts(reviewer=reviewer_session))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual([t.title for t in sessions], ["Code review", "Fix review.json"])
        retry = sessions[1].prompt
        self.assertIn("You are the code reviewer", retry)
        self.assertIn("The code looks fine overall", retry)
        self.assertIn("contains no JSON object for review.json", retry)
        self.assertEqual(state["counters"]["output_fixes"], 1)

    def test_review_findings_in_a_reply_are_fixed_and_retested(self):
        major = {"severity": "major", "file": "src/calc.py", "line": 1, "issue": "No docstring", "fix": "Add one"}
        rounds = [[major], []]
        state = self.build(base_scripts(reviewer=lambda task: "```json\n" + json.dumps({"findings": rounds.pop(0)}) + "\n```"))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(state["counters"]["fix"], 1)

    def test_repairer_dispute_in_its_reply_reaches_the_arbiter(self):
        def repair_session(task):
            return json.dumps({"summary": "kept", "disputes": [{"test": "test_zero", "reason": "SPEC says ValueError"}]})
        rulings = reply({"rulings": [{"test": "test_zero", "ruling": "test_wrong", "explanation": "Use ValueError"}]})
        fixed = []

        def tester_session(task):
            if "arbiter ruled" in task.prompt:
                fixed.append(1)
                return tester(TEST_ADD, TEST_DIV, TEST_ZERO)(task)
            return tester(TEST_ADD, TEST_DIV, WRONG_ZERO)(task)
        state = self.build(base_scripts(repairer=repair_session, arbiter=rulings, tester=tester_session))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(fixed, [1])

    def test_malformed_dispute_gets_a_format_retry_in_the_same_repair_round(self):
        replies = iter([{"disputes": ["test_zero: expected ValueError"]},
                        {"disputes": [{"test": "test_zero", "reason": "Expected ValueError"}]}])

        def repair_session(task):
            return json.dumps(next(replies))

        def test_session(task):
            expected = TEST_ZERO if "arbiter ruled" in task.prompt else WRONG_ZERO
            tester(TEST_ADD, TEST_DIV, expected)(task)

        ruling = reply({"rulings": [{"test": "test_zero", "ruling": "test_wrong", "explanation": "Use ValueError"}]})
        state = self.build(base_scripts(tester=test_session, repairer=repair_session, arbiter=ruling))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(state["counters"]["repair"], 1)
        self.assertEqual(state["counters"]["output_fixes"], 1)
        self.assertEqual(sum(state["disputes"].values()), 1)


class ReplyParsingTests(unittest.TestCase):
    def test_wrong_review_shape_cannot_become_an_empty_review(self):
        from agentic_build import outputs
        bad = ['{}', '{"issue": "Incorrect result"}', '[{"findings": []}]',
               'Current review:\n```json\n[{"severity": "low", "issue": "Large input"}]\n```']
        for text in bad:
            with self.subTest(text=text), self.assertRaises(outputs.OutputError):
                outputs.parse_reply(text, "review.json")
        self.assertEqual(outputs.parse_reply('{"findings": []}', "review.json").findings, [])

    def test_final_reply_is_the_last_turn_with_text(self):
        events = [
            {"type": "step_start", "part": {"id": "s1"}},
            {"type": "text", "part": {"id": "t1", "text": "Let me look."}},
            {"type": "tool_use", "part": {"tool": "read"}},
            {"type": "step_finish", "part": {"reason": "tool-calls"}},
            {"type": "step_start", "part": {"id": "s2"}},
            {"type": "text", "part": {"id": "t2", "text": "{\"appr"}},
            {"type": "text", "part": {"id": "t2", "text": "{\"approved\": true}"}},
            {"type": "step_finish", "part": {"reason": "stop"}},
            {"type": "step_start", "part": {"id": "s3"}},
            {"type": "step_finish", "part": {"reason": "stop"}},
        ]
        result = parse_events("\n".join(json.dumps(e) for e in events))
        self.assertTrue(result.ok)
        self.assertEqual(result.reply, "{\"approved\": true}")

    def test_document_and_json_extraction(self):
        from agentic_build import outputs
        self.assertEqual(outputs.document("Plan below.\n# Title\nAC-1 x"), "# Title\nAC-1 x\n")
        self.assertEqual(outputs.document("```\n# Title\n```"), "# Title\n")
        self.assertEqual(outputs.document("# Only\nbody"), "# Only\nbody\n")
        self.assertTrue(outputs.parse_reply("{\"approved\": true}", "plan_check.json").approved)
        self.assertEqual(outputs.parse_reply("Done:\n```json\n{\"findings\": []}\n```\nBye", "review.json").findings, [])
        self.assertEqual(outputs.parse_reply("Result {\"rulings\": []} end", "rulings.json").rulings, [])
        with self.assertRaises(outputs.OutputError):
            outputs.parse_reply("{\"approved\": \"perhaps\"}", "plan_check.json")
        with self.assertRaises(outputs.OutputError):
            outputs.parse_reply("", "review.json")


class OllamaContextTests(Base):
    def ollama(self, context_length):
        calls = []

        def http(url, method="GET", body=None, **_):
            calls.append((url.rsplit("/", 1)[-1], body))
            if url.endswith("/api/ps"):
                entry = {"name": "gemma4:31b-iq4_xs", "model": "gemma4:31b-iq4_xs"}
                if context_length is not None:
                    entry["context_length"] = context_length
                return {"models": [entry]}
            return {"done": True}
        profile = ModelProfile(kind="ollama", model="gemma4:31b-iq4_xs", base_url="http://127.0.0.1:11434",
                               agent_base_url="http://host.docker.internal:11434", context=32768)
        return OllamaServer("gemma-31b", profile, http=http), calls

    def test_activation_loads_the_model_and_accepts_enough_context(self):
        server, calls = self.ollama(32768)
        endpoint = server.activate()
        self.assertEqual(calls[0], ("generate", {"model": "gemma4:31b-iq4_xs", "stream": False}))
        self.assertEqual(endpoint.agent_base_url, "http://host.docker.internal:11434/v1")
        self.assertEqual(server.loaded_context, 32768)

    def test_smaller_loaded_context_fails_before_any_session(self):
        from agentic_build.models import ContextTooSmall
        server, _ = self.ollama(8192)
        with self.assertRaisesRegex(ContextTooSmall, "8192-token context.*declares 32768"):
            server.activate()
        self.agent = ScriptedAgent(base_scripts())
        self.run_ = Run.create(self.tmp / "run", config(), "Build a calculator", agent=self.agent,
                               servers={"m": self.ollama(8192)[0]})
        state = self.run_.execute()
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["resume_at"], "plan")
        self.assertIn("ContextTooSmall", state["error"])
        self.assertEqual(self.agent.calls, [])

    def test_unreported_context_is_a_logged_warning(self):
        server, _ = self.ollama(None)
        log = []
        GpuArbiter({"g": server}, lambda kind, data: log.append((kind, data))).ensure("g")
        self.assertIsNone(log[-1][1]["loaded_context"])
        self.assertIn("could not be checked", log[-1][1]["warning"])


class ReportTests(Base):
    def test_markdown_report_has_the_final_gate_table(self):
        self.build(base_scripts())
        text = (self.run_.dir / "report.md").read_text(encoding="utf-8")
        self.assertIn("## Final gates", text)
        self.assertIn("| acceptance | pass |", text)
        self.assertIn("| own gates | pass |", text)

    def test_stopped_report_says_no_gates_ran(self):
        self.build(base_scripts(planner=reply("No spec today.")))
        self.assertIn("No final gates ran", (self.run_.dir / "report.md").read_text(encoding="utf-8"))



def _event(kind, **part):
    return json.dumps({"type": kind, "sessionID": "s", "part": part})


ANSWER_THEN_COMPACTION = [
    _event("step_start"), _event("tool_use", tool="read", state={"status": "completed"}),
    _event("step_finish", reason="tool-calls"),
    _event("step_start"), _event("text", id="a", text='{"findings": []}'), _event("step_finish", reason="stop"),
    _event("step_start"), _event("text", id="s", text="## Objective\n- Review the project"),
    _event("step_finish", reason="stop"),
    _event("text", id="c", text="Continue if you have next steps, or stop and ask for clarification.",
           synthetic=True, metadata={"compaction_continue": True}),
]


class CompactionTests(Base):
    """OpenCode compacting a session after the answer must not replace the answer (wordfreq-2 regression)."""

    def recorded(self):
        return (FIXTURES / "wordfreq-2-reviewer-compaction.jsonl").read_text(encoding="utf-8")

    def test_recorded_review_keeps_the_verdict_given_before_compaction(self):
        from agentic_build import outputs
        result = parse_events(self.recorded())
        self.assertEqual(result.compactions, 1)
        self.assertIn("unable to use the `edit` and `write` tools", result.reply)  # What the model did afterwards
        self.assertFalse(any(a.startswith("## Objective") for a in result.answers))  # The summary is not an answer
        review = outputs.read(self.tmp, "review.json", result.reply, result.answers)
        self.assertEqual([f.severity for f in review.findings], ["major", "minor"])

    def test_watch_stops_at_the_continuation_after_an_answer(self):
        from agentic_build.agents import CompactionWatch
        watch, stopped_at = CompactionWatch(), None
        lines = self.recorded().splitlines()
        for index, line in enumerate(lines):
            if watch.feed(json.loads(line)):
                stopped_at = index
                break
        self.assertIsNotNone(stopped_at)
        cut = parse_events("\n".join(lines[:stopped_at + 1]))
        self.assertTrue(cut.reply.startswith("```json\n{\n  \"findings\""))
        self.assertFalse(any(json.loads(l).get("part", {}).get("tool") in ("edit", "write") for l in lines[:stopped_at]))

    def test_mid_task_compaction_is_left_alone(self):
        from agentic_build.agents import CompactionWatch
        events = [_event("step_start"), _event("step_finish", reason="tool-calls"),
                  _event("step_start"), _event("text", id="s", text="summary"), _event("step_finish", reason="stop"),
                  _event("text", id="c", text="Continue", synthetic=True, metadata={"compaction_continue": True})]
        watch = CompactionWatch()
        self.assertFalse(any(watch.feed(json.loads(e)) for e in events))
        result = parse_events("\n".join(events + [_event("step_start"), _event("text", id="d", text="Done."),
                                                  _event("step_finish", reason="stop")]))
        self.assertEqual(result.reply, "Done.")
        self.assertEqual(result.answers, [])

    def fake_opencode(self, lines, then_sleep):
        script = self.tmp / "fake-opencode"
        script.write_text("#!/usr/bin/env python3\nimport sys, time\nsys.stdin.read()\n"
                          f"for line in {lines!r}:\n    print(line, flush=True)\n    time.sleep(0.05)\n"
                          f"time.sleep({then_sleep})\nprint({_event('step_start')!r}, flush=True)\n"
                          f"print({_event('text', id='late', text='I will now edit the code.')!r}, flush=True)\n"
                          f"print({_event('step_finish', reason='stop')!r}, flush=True)\n")
        script.chmod(0o755)
        cfg = config()
        cfg.agent.executable = str(script)
        workspace = self.tmp / "ws"
        workspace.mkdir()
        task = Task(role="reviewer", title="Code review", prompt="review", workspace=workspace, edit={"*": "deny"},
                    bash=False, timeout=60, steps=10, transcript=self.tmp / "t.jsonl", profile_name="m",
                    profile=ModelProfile(kind="ollama", model="g", base_url="http://127.0.0.1:1"), endpoint=Endpoint("http://127.0.0.1:1/v1", "g", None))
        return OpenCodeAgent(cfg, "run").run(task)

    @unittest.skipIf(os.name == "nt", "uses a POSIX script as a stand-in for OpenCode")
    def test_live_session_is_stopped_after_answer_and_compaction(self):
        result = self.fake_opencode(ANSWER_THEN_COMPACTION, then_sleep=30)
        self.assertTrue(result.stopped_after_answer)
        self.assertTrue(result.ok, result.reason)
        self.assertLess(result.seconds, 15)
        self.assertEqual(result.reply, '{"findings": []}')

    @unittest.skipIf(os.name == "nt", "uses a POSIX script as a stand-in for OpenCode")
    def test_live_session_without_compaction_runs_to_its_end(self):
        result = self.fake_opencode(ANSWER_THEN_COMPACTION[:6], then_sleep=0)
        self.assertFalse(result.stopped_after_answer)
        self.assertEqual(result.reply, "I will now edit the code.")
        self.assertEqual(result.answers, ['{"findings": []}'])

    def test_timeout_counts_finished_turns_and_compactions_without_accepting_partial_text(self):
        import sys
        from unittest.mock import patch

        events = ANSWER_THEN_COMPACTION[:3] + ANSWER_THEN_COMPACTION[6:] + [
            _event("step_start"), _event("text", id="partial", text="Work in progress")]
        script = f"import time; print({chr(10).join(events)!r}, flush=True); time.sleep(30)"
        agent = OpenCodeAgent(config(), "timeout")
        task = Task(role="implementer", title="Build", prompt="Build", workspace=self.tmp, edit={},
                    bash=False, timeout=2, steps=10, transcript=self.tmp / "timeout.jsonl")
        with patch.object(agent, "argv", return_value=([sys.executable, "-u", "-c", script], None)):
            result = agent.run(task)
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "session timed out")
        self.assertEqual((result.steps, result.compactions), (2, 1))
        self.assertFalse(result.stopped_after_answer)
        self.assertEqual(result.reply, "")
        self.assertFalse(result.answers)

    def test_workflow_uses_an_answer_given_before_compaction(self):
        late = "I cannot edit these files. Should I give the fixes another way?"
        review = SessionResult(True, "final step ended with stop", 9, reply=late,
                               answers=['```json\n{"findings": []}\n```'], compactions=1)
        state = self.build(base_scripts(reviewer=lambda task: review))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(state["counters"]["output_fixes"], 0)

    def test_planner_answer_before_compaction_is_saved(self):
        planned = SessionResult(True, "answered", 3, reply="## Objective\nsummary text", answers=[FENCED_SPEC],
                                compactions=1, stopped_after_answer=True)
        state = self.build(base_scripts(planner=lambda task: planned))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertTrue(self.run_.workspace._git("show", "HEAD~0:SPEC.md").startswith("# Calculator"))

    def test_resumed_sessions_do_not_overwrite_transcripts(self):
        names = []
        self.agent = ScriptedAgent(base_scripts(planner=lambda task: names.append(task.transcript.name) or planner(task)))
        self.run_ = Run.create(self.tmp / "run", config(), "Build a calculator", agent=self.agent)
        sessions = self.run_.dir / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        (sessions / "001-planner.jsonl").write_text("earlier transcript", encoding="utf-8")
        self.run_.execute()
        self.assertEqual(names, ["002-planner.jsonl"])
        self.assertEqual((sessions / "001-planner.jsonl").read_text(encoding="utf-8"), "earlier transcript")



class TrailingVerdictTests(Base):
    """A verdict after prose that contains braces is still read (wordfreq-3 regression)."""

    def recorded(self, name):
        return parse_events((FIXTURES / name).read_text(encoding="utf-8"))

    def test_recorded_plan_checks_with_prose_before_the_verdict(self):
        from agentic_build import outputs
        for name in ("wordfreq-3-plan-check-prose.jsonl", "wordfreq-3-plan-check-retry.jsonl"):
            with self.subTest(name=name):
                result = self.recorded(name)
                self.assertIn("src/wordfreq/{__init__,__main__,core}.py", result.reply)  # The brace that broke parsing
                check = outputs.parse_reply(result.reply, "plan_check.json")
                self.assertTrue(check.approved)
                self.assertEqual([i.severity for i in check.issues], ["minor", "minor", "minor"])
                self.assertEqual([i.criterion for i in check.issues], ["AC-7", "AC-3", "AC-5"])

    def test_last_top_level_value_is_the_verdict(self):
        from agentic_build import outputs
        example_then_verdict = ('An empty review looks like {"findings": []}, but here:\n'
                                '{"findings": [{"severity": "minor", "issue": "Naming", "fix": "Rename"}]}')
        self.assertEqual(len(outputs.parse_reply(example_then_verdict, "review.json").findings), 1)
        self.assertTrue(outputs.parse_reply("Paths like a/{b,c}.py are fine. [AC-1] ok.\n```json\n"
                                            '{"approved": true, "issues": []}\n```\nThanks.', "plan_check.json").approved)
        self.assertEqual(outputs.top_level_json('x {"a": {"b": 1}} [1, {"c": 2}] {bad}'), [{"a": {"b": 1}}, [1, {"c": 2}]])

    def test_wrong_shaped_last_value_is_not_rescued(self):
        from agentic_build import outputs
        bad = ['Here: {"findings": []} and finally [{"findings": []}]',  # Earlier valid value, wrong-shaped last one
               'Wrapped: {"review": {"findings": []}}',  # Inner object of a wrapper
               'Checked {"approved": true, "issues": []} then {"approved": "perhaps"}',
               'No JSON here, only src/{a,b}.py']
        for text in bad:
            with self.subTest(text=text), self.assertRaises(outputs.OutputError):
                outputs.parse_reply(text, "review.json" if "findings" in text or "review" in text else "plan_check.json")

    def test_plan_check_after_prose_reaches_implementation(self):
        prose = ("The SPEC covers the request; files go in `src/calc/{__init__,core}.py`.\n"
                 + json.dumps({"approved": True, "issues": [{"severity": "minor", "problem": "Wording"}]}))
        state = self.build(base_scripts(plan_checker=reply(prose)))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(state["counters"]["output_fixes"], 0)

    def test_format_retry_asks_for_bare_json(self):
        from agentic_build import prompts
        self.assertIn("Begin your final message with `{` and end it with `}`",
                      prompts.fix_output("plan_check.json", "bad", "prose", "task"))

    def test_plan_checker_is_given_every_allowed_severity(self):
        from typing import get_args
        from agentic_build import outputs

        def check(task):
            for severity in get_args(outputs.PlanIssue.model_fields["severity"].annotation):
                self.assertIn(f"`{severity}`", task.prompt)
            return json.dumps({"approved": True, "issues": [{"severity": "minor", "problem": "Wording"}]})

        state = self.build(base_scripts(plan_checker=check))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(state["counters"]["output_fixes"], 0)



class PlanRevisionTests(Base):
    """Revisions start from the current spec, may answer blockers, and are checked for regressions (snake-1)."""

    def run_plan(self, planner_replies, checker_replies, plan_revisions=2):
        planner_prompts, checker_prompts = [], []

        def planner_session(task):
            planner_prompts.append(task.prompt)
            return planner_replies[min(len(planner_prompts), len(planner_replies)) - 1]

        def checker_session(task):
            checker_prompts.append(task.prompt)
            value = checker_replies[min(len(checker_prompts), len(checker_replies)) - 1]
            return value if isinstance(value, (str, SessionResult)) else json.dumps(value)
        state = self.build(base_scripts(planner=planner_session, plan_checker=checker_session),
                           plan_revisions=plan_revisions)
        return state, planner_prompts, checker_prompts

    BLOCK = {"approved": False, "issues": [{"severity": "blocker", "criterion": "AC-3", "problem": "Which error?"}]}
    APPROVE = {"approved": True, "issues": []}

    def test_revision_prompt_contains_the_current_spec(self):
        _, planner_prompts, _ = self.run_plan([SPEC, SPEC], [self.BLOCK, self.APPROVE])
        self.assertEqual(len(planner_prompts), 2)
        self.assertNotIn("This is a revision", planner_prompts[0])
        self.assertIn("This is a revision. The current SPEC.md is:\n<<<\n# Calculator", planner_prompts[1])
        self.assertIn("- AC-3: divide(1, 0) raises ValueError.", planner_prompts[1])
        self.assertIn("change only what the blockers require", planner_prompts[1])

    def test_recorded_snake_spec_is_inlined_whole(self):
        from agentic_build import prompts
        snake = (FIXTURES / "snake-1-spec-v3.md").read_text(encoding="utf-8")
        prompt = prompts.plan(config(), "Build Snake", [self.BLOCK["issues"][0] | {"suggestion": ""}], None, snake)
        self.assertIn(snake.strip(), prompt)
        self.assertNotIn("[... truncated]", prompt)

    def test_planner_responses_are_removed_from_spec_and_shown_to_the_checker(self):
        answered = SPEC + "\n## Responses to plan check\n- AC-3: SPEC already says ValueError; no change needed.\n"
        state, _, checker_prompts = self.run_plan([SPEC, answered], [self.BLOCK, self.APPROVE])
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        spec = self.run_.workspace._git("show", "HEAD:SPEC.md")
        self.assertNotIn("Responses to plan check", spec)
        self.assertIn("planner disagreed", checker_prompts[1])
        self.assertIn("SPEC already says ValueError", checker_prompts[1])
        self.assertNotIn("planner disagreed", checker_prompts[0])

    def test_recheck_sees_what_the_revision_dropped(self):
        dropped = SPEC.replace("- AC-3: divide(1, 0) raises ValueError.\n", "")
        regression = {"approved": False, "issues": [{"severity": "blocker", "criterion": "AC-3",
                                                     "problem": "The revision dropped AC-3."}]}
        state, _, checker_prompts = self.run_plan([SPEC, dropped], [self.BLOCK, regression], plan_revisions=1)
        self.assertEqual(state["status"], "incomplete")
        self.assertIn("-- AC-3: divide(1, 0) raises ValueError.", checker_prompts[1])
        self.assertIn("Anything it dropped or weakened", checker_prompts[1])
        self.assertNotIn("This SPEC.md is a revision", checker_prompts[0])

    def test_criteria_ids_in_responses_do_not_count(self):
        from agentic_build import outputs
        text, responses = outputs.split_responses("# Spec\nNo criteria yet.\n\n### Responses to the plan check:\n- AC-9 is fine")
        self.assertEqual(outputs.criteria(text), [])
        self.assertEqual(responses, "- AC-9 is fine")
        self.assertEqual(outputs.split_responses("# Spec\n- AC-1: x\n"), ("# Spec\n- AC-1: x\n", ""))

    def test_checker_that_runs_out_of_tokens_is_told_so(self):
        ran_out = SessionResult(False, "final step ended with length", 5)
        state, _, checker_prompts = self.run_plan([SPEC], [ran_out, self.APPROVE])
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertIn("output-token limit before it gave an answer", checker_prompts[1])
        self.assertIn("Keep your reasoning brief", checker_prompts[1])
        self.assertEqual(state["counters"]["output_fixes"], 1)

    def test_plan_check_prompt_limits_unverified_blockers(self):
        from agentic_build import prompts
        prompt = prompts.plan_check(config(), "Build it")
        self.assertIn("check that SPEC.md does not already cover it", prompt)
        self.assertIn("which you have not verified, is `minor`", prompt)



EXAMPLES = Path(__file__).resolve().parents[1] / "agentic_build" / "examples"


class SandboxAndBudgetTests(Base):
    """snake-2: the implementer read a held-out evaluator in its image and kept losing its place to compaction."""

    class PathRunner:
        """Runs gates locally but answers the sandbox inspection like a docker image would."""

        def __init__(self, present):
            from agentic_build.runner import LocalRunner
            self.local, self.present_paths, self.asked = LocalRunner(), present, []
            self.python = self.local.python

        def present(self, paths, cwd, timeout=120):
            self.asked.append(list(paths))
            return [p for p in paths if p in self.present_paths]

        def run(self, command, cwd, timeout):
            return self.local.run(command, cwd, timeout)

    def docker_run(self, present):
        cfg = config()
        cfg.sandbox = Sandbox(kind="docker", image="agent-image", must_not_exist=["/opt/evaluation", "/opt/secret"])
        self.agent = ScriptedAgent(base_scripts())
        self.runner = self.PathRunner(present)
        self.run_ = Run.create(self.tmp / "run", cfg, "Build a calculator", agent=self.agent, runner=self.runner)
        with mock.patch("agentic_build.workflow.ensure_network"):
            return self.run_.execute()

    def test_image_with_a_forbidden_path_is_refused_before_any_session(self):
        state = self.docker_run(["/opt/evaluation"])
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["resume_at"], "plan")
        self.assertIn("/opt/evaluation", state["error"])
        self.assertEqual(self.agent.calls, [])

    def test_clean_image_runs(self):
        state = self.docker_run([])
        self.assertEqual(self.runner.asked, [["/opt/evaluation", "/opt/secret"]])
        self.assertEqual(state["status"], "completed", state["stop_reason"])

    def test_docker_runner_reports_present_paths(self):
        from agentic_build.runner import CommandResult
        runner = DockerRunner(Sandbox(kind="docker", image="img"))
        with mock.patch.object(runner, "run", return_value=CommandResult("x", 0, "/opt/evaluation\n")) as run:
            self.assertEqual(runner.present(["/opt/evaluation", "/opt/it's"], self.tmp), ["/opt/evaluation"])
        script = run.call_args.args[0]
        self.assertIn("[ -e /opt/evaluation ]", script)
        self.assertIn("'/opt/it'\"'\"'s'", script)  # Quoted for the shell

    def test_builder_sessions_are_time_boxed(self):
        timeouts = {}

        def record(role, script):
            return lambda task: timeouts.setdefault(role, task.timeout) and None or script(task)
        scripts = base_scripts()
        scripts = {role: record(role, script) for role, script in scripts.items()}
        state = self.build(scripts, builder_session_seconds=600, session_timeout_seconds=3000)
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(timeouts["implementer"], 600)
        self.assertEqual(timeouts["tester"], 3000)

    def test_timed_out_implementer_hears_so_and_continues(self):
        prompts_seen = []

        def implementer_session(task):
            prompts_seen.append(task.prompt)
            if len(prompts_seen) == 1:
                write(task, "src/notes.txt", "probing")
                return SessionResult(False, "session timed out", 40)
            return implementer(GOOD)(task)
        state = self.build(base_scripts(implementer=implementer_session), builder_session_seconds=600)
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertIn("reached its time limit before the gates passed", prompts_seen[1])
        self.assertIn("continue from them", prompts_seen[1])

    def test_implement_prompt_keeps_the_builder_on_the_project(self):
        from agentic_build import prompts
        text = prompts.implement(config(), None)
        self.assertIn("Do not investigate test harnesses", text)
        self.assertIn("so a first working version exists early", text)

    def test_example_configs_leave_room_to_work(self):
        from agentic_build.config import load
        for name in ("snake", "python-cli"):
            with self.subTest(name=name):
                cfg = load(EXAMPLES / f"{name}.config.json")
                for profile_name, profile in cfg.models.items():
                    self.assertLessEqual(profile.output_tokens * 2, profile.context, profile_name)
                self.assertIsNotNone(cfg.limits.builder_session_seconds)

    def test_snake_example_uses_the_clean_image(self):
        from agentic_build.config import load
        cfg = load(EXAMPLES / "snake.config.json")
        self.assertEqual(cfg.sandbox.must_not_exist, ["/opt/evaluation"])
        self.assertNotIn("/opt/evaluation", cfg.environment_notes)
        self.assertIn("agentic-build/snake-agent", cfg.sandbox.image)
        dockerfile = (EXAMPLES / "snake-agent.Dockerfile").read_text(encoding="utf-8")
        self.assertIn("RUN rm -rf /opt/evaluation", dockerfile)



WRONG_DEV_TEST = DEV_TEST.replace("self.assertEqual(calc.add(1, 1), 2)", "self.assertEqual(calc.add(1, 1), 3)")
OUTPUT_LIMIT = SessionResult(False, "final step ended with length", 6)


class BuilderAttemptTests(Base):
    """snake-3b: three of four implement attempts ended at the output limit before writing anything, and the
    implementer's own wrong tests stopped a game that passed 14 of 15 held-out cases before independent testing."""

    def events(self):
        return [json.loads(line) for line in (self.run_.dir / "events.jsonl").read_text(encoding="utf-8").splitlines()]

    def test_output_limit_session_continues_within_the_attempt(self):
        seen = []

        def implementer_session(task):
            seen.append(task)
            return OUTPUT_LIMIT if len(seen) == 1 else implementer(GOOD)(task)
        state = self.build(base_scripts(implementer=implementer_session), builder_session_seconds=1200)
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(state["counters"]["implement"], 1)
        self.assertEqual(state["counters"]["output_limit_continuations"], 1)
        self.assertEqual([t.title for t in seen], ["Implement", "Implement (continued)"])
        self.assertIn("used your whole output allowance", seen[1].prompt)
        self.assertLessEqual(seen[1].timeout, 1200)
        flagged = [e for e in self.events() if e["kind"] == "session" and e.get("ended_at_output_limit")]
        self.assertEqual(len(flagged), 1)

    def test_no_continuation_once_the_attempt_time_is_used(self):
        seen = []

        def implementer_session(task):
            seen.append(task.title)
            return OUTPUT_LIMIT if len(seen) == 1 else implementer(GOOD)(task)
        with mock.patch("agentic_build.workflow.MIN_CONTINUATION_SECONDS", 10 ** 9):
            state = self.build(base_scripts(implementer=implementer_session), builder_session_seconds=1200)
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(seen, ["Implement", "Implement"])  # The next attempt, after the gates ran
        self.assertEqual(state["counters"]["implement"], 2)

    def test_repair_attempt_also_continues_after_output_limit(self):
        calls = []

        def repair_session(task):
            calls.append(task.title)
            return OUTPUT_LIMIT if len(calls) == 1 else fix_code(task)
        state = self.build(base_scripts(implementer=implementer(BAD_DIVIDE) if "BAD_DIVIDE" in globals() else
                                        implementer(GOOD.replace("raise ValueError('zero')", "return None")),
                                        repairer=repair_session))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(calls, ["Repair", "Repair (continued)"])

    def test_readonly_summary_retry_preserves_builder_changes(self):
        def repair_session(task):
            if task.title == "Repair":
                write(task, "src/calc.py", GOOD)
                return SessionResult(False, "session timed out")
            self.assertEqual(task.title, "Fix done.json")
            write(task, "src/calc.py", "unauthorized retry change")
            return '{"summary":"repaired calc","disputes":[]}'

        state = self.build(base_scripts(implementer=implementer(BUGGY), repairer=repair_session))
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(state["counters"]["repair"], 1)
        self.assertIn("src/calc.py", state["scope_violations"][-1]["paths"])

    def test_resume_after_failed_summary_only_recovers_the_summary(self):
        def interrupted(task):
            if task.title == "Repair":
                write(task, "src/calc.py", GOOD)
                return SessionResult(False, "session timed out")
            raise RuntimeError("transport ended before the summary")

        state = self.build(base_scripts(implementer=implementer(BUGGY), repairer=interrupted))
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["head"], state["repair_awaiting_summary"])
        titles = []
        def summarize(task):
            titles.append(task.title)
            return '{"summary":"repaired division","disputes":[]}'

        self.agent.scripts["repairer"] = summarize
        state = self.run_.execute()
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(titles, ["Recover saved repair summary"])
        self.assertEqual(state["counters"]["repair"], 1)
        self.assertNotIn("repair_awaiting_summary", state)

    def wrong_dev_tests(self, task):
        write(task, "src/calc.py", GOOD)
        write(task, "tests/dev/test_dev.py", WRONG_DEV_TEST)
        out(task, "done.json", {"summary": "built"})

    def test_failing_developer_tests_go_to_independent_testing_and_repair(self):
        seen_bugs = []

        def repair_session(task):
            seen_bugs.append(json.loads((task.workspace / ".agentic" / "in" / "bugs.json").read_text(encoding="utf-8")))
            # A different size from the wrong version: Python reuses a cached .pyc when a source file is rewritten
            # within the same second at the same size, which scripted sessions can do.
            write(task, "tests/dev/test_dev.py", DEV_TEST + "\n# corrected\n")
            out(task, "done.json", {"summary": "fixed my test"})
        state = self.build(base_scripts(implementer=self.wrong_dev_tests, repairer=repair_session), implement_attempts=2)
        self.assertEqual(state["status"], "completed", state["stop_reason"])
        self.assertEqual(state["counters"]["implement"], 2)
        self.assertIn("tester", self.agent.calls)
        self.assertTrue(any(e["kind"] == "developer_tests_deferred" for e in self.events()))
        self.assertEqual([b["test"] for b in seen_bugs[0]], ["<developer tests>"])  # Acceptance passed
        self.assertEqual(state["history"][0]["failing"], 1)

    def test_developer_tests_still_gate_the_final_result(self):
        state = self.build(base_scripts(implementer=self.wrong_dev_tests, repairer=repairer(no_change, no_change, no_change)),
                           implement_attempts=1,
                           repair_rounds=2)
        self.assertEqual(state["status"], "incomplete")
        self.assertNotIn("reviewer", self.agent.calls)
        self.assertIn("1 failing test or check", state["stop_reason"])

    def test_build_failure_still_stops_implementation(self):
        broken = lambda task: write(task, "src/calc.py", "def add(:\n")
        state = self.build(base_scripts(implementer=broken), implement_attempts=2)
        self.assertEqual(state["status"], "incomplete")
        self.assertIn("did not pass its own gates", state["stop_reason"])
        self.assertNotIn("tester", self.agent.calls)

    def test_plan_check_asks_for_the_state_after_each_action(self):
        from agentic_build import prompts
        self.assertIn("resulting state after every user action", prompts.plan_check(config(), "Build it"))


if __name__ == "__main__":
    unittest.main()
