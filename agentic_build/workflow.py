"""The agentic build loop.

plan -> plan_check -> implement -> tester -> acceptance <-> repair (-> arbitrate -> tester)
-> review -> fix -> acceptance ... -> final

LangGraph routes between steps; every step reads and writes one JSON state
file and ends in a git commit. Agents edit code and tests with tools; the host
enforces who may write where, runs every gate itself and measures progress by
failing acceptance tests, never by what a model says. Documents and verdicts
(SPEC.md, plan check, review, rulings) are the session's final reply, which
the host saves and validates.
"""
from __future__ import annotations

import json
import math
import re
import shutil
import time
import traceback
import uuid
from pathlib import Path
from typing import Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from . import game_art, game_fit, game_review, junit, outputs, prompts, work_units
from .agents import OpenCodeAgent, SessionResult, Task
from .config import Config
from .models import GpuArbiter, ensure_network, make_servers
from .runner import JUNIT, CommandResult, make as make_runner
from .workspace import Workspace, matches

STEPS = ("plan", "plan_check", "game_plan_capture", "implement", "game_baseline", "game_art_research", "game_visuals", "game_feedback", "game_shape_refine", "game_shape_review", "game_revision",
         "game_compare", "tester", "acceptance", "diagnose", "repair", "arbitrate", "review", "fix",
         "final", "stop")
TOOLS = Path(__file__).resolve().parent / "tools"
MAX_DIFF = 200_000


class GraphState(TypedDict):
    data: dict


MIN_CONTINUATION_SECONDS = 120  # Less time than this left in an attempt is not worth another session


def ended_at_output_limit(result: SessionResult) -> bool:
    """The session stopped because one turn used the whole output allowance (finish reason `length`)."""
    return not result.ok and result.reason.endswith("length")


class StepStopped(Exception):
    """A step cannot continue for a reason that is the work's fault, not the machine's."""


def new_state(prompt: str) -> dict:
    return {"run_id": uuid.uuid4().hex, "prompt": prompt, "status": "created", "next": "plan", "resume_at": None,
            "head": None, "scaffold": None, "criteria": [], "elapsed_seconds": 0.0, "session_seq": 0,
            "counters": {k: 0 for k in ("plan", "implement", "tester_fix", "repair", "review", "fix", "output_fixes")},
            "plan_issues": [], "plan_approved": False, "implement_feedback": None,
            "tester_mode": "author", "tester_feedback": None, "rulings_to_fix": [],
            "acceptance_hash": None, "acceptance_commit": None, "suite_size": 0,
            "last_failing": [], "bugs": [], "best_failing": None, "no_progress_rounds": 0, "history": [],
            "disputes": {}, "pending_disputes": [], "upheld": [], "open_findings": [], "minor_findings": [],
            "scope_violations": [], "stop_reason": None, "error": None, "report": None}


class Run:
    def __init__(self, directory: str | Path, config: Config, *, agent=None, runner=None, servers=None,
                 clock: Callable[[], float] = time.monotonic):
        self.dir = Path(directory).resolve()
        self.config = config
        self.workspace = Workspace(self.dir / "workspace")
        self.state_path = self.dir / "state.json"
        self.clock = clock
        self.group_red = None
        self.checkpoint_guard = None
        self.external_deadline = math.inf
        self._step_deadline: float | None = None
        self.state = json.loads(self.state_path.read_text(encoding="utf-8")) if self.state_path.exists() else None
        run_id = self.state["run_id"] if self.state else "pending"
        self.agent = agent or OpenCodeAgent(config, run_id)
        self.runner = runner or make_runner(config.sandbox)
        if config.general_lineup is not None and servers is None:
            from .general_models import GeneralModels
            self.arbiter = GeneralModels(config, self.dir, self.event)
            return
        if servers is None:
            names = {getattr(config.roles, r) for r in ("planner", "plan_checker", "implementer", "tester",
                                                        "repairer", "reviewer", "arbiter")}
            if config.roles.game_artist:
                names.add(config.roles.game_artist)
            servers = make_servers(config.models, names, run_id)
        self.arbiter = GpuArbiter(servers, self.event)

    # ----- lifecycle -------------------------------------------------------------------------------

    @classmethod
    def create(cls, directory: str | Path, config: Config, prompt: str, **kwargs) -> "Run":
        directory = Path(directory).resolve()
        if directory.exists():
            raise FileExistsError(f"{directory} already exists; use resume")
        directory.mkdir(parents=True)
        (directory / "config.json").write_text(config.model_dump_json(indent=2), encoding="utf-8")
        state = new_state(prompt)
        state_path = directory / "state.json"
        state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
        run = cls(directory, config, **kwargs)
        state["head"] = run.workspace.init()
        run._install_tools()
        run.state = state
        run.save()
        return run

    def _install_tools(self):
        target = self.workspace.agentic / "tools"
        target.mkdir(parents=True, exist_ok=True)
        for file in TOOLS.glob("*.py"):
            shutil.copy2(file, target / file.name)

    def save(self):
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
        temporary.replace(self.state_path)

    def event(self, kind: str, data: dict | None = None):
        line = {"time": time.time(), "kind": kind, **(data or {})}
        with (self.dir / "events.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(line, default=str) + "\n")

    def release_models_for_vision(self):
        if self.config.general_lineup is not None:
            from .general_models import GeneralModels
            self.arbiter.close()
            self.arbiter = GeneralModels(self.config, self.dir, self.event)
        elif self.arbiter.active is not None:
            self.arbiter.servers[self.arbiter.active].deactivate()
            self.arbiter.active, self.arbiter.endpoint = None, None

    def approve_plan(self):
        if self.state["status"] != "awaiting_approval":
            raise ValueError("The plan is not waiting for approval")
        self.state.update(plan_approved=True, status="paused", resume_at="implement")
        self.event("plan_approved")
        self.save()

    def execute(self) -> dict:
        state = self.state
        if state["status"] == "awaiting_approval":
            raise ValueError("Approve the plan first (approve command)")
        if state["status"] in {"completed", "incomplete"}:
            return state
        if state["status"] in {"failed", "paused"} and state.get("resume_at"):
            state["next"] = state["resume_at"]
        state.update(status="running", resume_at=None, error=None)
        self.save()
        if self.config.sandbox.kind == "docker" and self.config.sandbox.must_not_exist:
            found = self.runner.present(self.config.sandbox.must_not_exist, self.workspace.path)
            self.event("sandbox_checked", {"must_not_exist": self.config.sandbox.must_not_exist, "present": found})
            if found:
                state.update(status="failed", resume_at=state["next"],
                             error=f"The sandbox image contains paths agents must not see: {', '.join(found)}. "
                                   "Use an image without them (see sandbox.must_not_exist), then resume.")
                self.save()
                return state
        if self.config.sandbox.kind == "docker":
            ensure_network(self.config.sandbox.agent_network)
            for profile in self.config.models.values():
                if profile.kind == "hyperqwen" and profile.hyperqwen.network:
                    ensure_network(profile.hyperqwen.network)
        graph = StateGraph(GraphState)
        for name in STEPS:
            graph.add_node(name, self._wrap(name))
        routes = {**{n: n for n in STEPS}, END: END}
        route = lambda value: value["data"]["next"] if value["data"]["next"] in STEPS else END
        graph.add_conditional_edges(START, route, routes)
        for name in STEPS:
            graph.add_conditional_edges(name, route, routes)
        try:
            graph.compile().invoke({"data": state}, {"recursion_limit": 2000})
        finally:
            try:
                self.arbiter.close()
            except Exception as error:
                self.event("model_cleanup_error", {"error": str(error)})
                self.state["cleanup_error"] = str(error)
                self.save()
        return self.state

    # ----- step wrapper ----------------------------------------------------------------------------

    def _wrap(self, name: str):
        def node(value: GraphState) -> GraphState:
            state = self.state = value["data"]
            if self.checkpoint_guard:
                self.checkpoint_guard()
            started = self.clock()
            self._step_deadline = min(self.external_deadline,
                                      started + self.config.limits.wall_clock_seconds - state["elapsed_seconds"])
            if name not in {"final", "stop"} and state["elapsed_seconds"] >= self.config.limits.wall_clock_seconds:
                state["stop_reason"] = f"Wall-clock limit of {self.config.limits.wall_clock_seconds} s reached"
                name_to_run = "stop"
            else:
                name_to_run = name
            self.workspace.reset(state["head"])
            for folder in ("in", "out"):
                shutil.rmtree(self.workspace.agentic / folder, ignore_errors=True)
                (self.workspace.agentic / folder).mkdir(parents=True)
            self.event("step_start", {"step": name_to_run})
            try:
                getattr(self, "step_" + name_to_run)(state)
            except StepStopped as stopped:
                state["stop_reason"] = str(stopped)
                state["next"] = "stop"
            except KeyboardInterrupt:
                state.update(status="paused", resume_at=name_to_run, next="end")
                self._settle(started)
                raise
            except Exception as error:  # Infrastructure or host bug: keep the step resumable
                state.update(status="failed", resume_at=name_to_run, next="end",
                             error=f"{type(error).__name__}: {error}")
                self.event("step_failed", {"step": name_to_run, "error": state["error"],
                                           "traceback": traceback.format_exc()[-4000:]})
            self._settle(started)
            return {"data": state}
        return node

    def _settle(self, started: float):
        self._step_deadline = None
        self.state["elapsed_seconds"] = round(self.state["elapsed_seconds"] + (self.clock() - started), 3)
        self.state["head"] = self.workspace.head()
        self.save()

    # ----- helpers ---------------------------------------------------------------------------------

    @property
    def acceptance_dir(self) -> str:
        return self.config.commands.acceptance_dir.strip("/")

    @property
    def shell(self) -> bool:
        return self.config.sandbox.kind == "docker" or self.config.sandbox.allow_host_shell

    def edit_scope(self, kind: str) -> tuple[dict, Callable[[str], bool]]:
        acceptance = self.acceptance_dir
        out = {".agentic/out/**": "allow"}
        if kind == "planner":
            return {"*": "deny", "SPEC.md": "allow", **out}, lambda p: p == "SPEC.md"
        if kind == "tester":
            return ({"*": "deny", f"{acceptance}/**": "allow", **out},
                    lambda p: matches(p, acceptance))
        if kind == "game_visuals":
            protected = ("tests", acceptance, ".agentic", ".git")
            return ({"*": "allow", **{p + "/**": "deny" for p in protected}, "SPEC.md": "deny"},
                    lambda p: p != "SPEC.md" and not any(matches(p, root) for root in protected))
        if kind == "builder":
            return ({"*": "allow", ".git/**": "deny", ".agentic/**": "deny", f"{acceptance}/**": "deny", **out},
                    lambda p: not matches(p, acceptance) and p != "SPEC.md")
        return {"*": "deny", **out}, lambda p: False  # read-only reviewers

    def commit(self, state: dict, message: str) -> str:
        state["head"] = self.workspace.commit(message)
        self.event("commit", {"message": message, "sha": state["head"]})
        return state["head"]

    def session(self, state: dict, role: str, title: str, prompt: str, scope: str, *, bash: bool = False,
                limit: int | None = None, reply_only=False) -> SessionResult:
        name, profile = self.config.profile(role)
        decision = role in {"planner", "plan_checker", "arbiter", "reviewer"} or title.startswith(("Fix done.json", "Recover saved repair summary", "Diagnose unchanged"))
        if decision and not reply_only and self.config.agent.kind == "opencode":
            # Leave headroom for the request, response and transport framing, including on small models.
            budget = min(100_000, profile.context - profile.output_tokens - len(prompt.encode()) - 2048)
            context = work_units.source_context(self, budget) if budget > 0 else None
            if context is not None:
                prompt += "\nComplete tracked text and host inputs for this decision:\n" + context
                if role == "planner":
                    prompt += "\nReturn the complete SPEC.md in Markdown now. Keep it proportional to the request."
                reply_only = True
                limit = min(limit or self.config.limits.verdict_seconds, self.config.limits.verdict_seconds)
        endpoint = self.arbiter.ensure(name, role=role)
        if role == "game_artist" and hasattr(self.arbiter, "attach_artist_frames"):
            frames = game_review.artist_frames(self, state)
            if self.arbiter.attach_artist_frames(name, frames):
                state.setdefault("artist_vision", {})[f"{state['session_seq']+1}. {title}"] = self.arbiter.artist_vision
                prompt += "\n[Game art screenshots] Inspect the attached reference and gameplay pixels directly before editing."
            elif frames:
                state.setdefault("artist_vision", {})[f"{state['session_seq']+1}. {title}"] = {"passed": False, "fallback": "reviewer only"}
                prompt += "\nDirect vision unavailable. Use the host's review and measured evidence."
        state["session_seq"] += 1
        # A resumed step reruns with the sequence of its last checkpoint; never overwrite an earlier transcript
        while (self.dir / "sessions" / f"{state['session_seq']:03d}-{role}.jsonl").exists():
            state["session_seq"] += 1
        edit, _ = self.edit_scope(scope)
        timeout = self.config.limits.session_timeout_seconds
        if role in ("implementer", "repairer", "game_artist") and self.config.limits.builder_session_seconds:
            timeout = min(timeout, self.config.limits.builder_session_seconds)
        if limit is not None:
            timeout = min(timeout, max(1, int(limit)))
        if self._step_deadline is not None:
            remaining = math.ceil(self._step_deadline - self.clock())
            if remaining <= 0:
                self.stop(f"Wall-clock limit of {self.config.limits.wall_clock_seconds} s reached")
            timeout = min(timeout, remaining)
        task = Task(role=role, title=title, prompt=prompt, workspace=self.workspace.path, edit=edit,
                    bash=bash and self.shell, timeout=timeout,
                    steps=self.config.limits.session_steps, profile_name=name, profile=profile, endpoint=endpoint,
                    transcript=self.dir / "sessions" / f"{state['session_seq']:03d}-{role}.jsonl",
                    extra={"reply_only": reply_only, "web_research": role == "game_artist" and
                           self.config.game_artist_web_research, "modeled_assets": role == "game_artist" and
                           state.get("modeled_game_assets", False)})
        if reply_only and self.config.general_lineup is not None:
            result = self.arbiter.run_reply(task, self.agent)
        else:
            result = self.agent.run(task)
        details = {"role": role, "model": name, "title": title, "ok": result.ok, "reason": result.reason,
                   "steps": result.steps, "seconds": round(result.seconds, 1)}
        if result.compactions:
            details["compactions"] = result.compactions
        if result.stopped_after_answer:
            details["stopped_after_answer"] = True
        if ended_at_output_limit(result):
            details["ended_at_output_limit"] = True
        self.event("session", details)
        self.enforce_scope(state, role, scope)
        return result

    def enforce_scope(self, state: dict, role: str, scope: str):
        _, allowed = self.edit_scope(scope)
        changed = self.workspace.changed_paths(state["head"])
        violations = [p for p in changed if not allowed(p)]
        if violations:
            self.workspace.restore(violations, state["head"])
            state["scope_violations"].append({"role": role, "paths": violations[:50]})
            self.event("scope_violation_reverted", {"role": role, "paths": violations[:50]})

    def output(self, state: dict, role: str, name: str, result: SessionResult, task_prompt: str):
        """The verdict in a session's final reply (or its .agentic/out file), with bounded retries.

        A retry is a fresh session, so it gets the original task and its own
        previous reply along with the reason the reply was rejected.
        """
        def rejection(error: outputs.OutputError, session: SessionResult) -> tuple[outputs.OutputError, bool]:
            if not session.reply.strip() and "length" in session.reason:
                return outputs.OutputError("The session reached its output-token limit before it gave an answer"), True
            return error, False

        try:
            return outputs.read(self.workspace.path, name, result.reply, result.answers)
        except outputs.OutputError as error:
            (last, hit_limit), previous = rejection(error, result), result.reply
        for _ in range(self.config.limits.output_fix_attempts):
            state["counters"]["output_fixes"] = state["counters"].get("output_fixes", 0) + 1
            self.event("output_rejected", {"role": role, "output": name, "error": str(last)[:600]})
            repair_summary = role == "repairer" and name == "done.json"
            if repair_summary:
                # The read-only retry enforces its scope relative to HEAD. Preserve
                # the preceding builder's scope-checked edits before it begins.
                if self.workspace.changed_paths(state["head"]):
                    self.commit(state, "Checkpoint repair before retrying its summary")
                state["repair_awaiting_summary"] = state["head"]
                self.save()
            evidence_in_prompt = self.config.agent.browser_test_batches and (role == "arbiter" or repair_summary)
            if self.config.agent.browser_checkpoint_recovery and role == "reviewer":
                evidence_in_prompt = True
            if evidence_in_prompt and repair_summary:
                from .browser_test_author import repair_evidence
                task_prompt = repair_evidence(self, state)
            retry = self.session(state, role, f"Fix {name}",
                                 prompts.fix_output(name, str(last), previous, task_prompt, hit_limit), "readonly",
                                 reply_only=evidence_in_prompt, limit=600 if evidence_in_prompt else None)
            try:
                return outputs.read(self.workspace.path, name, retry.reply, retry.answers)
            except outputs.OutputError as error:
                (last, hit_limit), previous = rejection(error, retry), retry.reply
        raise StepStopped(f"{role} did not produce a usable {name}: {last}")

    def write_input(self, name: str, value) -> str:
        path = self.workspace.agentic / "in" / name
        path.write_text(value if isinstance(value, str) else json.dumps(value, indent=2), encoding="utf-8")
        return f".agentic/in/{name}"

    def run_command(self, command: str, cwd: Path | None = None) -> CommandResult:
        for attempt in range(2):
            started = self.clock()
            result = self.runner.run(command, cwd or self.workspace.path, self.config.limits.command_timeout_seconds)
            self.event("command", {"command": command, "exit_code": result.exit_code, "timed_out": result.timed_out,
                                   "seconds": round(self.clock() - started, 3)})
            # CLI launch failures must not be sent to a model as application bugs.
            transport = (self.config.sandbox.kind == "docker" and result.exit_code in {1, 125} and
                         re.search(r"(?im)^docker: (?:error response from daemon|cannot connect to|error during connect|failed to)", result.output))
            if not transport:
                return result
            self.event("execution_failure", {"command": command, "attempt": attempt + 1})
        raise RuntimeError("Docker failed to launch the gate twice: " + result.output[-1000:])

    def own_gates(self, developer_tests: bool = True) -> tuple[bool, str]:
        """Setup, build and (unless excluded) developer tests; `last_gate_failure` names the gate that failed."""
        c = self.config.commands
        self.last_gate_failure = None
        gates = [("setup", c.setup), *(("preflight", cmd) for cmd in c.preflight), ("build", c.build)]
        if developer_tests:
            gates.append(("developer tests", c.dev_tests))
        for label, command in gates:
            if command:
                result = self.run_command(command)
                if not result.passed:
                    self.last_gate_failure = label
                    return False, f"{label} failed (`{result.command}`, exit {result.exit_code}):\n{result.output[-6000:]}"
        return True, ""

    def developer_tests(self) -> tuple[bool, str]:
        command = self.config.commands.dev_tests
        if not command:
            return True, ""
        result = self.run_command(command)
        if result.passed:
            return True, ""
        return False, f"developer tests failed (`{result.command}`, exit {result.exit_code}):\n{result.output[-6000:]}"

    def builder_attempt(self, state: dict, role: str, title: str, prompt: str) -> SessionResult:
        """One implementer or repairer attempt: a time box of `builder_session_seconds`.

        A session that ends because a single turn used the whole output
        allowance has not had its time; the host continues within the same
        attempt, with a note to work in smaller steps, rather than charging a
        whole attempt for it.
        """
        budget = self.config.limits.builder_session_seconds or self.config.limits.session_timeout_seconds
        started = self.clock()
        result = self.session(state, role, title, prompt, "builder", bash=True)
        while ended_at_output_limit(result):
            left = budget - (self.clock() - started)
            if left < MIN_CONTINUATION_SECONDS:
                break
            if self.workspace.changed_paths(state["head"]) and self.config.commands.build:
                checked, feedback = self.own_gates(developer_tests=False)
                if checked:
                    self.commit(state, f"Build-checked partial {title}")
                    self.save()
                else:
                    prompt += "\nThe partial build failed:\n" + feedback[-2000:]
                left = budget - (self.clock() - started)
                if left < MIN_CONTINUATION_SECONDS:
                    break
            state["counters"]["output_limit_continuations"] = state["counters"].get("output_limit_continuations", 0) + 1
            self.event("output_limit_continuation", {"role": role, "seconds_left": round(left)})
            result = self.session(state, role, f"{title} (continued)", prompts.continue_after_output_limit(prompt),
                                  "builder", bash=True, limit=left)
        return result

    def run_acceptance(self, cwd: Path | None = None, *, command: str | None = None) -> tuple[junit.Results | None, CommandResult]:
        root = cwd or self.workspace.path
        report = root / JUNIT
        report.parent.mkdir(parents=True, exist_ok=True)
        report.unlink(missing_ok=True)
        result = self.run_command(command or self.config.commands.acceptance, root)
        return junit.read(report), result

    def focused_failure(self, state):
        wanted = set(state["last_failing"])
        if (not wanted or any(test.startswith("<") for test in wanted) or len(wanted) >= state["suite_size"]
                or state.get("last_tested_suite") != state["acceptance_hash"]):
            return None
        commands = self.config.commands
        command = commands.focused_tests
        if not command:
            default = "{python} .agentic/tools/junit_unittest.py " + self.acceptance_dir + " {junit}"
            installed = self.workspace.agentic / "tools/junit_unittest.py"
            if commands.acceptance != default or not installed.exists() or "--selected" not in installed.read_text(encoding="utf-8"):
                return None
            command = default + " --selected .agentic/in/failed-tests.json"
        self.write_input("failed-tests.json", sorted(wanted))
        results, outcome = self.run_acceptance(command=command)
        if not results or {case.id for case in results.cases} != wanted or results.total != len(wanted):
            self.event("focused_fallback", {"reason": "Focused command did not report every requested case"})
            return None
        remaining = len(results.failing + results.skipped)
        self.event("focused_check", {"tests": results.total, "remaining": remaining})
        # If any selected case improved, measure the full suite before recording progress.
        return (results, outcome) if remaining == len(wanted) else None

    def stop(self, reason: str):
        raise StepStopped(reason)

    # ----- steps -----------------------------------------------------------------------------------

    def step_plan(self, state):
        """The planner replies with SPEC.md and the host saves it.

        A SPEC.md the planner wrote with a tool in this session is used only when
        the reply has no acceptance criteria. A reply that is unusable as a spec gets
        `output_fix_attempts` retries quoting it; those retries are separate
        from the plan-checker revisions counted by `plan_revisions`.
        """
        if self.config.visual_references and "reference_review" not in state:
            state["reference_images"] = game_review.references(self)
            state["reference_review"] = game_review.critique(self, "source-references",
                [("Supplied reference", state["reference_images"])],
                "Describe the visual targets the planner and game artist should preserve, including proportions, camera and UI.")
            self.save()
        state["counters"]["plan"] += 1
        spec = self.workspace.path / "SPEC.md"
        rejected = None
        for attempt in range(self.config.limits.output_fix_attempts + 1):
            if attempt:
                state["counters"]["output_fixes"] = state["counters"].get("output_fixes", 0) + 1
                self.event("output_rejected", {"role": "planner", "output": "SPEC.md", "error": rejected[0]})
            title = "Plan" if not attempt else "Plan (reply again)"
            before = spec.stat().st_mtime_ns if spec.is_file() else None
            current = spec.read_text(encoding="utf-8", errors="replace") if state["plan_issues"] and spec.is_file() else None
            brief = state["prompt"]
            if state.get("reference_review"):
                brief += "\nObservations from the supplied reference images:\n" + state["reference_review"]["notes"]
            result = self.session(state, "planner", title,
                                  prompts.plan(self.config, brief, state["plan_issues"], rejected, current),
                                  "planner")
            text, found, responses = "", [], ""
            for candidate in (result.reply, *result.answers):  # Final reply first, then earlier finished answers
                if candidate.strip():
                    text, responses = outputs.split_responses(outputs.document(candidate))
                    found = outputs.criteria(text)
                    if found:
                        break
            source = "reply"
            if not found and spec.is_file() and spec.stat().st_mtime_ns != before:  # Written in this session
                text, responses = outputs.split_responses(spec.read_text(encoding="utf-8", errors="replace"))
                found, source = outputs.criteria(text), "file"
            if found:
                spec.write_text(text, encoding="utf-8")
                self.event("plan_saved", {"source": source, "criteria": len(found), "responses": bool(responses)})
                base = state["head"] if state["plan_issues"] else None  # The version this one revises
                self.commit(state, f"Plan v{state['counters']['plan']}")
                state.update(criteria=found, next="plan_check", plan_responses=responses, spec_base=base)
                return
            rejected = ("it has no acceptance criteria with ids AC-1, AC-2, ... (the reply was empty)"
                        if not result.reply.strip() else
                        "it has no acceptance criteria with ids AC-1, AC-2, ...", result.reply)
            self.workspace.reset(state["head"])  # Discard anything the failed attempt wrote
        self.commit(state, f"Plan v{state['counters']['plan']} (no usable SPEC.md)")
        self.stop(f"The planner did not produce a SPEC.md with AC-n acceptance criteria after "
                  f"{self.config.limits.output_fix_attempts + 1} attempt(s)")

    def step_plan_check(self, state):
        changes = ""
        if state.get("spec_base"):
            changes = self.workspace._git("diff", "--no-color", state["spec_base"], "HEAD", "--", "SPEC.md")
        prompt = prompts.plan_check(self.config, state["prompt"], changes, state.get("plan_responses", ""))
        result = self.session(state, "plan_checker", "Plan check", prompt, "readonly")
        check = self.output(state, "plan_checker", "plan_check.json", result, prompt)
        blockers = [i.model_dump() for i in check.issues if i.severity == "blocker"]
        spec = (self.workspace.path / "SPEC.md").read_text(encoding="utf-8")
        svg = game_review.mockup(spec) if check.is_game else None
        if check.is_game and self.config.roles.game_artist:
            if not check.browser_replay and not self.config.commands.capture_game and re.search(r"\.html?\b", spec, re.I):
                blockers.append({"severity": "blocker", "problem": "Provide a static HTML entry point and three public gameplay moments for browser_replay."})
            if (check.browser_replay or self.config.commands.capture_game) and not (svg or state.get("reference_images")):
                blockers.append({"severity": "blocker", "problem": "Include a valid SVG gameplay mockup in a fenced svg block in SPEC.md."})
        if not check.approved and not blockers:
            blockers = [{"severity": "blocker", "criterion": None, "suggestion": "",
                         "problem": "The checker did not approve the plan."}]
        if blockers:
            if state["counters"]["plan"] > self.config.limits.plan_revisions:
                self.stop(f"The plan still had {len(blockers)} blocker(s) after {self.config.limits.plan_revisions} revisions")
            state.update(plan_issues=blockers, next="plan")
            return
        state.update(plan_issues=[], is_game=check.is_game, modeled_game_assets=check.modeled_game_assets, scaffold=state["head"],
                     art_targets=check.art_targets,
                     minor_findings=[{"stage": "plan", **i.model_dump()} for i in check.issues])
        if check.is_game and self.config.roles.game_artist:
            if check.browser_replay:
                state["browser_replay"] = check.browser_replay.model_dump()
            if svg:
                state["next"] = "game_plan_capture"
                return
        self._plan_ready(state)

    def step_game_plan_capture(self, state):
        spec = (self.workspace.path / "SPEC.md").read_text(encoding="utf-8")
        state["planning_images"] = game_review.capture(self, "planning", svg=game_review.mockup(spec))
        self._plan_ready(state)

    def _plan_ready(self, state):
        if self.config.approve_plan and not state["plan_approved"]:
            state.update(status="awaiting_approval", resume_at="implement", next="end")
            self.event("awaiting_plan_approval")
            return
        state["next"] = "implement"

    def step_implement(self, state):
        pending = state.get("implementation_awaiting_gates")
        if pending:
            if pending["head"] != state["head"]:
                raise ValueError("Implementation gate checkpoint no longer matches the workspace revision")
            reason = pending["reason"]
        else:
            state["counters"]["implement"] += 1
            result = self.builder_attempt(state, "implementer", "Implement",
                                          prompts.implement(self.config, state["implement_feedback"]))
            reason = result.reason
            if self.workspace.changed_paths(state["head"]):
                self.commit(state, "Checkpoint implementation pending host checks")
            state["implementation_awaiting_gates"] = {"head": state["head"], "reason": reason}
            self.save()
        ok, feedback = self.own_gates()
        state.pop("implementation_awaiting_gates", None)
        if not ok and "timed out" in reason:
            feedback = (f"Your previous session reached its time limit before the gates passed. The files it wrote "
                        f"are kept; continue from them.\n{feedback}")
        self.commit(state, f"Implementation attempt {state['counters']['implement']}" + ("" if ok else " (gates failing)"))
        next_step = "tester" if not state["acceptance_hash"] else "acceptance"
        if state.get("is_game") and self.config.roles.game_artist:
            next_step = "game_baseline" if state.get("browser_replay") or self.config.commands.capture_game else "game_visuals"
        if ok:
            state.update(implement_feedback=None, next=next_step)
        elif state["counters"]["implement"] < self.config.limits.implement_attempts:
            state.update(implement_feedback=feedback, next="implement")
        elif self.last_gate_failure == "developer tests":
            # The build works and only the implementer's own tests fail. Those tests can be wrong themselves, so
            # the independent tests decide; the failures go to repair with them, and the final gate still needs them.
            self.event("developer_tests_deferred", {"attempts": state["counters"]["implement"]})
            state.update(implement_feedback=None, next=next_step)
        else:
            self.stop(f"The implementation did not pass its own gates after {state['counters']['implement']} attempts: "
                      + feedback[:500])

    def _review_game_frames(self, state, phase, question):
        evidence = state.setdefault("visual_evidence", {})
        if phase not in evidence:
            try:
                images = game_review.capture(self, phase, replay=state.get("browser_replay"))
            except game_review.ReplayInputError as error:
                key = game_art.pass_key(phase)
                art = state.get(key, {})
                if art.get("candidate") != state["head"] or art.get("base") == state["head"]:
                    raise
                self.workspace.restore(self.workspace.changed_paths(art["base"]), art["base"])
                self.commit(state, "Restore working game controls after screenshot replay regression")
                art.update(status="restored after a gameplay replay input failed", replay_error=str(error))
                self.event("game_replay_restored", {"phase": phase, "reason": str(error)})
                self.save()
                images = game_review.capture(self, phase, replay=state.get("browser_replay"))
            evidence[phase] = {"revision": state["head"], "images": images}
            self.save()
        record = evidence[phase]
        if record["revision"] != state["head"]:
            raise ValueError(f"{phase} screenshots belong to another game revision")
        if state.get("browser_replay") and not self.config.commands.capture_game and "pacing" not in record:
            first = game_review.measure_pacing(self, state["browser_replay"])
            samples = [first]
            baseline = evidence["baseline"].get("pacing", {}).get("fps", first["fps"])
            if phase != "baseline" and game_review.severe_slowdown(first["fps"], baseline):
                samples.append(game_review.measure_pacing(self, state["browser_replay"]))
            fps = max(sample["fps"] for sample in samples)
            record["pacing"] = {"samples": samples, "fps": fps, "baseline_fps": baseline,
                                "severe_slowdown": game_review.severe_slowdown(fps, baseline)}
            self.event("game_frame_pacing", {"phase": phase, **record["pacing"]})
            self.save()
        pacing = record.get("pacing")
        if pacing:
            question += (f"\nMeasured real-time playback: {pacing['fps']:.1f} FPS on this revision and "
                         f"{pacing['baseline_fps']:.1f} FPS on the original implementation.")
        groups = [("Reference", state.get("reference_images")), ("Plan", state.get("planning_images"))]
        if state.get("art_research"):
            groups.append(("Researched references",state["art_research"]))
        prior = game_art.prior_phase(state, game_art.pass_key(phase))
        for label in dict.fromkeys(("baseline", prior, phase)):
            if label in evidence:
                groups.append((label, evidence[label]["images"]))
                studies = game_art.saved(self,label).get("studies")
                if studies:
                    groups.append((label + " studies", studies))
        fit = game_art.saved(self,phase).get("fit", {})
        if fit:
            record["fit"] = fit
            question += game_fit.feedback(fit)
        if "review" not in record:
            record["review"] = game_review.critique(self, phase, groups, question)
            self.save()
        return record["review"]["notes"]

    def step_game_baseline(self, state):
        question = "Give the artist three concrete improvements to align this game with the visual targets at default zoom."
        try:
            self._review_game_frames(state, "baseline", question)
        except game_review.ReplayAssetError:
            raise
        except game_review.ReplayInputError as error:
            if state.get("replay_corrected"):
                raise
            prompt = ("Correct the browser replay to use the implemented entry point and public controls. Inspect the "
                      "implementation. Preserve the same three intended moments and camera. Return a plan_check.json "
                      "object with approved=true, is_game=true and the corrected browser_replay. Each of its three "
                      "shots has label and actions. Keep the action format from the original replay.\n"
                      + json.dumps(state["browser_replay"]) + "\nHost capture error:\n" + str(error))
            result = self.session(state, "plan_checker", "Correct gameplay replay inputs", prompt, "readonly")
            corrected = self.output(state, "plan_checker", "plan_check.json", result, prompt)
            if not corrected.browser_replay:
                raise ValueError("Replay correction did not provide three gameplay moments") from error
            state["browser_replay"] = corrected.browser_replay.model_dump()
            state["replay_corrected"] = True
            self.save()
            self._review_game_frames(state, "baseline", question)
        state["next"] = ("game_art_research" if state.get("modeled_game_assets") and
                         self.config.game_artist_web_research else "game_visuals")

    def step_game_art_research(self,state):
        result = self.session(state,"game_artist","Gather visual references",
            "Inspect the supplied reference images and planning target. If they leave gaps, use websearch "
            "and webfetch to find primary visual references for the important subjects, proportions, side or "
            "rear views, colors and surface detail. Download up to three useful reference images with the "
            "shell and convert each to a still PNG under 4 MB in .agentic/out. Write .agentic/out/art-research.json "
            'as {"images":[{"path":"reference.png","label":"What this view shows","source":"https://..."}]}. '
            "Use an empty list if supplied references suffice or lookup fails. Do not edit the game. "
            "The host attaches those actual images to your modeling session.","readonly",bash=True)
        state["art_research"] = game_review.researched_images(self)
        self.event("game_art_research",{"images":state["art_research"],"session":result.reason})
        state["next"] = "game_visuals"

    def step_game_feedback(self, state):
        question = "Compare matching scenes after the first art pass. Give up to three specific, prioritized changes for one revision. Check silhouettes, effects across frames and HUD readability."
        if state.get("modeled_game_assets"):
            question += (" Compare the untextured forms to the reference views. Identify mismatched proportions "
                         "and the weakest angle. End with SHAPE: REFINE if another modeling pass is warranted, "
                         "otherwise SHAPE: READY.")
        notes = self._review_game_frames(state,"first-pass",question)
        if state.get("modeled_game_assets"):
            first = game_art.saved(self,"first-pass")
            score = game_fit.weakest(first.get("fit", {}))
            if ("SHAPE: READY" not in notes.upper() or not first.get("geometry")
                    or score is not None and score < self.config.limits.game_silhouette_iou):
                state["next"] = "game_shape_refine"
                return
            state["shape_phase"] = "first-pass"
            state["shape_outcome"] = "ready"
        state["next"] = "game_revision"

    def step_game_shape_refine(self,state):
        self.step_game_visuals(state,refine=True)

    def step_game_shape_review(self,state):
        attempt = state.get("shape_round", 0) + 1
        phase = "shape-refined" if attempt == 1 else f"shape-refined-{attempt}"
        prior = state.get("shape_phase", "first-pass")
        notes = self._review_game_frames(state, phase,
            f"Compare {prior} (incumbent) and {phase} (candidate) against the same references. "
            "Consider negative space, proportion, landmarks and the worst view. Give actionable corrections. "
            "End with two lines. KEEP: REFINED or KEEP: FIRST (incumbent), then SHAPE: READY or SHAPE: REFINE.")
        before = game_art.saved(self, prior)
        candidate = game_art.saved(self, phase)
        old = game_fit.weakest(before.get("fit", {}))
        new = game_fit.weakest(candidate.get("fit", {}))
        better = "KEEP: REFINED" in notes.upper() or not before.get("geometry")
        if old is not None and old != new:
            better = new is not None and new > old
        failed = state.get("game_shape", {}).get("status", "").startswith("restored")
        if failed or not candidate.get("geometry") or state["visual_evidence"].get(phase, {}).get("pacing", {}).get("severe_slowdown"):
            better = False
        if better:
            state["shape_phase"] = phase
        else:
            revision = state["visual_evidence"][prior]["revision"]
            self.workspace.restore(self.workspace.changed_paths(revision),revision)
            self.commit(state,"Retain the closer reference shape for finishing")
            state["shape_phase"] = prior
        state["shape_round"] = attempt
        score = new if better else old
        needs_work = (failed or "SHAPE: REFINE" in notes.upper() or not (candidate if better else before).get("geometry")
                      or score is not None and score < self.config.limits.game_silhouette_iou)
        if needs_work and attempt < self.config.limits.game_shape_rounds:
            state.update(next="game_shape_refine", art_retry_notes=notes)
            return
        state.pop("art_retry_notes", None)
        state["shape_outcome"] = "ready" if "SHAPE: READY" in notes.upper() else "selected"
        if needs_work:
            state["shape_outcome"] = "limit reached"
        state["next"] = "game_revision"

    def step_game_compare(self, state):
        if "frame_rate_fallback" not in state and "selected_art_phase" not in state:
            attempt = state.get("finish_round", 0) + 1
            phase = "revised" if attempt == 1 else f"revised-{attempt}"
            prior = game_art.prior_phase(state, "game_revision")
            notes = self._review_game_frames(state, phase,
                f"Compare {prior} (incumbent) to {phase} (candidate) at matching moments. Check surface "
                "detail, lighting, reference fidelity and UI. Name specific remaining corrections. End with "
                "KEEP: CANDIDATE or KEEP: PRIOR, then FINISH: READY or FINISH: REFINE for the selected result.")
            evidence = state["visual_evidence"]
            state["finish_round"] = attempt
            if evidence[phase].get("pacing", {}).get("severe_slowdown"):
                previous = "baseline" if evidence[prior].get("pacing", {}).get("severe_slowdown") else prior
                state["frame_rate_fallback"] = {"phase": previous, "revision": evidence[previous]["revision"]}
                state["finish_outcome"] = "frame rate rollback"
            else:
                failed = state["game_revision"]["status"].startswith("restored")
                if failed or "KEEP: PRIOR" in notes.upper():
                    revision = evidence[prior]["revision"]
                    changed = self.workspace.changed_paths(revision)
                    if changed:
                        self.workspace.restore(changed, revision)
                        self.commit(state, "Retain the stronger game art checkpoint")
                    state["finish_phase"] = prior
                else:
                    state["finish_phase"] = phase
                refine = (failed or "FINISH: REFINE" in notes.upper()
                          or state.get("modeled_game_assets") and state["finish_phase"] == state.get("shape_phase", "first-pass"))
                if refine and attempt < self.config.limits.game_finish_rounds:
                    state.update(next="game_revision", art_retry_notes=notes)
                    return
                state["finish_outcome"] = "ready" if "FINISH: READY" in notes.upper() else "selected"
                if refine:
                    state["finish_outcome"] = "limit reached"
                state["selected_art_phase"] = state["finish_phase"]
            self.save()
        if fallback := state.get("frame_rate_fallback"):
            changed = self.workspace.changed_paths(fallback["revision"])
            if changed:
                self.workspace.restore(changed, fallback["revision"])
                self.commit(state, "Restore game after confirmed frame-rate regression")
            state["game_revision"]["status"] = f"restored {fallback['phase']} after repeated frame-rate regression"
        selected = state.get("frame_rate_fallback", {}).get("phase", state.get("selected_art_phase", "revised"))
        state["selected_art_phase"] = selected
        state["approved_game_art"] = game_art.saved(self,selected)
        state["game_art_clips"] = game_art.compare(self,state.get("browser_replay"),selected,
                                                 state["visual_evidence"][selected]["images"])
        selected_pins = game_art.pins(state["approved_game_art"])
        if selected_pins["assets"] or selected_pins["geometry"]:
            path = self.workspace.path/game_art.LOCK
            if path.exists():
                game_art.local(self.workspace.path,game_art.LOCK)
            path.write_text(json.dumps(selected_pins,sort_keys=True,indent=2)+"\n",encoding="utf8")
            if self.workspace.changed_paths(state["head"]):
                self.commit(state,"Pin reviewed game art for playback and future builds")
        state["art_review_head"] = state["head"]
        state["next"] = "acceptance" if state["acceptance_hash"] else "tester"

    def step_game_revision(self, state):
        self.step_game_visuals(state, revision=True)

    def step_game_visuals(self, state, revision=False, refine=False):
        pending = state.get("visuals_awaiting_gates")
        if pending is None:
            base = state["head"]
            prompt = prompts.game_visuals(self.config)
            if game_art.saved(self,"baseline").get("protected"):
                prompt += "\nPreserve previously approved companion assets. The plan's allowed revisions to locked IDs are " + json.dumps(state.get("art_targets",[]))
            prompt += ("\nUse stable IDs and runtime paths for recurring subjects. For separate or procedural assets, "
                       "write game-art.json in the project root with assets mapping subject IDs to their actual "
                       "project-relative runtime files. A shared atlas or procedural module is one comparison unit. "
                       "Keep other subjects on their selected versions. Inspect the real scene at normal zoom.")
            if self.config.game_artist_web_research:
                prompt += ("\nUse websearch and webfetch when extra references would help. Seek primary photographs, "
                           "measured views or style guides. Inspect image pixels, record the source URLs and keep "
                           "research material separate from shipped art. If research is unavailable, use the saved references.")
            if state.get("modeled_game_assets"):
                game_review.stage_references(self,state)
                shutil.copyfile(TOOLS/"game_surface.py", self.workspace.agentic/"in/game_surface.py")
                prompt += ("\nReusable Blender helpers in .agentic/in/game_surface.py: profile(stations) interpolates "
                           "ordered sections, patch(surface, bounds, rows=32, columns=6, lift=0, reverse=False) "
                           "samples a callable (u,v)->xyz over (u,v_min,v_max) rows with normal offsets. "
                           "mesh(name, vertices, faces, material=..., thickness=...) creates an editable object. "
                           "Use them for curved forms, bevel bands, overlapping details and repeated patterns where useful. "
                           "Copy the helper into project source if the exported build scripts import it later. "
                           "Build raised detail before geometry lock. Use materials for subsequent surface changes.")
                if not revision:
                    prompt += ("\nFor each comparable view add reference_mask and render_mask PNG paths to the study. "
                               "Isolate one subject per view, white on black or opaque on transparent. Trace the original "
                               "reference once, preserve that mask and label across passes, and render the actual model "
                               "from the same angle. Include internal openings. For ambiguous angles explain why a "
                               "measurement would be unreliable and supply visual studies instead.")
                prompt += ("\nUse Blender in background mode to build or refine the game's important modeled assets. "
                           "Use .agentic/in/art-references.json and its local PNGs when present to make your comparison studies. "
                           "Keep an editable model and a deterministic export at the game's camera and scale. "
                           "In game-art.json include geometry mapping each modeled subject ID to its editable .blend "
                           "file, and studies as a list of {label,path,source} records. Each study PNG "
                           "should place the reference beside a matching untextured model view. Include source URLs "
                           "for external references. Use the game's coordinate, scale and animation conventions.")
                prompt += ("\nFinish the checkpointed shapes with reference-matched color, materials, lighting and "
                           "surface detail. Preserve the evaluated meshes and use those files for the final render. "
                           "Check close-ups and replay-size silhouettes, lighting and action."
                           if revision else "\nPrioritize form first. Match proportions and silhouette from multiple "
                           "views, including the hardest angle. Integrate the shapes into the playable scene now.")
                prompt += "\nFor headless Cycles rendering in the provided Docker image, disable scene.cycles.use_denoising."
                if refine:
                    prompt += "\nCorrect the mismatches in the selected clay study and render the same views again."
            evidence = state.get("visual_evidence", {})
            if evidence:
                prior = game_art.prior_phase(state, "game_revision" if revision else "game_shape" if refine else "game_visuals")
                prompt += game_fit.feedback(evidence[prior].get("fit", {}))
                if (revision or refine) and state.get("art_retry_notes"):
                    prompt += "\nLast comparison and requested corrections:\n" + state["art_retry_notes"]
                prompt += "\nImage review of your current build and the planning targets:\n" + evidence[
                    prior]["review"]["notes"]
                pacing = evidence[prior].get("pacing")
                if pacing and pacing["severe_slowdown"]:
                    prompt += (f"\nRepair the measured rendering regression before other visual changes. Real-time "
                               f"Chromium playback fell from {pacing['baseline_fps']:.1f} FPS to {pacing['fps']:.1f} "
                               "FPS in the same replay. Profile expensive per-frame drawing, especially repeated large "
                               "blurs, and cache reusable artwork. Keep the graphics improvements and controls.")
            if state.get("reference_review"):
                prompt += "\nSupplied reference details:\n" + state["reference_review"]["notes"]
            if state.get("browser_replay") and not self.config.commands.capture_game:
                game_review.prepare_pacing(self, state["browser_replay"])
                prompt += ("\nYou can measure real-time playback with the host's fixed viewport and controls: "
                           "run `node .agentic/in/game_capture.cjs` and inspect `.agentic/out/pacing.json`. "
                           "Compare that FPS with the implementation baseline before finishing.")
            if revision or refine:
                last = state.get("game_revision") or state.get("game_shape") or state["game_visuals"]
                if last.get("replay_error"):
                    prompt += "\nThe host restored the last working controls. Preserve this replay input:\n" + last["replay_error"]
                if last.get("gate_error"):
                    prompt += "\nThe host restored the last passing build. Fix this failure:\n" + last["gate_error"]
            result = self.session(state, "game_artist", "Revise game from screenshot feedback" if revision else
                                  "Refine reference geometry" if refine else "Improve game graphics and UI", prompt, "game_visuals", bash=True)
            candidate = base
            if self.workspace.changed_paths(base):
                candidate = self.commit(state, "Checkpoint game graphics and UI changes")
            pending = {"base": base, "candidate": candidate, "session": result.reason}
            state["visuals_awaiting_gates"] = pending
            self.save()
        if pending["candidate"] != state["head"]:
            raise ValueError("Game graphics checkpoint does not match the workspace revision")
        status = "no changes"
        if pending["candidate"] != pending["base"]:
            ok, feedback = self.own_gates()
            if ok:
                status = "passed host checks"
            else:
                self.workspace.restore(self.workspace.changed_paths(pending["base"]), pending["base"])
                self.commit(state, "Restore implementation after failed game graphics checks")
                self.event("game_visuals_gate_failed", {"feedback": feedback})
                pending["gate_error"] = feedback[-2000:]
                status = "restored implementation after failed host checks"
        result_key = "game_revision" if revision else "game_shape" if refine else "game_visuals"
        state[result_key] = {**pending, "status": status, "model": self.config.roles.game_artist}
        self.event("game_visuals_result", state[result_key])
        del state["visuals_awaiting_gates"]
        if state.get("visual_evidence"):
            state["next"] = "game_compare" if revision else "game_shape_review" if refine else "game_feedback"
        else:
            state["next"] = "acceptance" if state["acceptance_hash"] else "tester"

    def step_tester(self, state):
        if state["tester_mode"] == "fix":
            prompt = prompts.fix_tests(self.config, state["rulings_to_fix"], state["tester_feedback"])
        else:
            prompt = prompts.author_tests(self.config, state["criteria"], state["tester_feedback"])
            if state["tester_feedback"] and state["tester_feedback"].startswith("No acceptance test files"):
                spec = (self.workspace.path / "SPEC.md").read_text(encoding="utf-8")
                prompt += ("\n\nThe approved public specification is included below. Start by writing a small, "
                           "runnable test for the first criterion under the acceptance directory. Add further "
                           "cases in separate edits so completed tests survive a capped turn. Use the public "
                           "interface in this specification to choose the inputs and expected outcomes.\n\n" + spec)
        if self.config.agent.browser_test_batches and state["tester_mode"] == "author":
            from .browser_test_author import author
            author(self, state)
        elif self.config.agent.browser_test_batches and state.get("browser_test_drafts") and state["rulings_to_fix"]:
            from .browser_test_author import fix_ruled_cases
            fix_ruled_cases(self, state)
        elif (self.config.agent.kind == "opencode" and state["tester_mode"] == "author"
              and work_units.can_author_groups(self, state)):
            work_units.author_groups(self, state)
        else:
            self.session(state, "tester", "Acceptance tests", prompt, "tester", bash=True)
        problems = self.check_suite(state)
        if problems:
            self.commit(state, "Acceptance tests (rejected by host checks)")
            if state["counters"]["tester_fix"] >= self.config.limits.tester_fix_attempts:
                self.stop("The acceptance suite still failed host checks: " + problems[:500])
            state["counters"]["tester_fix"] += 1
            state.update(tester_feedback=problems, next="tester")
            return
        sha = self.commit(state, "Acceptance tests")
        state["counters"]["tester_fix"] = 0
        state.update(acceptance_hash=self.workspace.tree_hash(self.acceptance_dir), acceptance_commit=sha,
                     tester_feedback=None, tester_mode="author", rulings_to_fix=[], next="acceptance")

    def check_suite(self, state) -> str:
        """Coverage of every criterion and the red check: each test must fail on the empty project."""
        root = self.workspace.path / self.acceptance_dir
        files = [p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts] if root.is_dir() else []
        if not files:
            return f"No acceptance test files were written under {self.acceptance_dir}/."
        problems = []
        text = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in files)
        missing = [c for c in state["criteria"] if not re.search(rf"\b{re.escape(c)}\b", text)]
        if missing:
            problems.append("These acceptance criteria are not referenced by any test: " + ", ".join(missing))
        checked, self.group_red = self.group_red, None
        if checked and checked[:2] == (state["scaffold"], self.workspace.tree_hash(self.acceptance_dir)):
            results, command = checked[2:]
            self.event("red_result_reused", {"tests": results.total})
        else:
            with self.workspace.snapshot_with(state["scaffold"], self.acceptance_dir) as tree:
                results, command = self.run_acceptance(tree)
        if results is None or results.total == 0:
            problems.append("On the empty project the acceptance command produced no JUnit results. It must run "
                            f"and report every test as failing. Output:\n{command.output[-3000:]}")
        else:
            vacuous = results.passing + results.skipped
            if vacuous:
                problems.append("These tests pass or skip on an empty project, so they check nothing: "
                                + ", ".join(c.id for c in vacuous[:30]))
            state["suite_size"] = results.total
        self.event("red_check", {"ok": not problems})
        return "\n".join(problems)

    def step_acceptance(self, state):
        if self.workspace.tree_hash(self.acceptance_dir) != state["acceptance_hash"]:
            changed = [p for p in self.workspace.changed_paths(state["acceptance_commit"]) if matches(p, self.acceptance_dir)]
            self.workspace.restore(changed, state["acceptance_commit"])
            self.commit(state, "Restore acceptance tests")
            self.event("acceptance_restored", {"paths": changed})
        ok, feedback = self.own_gates(developer_tests=False)
        dev_ok, dev_feedback = self.developer_tests() if ok else (True, "")
        probe = state.get("execution_probe")
        focused = self.focused_failure(state) if ok and dev_ok and not probe else None
        results, command = (None, None) if not ok else focused or self.run_acceptance()
        if not ok:
            bugs = [{"test": "<build>", "message": feedback[-4000:]}]
            failing = ["<build>"]
        elif results is None or results.total == 0:
            bugs = [{"test": "<acceptance suite>", "message": command.output[-4000:]}]
            failing = ["<acceptance suite>"]
        else:
            bad = results.failing + results.skipped
            bugs = [{"test": c.id, "status": c.status, "message": c.message} for c in bad]
            failing = [c.id for c in bad]
            if not bad and not command.passed:
                bugs = [{"test": "<acceptance command>", "message": command.output[-4000:]}]
                failing = ["<acceptance command>"]
        if ok and not dev_ok:  # Reported alongside the acceptance results, not instead of them
            bugs.append({"test": "<developer tests>", "message": dev_feedback[-4000:]})
            failing.append("<developer tests>")
        whole_suite = failing[:1] in (["<build>"], ["<acceptance suite>"])
        count = max(state["suite_size"], 1) if whole_suite else len(failing)
        history = {"round": state["counters"]["repair"], "failing": count}
        if focused:
            history["scope"] = "previously failing cases"
        state["history"].append(history)
        self.event("focused_failure" if focused else "acceptance", {"failing": count, "tests": results.total if results else None})
        state["last_tested_suite"] = state["acceptance_hash"]
        state["last_failing"] = failing
        if probe and sorted(failing) == probe["failures"]:
            self.event("execution_probe_unresolved", probe)
            raise RuntimeError("Execution diagnosis persisted after a full gate retry: " + probe["evidence"])
        state.pop("execution_probe", None)
        if not failing:
            state.update(bugs=[], best_failing=0, no_progress_rounds=0, next="review")
            return
        if state["best_failing"] is None or count < state["best_failing"]:
            state.update(best_failing=count, no_progress_rounds=0)
        else:
            state["no_progress_rounds"] += 1
        if state["no_progress_rounds"] >= self.config.limits.no_progress_rounds:
            self.stop(f"No progress for {state['no_progress_rounds']} repair rounds; "
                      f"{count} failing test or check(s) remain: {', '.join(failing[:5])}")
        if state["counters"]["repair"] >= self.config.limits.repair_rounds:
            self.stop(f"Repair round limit reached with {count} failing test or check(s): {', '.join(failing[:5])}")
        previous = state.get("failure_checkpoint", {})
        # Compare content, including the frozen tests. Empty checkpoint commits are common.
        tree = self.workspace._git("rev-parse", "HEAD^{tree}").strip()
        repeated = (previous.get("tree") == tree and previous.get("failures") == sorted(failing)
                    and previous["round"] < state["counters"]["repair"])
        state["failure_checkpoint"] = {"tree": tree, "failures": sorted(failing), "round": state["counters"]["repair"]}
        # Legacy scripted transcripts enumerate fixed role calls and have no diagnosis turn.
        diagnose = repeated and self.config.agent.kind == "opencode"
        state.update(bugs=bugs[:self.config.limits.max_bugs_per_round], next="diagnose" if diagnose else "repair")

    def step_diagnose(self, state):
        previous = state.get("repair_hypotheses", [])
        prompt = ("The same failures recurred on identical tracked contents. Read the specification, failure "
                  "evidence and previous decisions. Identify the next causal hypothesis and a concrete "
                  "observation supporting it. Route product defects to implementation, disputed requirements "
                  "to independent arbitration, and suspected runner faults to a fresh execution probe. "
                  "Return only " + outputs.EXAMPLES["diagnosis.json"] + "\n" +
                  json.dumps({"failures": state["bugs"], "previous": previous, "upheld": state["upheld"]}))
        result = self.session(state, "repairer", "Diagnose unchanged failure", prompt, "readonly",
                              limit=self.config.limits.verdict_seconds)
        decision = self.output(state, "repairer", "diagnosis.json", result, prompt)
        if not decision.evidence.strip() or not decision.hypothesis.strip() or not decision.tests or not set(decision.tests) <= set(state["last_failing"]):
            self.stop("Repeated failure diagnosis lacked supporting evidence or an exact failing case")
        item = decision.model_dump()
        if item in previous:
            self.stop("Repeated the same failure diagnosis without new evidence")
        state.setdefault("repair_hypotheses", []).append(item)
        self.event("failure_routed", item)
        if decision.route == "dispute":
            tests = [t for t in decision.tests if not t.startswith("<") and t not in state["upheld"] and
                     state["disputes"].get(t, 0) - state.get("disputes_before_revision", {}).get(t, 0) < self.config.limits.disputes_per_test]
            if tests:
                state.update(next="arbitrate", pending_disputes=[{"test": t, "reason": decision.evidence,
                             "failure": next((b["message"] for b in state["bugs"] if b["test"] == t), "")} for t in tests])
                return
        if decision.route == "execution":
            state["execution_probe"] = {"failures": sorted(state["last_failing"]), "evidence": decision.evidence}
            state["next"] = "acceptance"
        else:
            state["next"] = "repair"

    def step_repair(self, state):
        bugs = self.write_input("bugs.json", state["bugs"])
        prompt = prompts.repair(self.config, bugs, state["upheld"])
        if state.get("repair_hypotheses"):
            prompt += "\nLatest diagnosis and proposed check:\n" + json.dumps(state["repair_hypotheses"][-1])
        if state.get("last_repair_summary"):
            prompt += "\nPrevious repairer's checkpoint notes:\n" + json.dumps(state["last_repair_summary"])
        observations = [o for o in state.get("repair_observations", []) if o["test"] in state["last_failing"]]
        if observations:
            prompt += ("\nSeparate host measurements on the indicated revisions. Reproduce them as needed. "
                       "Compare the test's preconditions and timing assumptions with SPEC.md.\n"
                       + json.dumps(observations))
        done = None
        if state.get("repair_awaiting_summary"):
            if state["repair_awaiting_summary"] != state["head"]:
                raise ValueError("Saved repair summary checkpoint differs from the working revision")
            prompt = ("Your previous repair is committed at " + state["head"] +
                      ". Inspect the saved changes, SPEC.md and the failing tests. Return only the done.json "
                      "object with your summary and any disputes using exact failing test IDs. "
                      "The host will rerun the suite.\n\n" + prompt)
            if self.config.agent.browser_test_batches and state.get("browser_test_drafts"):
                from .browser_test_author import repair_evidence
                prompt = repair_evidence(self, state)
                result = self.session(state, "repairer", "Summarize saved browser repair", prompt,
                                      "readonly", limit=480, reply_only=True)
            else:
                result = self.session(state, "repairer", "Recover saved repair summary", prompt, "readonly")
        elif self.config.agent.browser_checkpoint_recovery:
            from .browser_recovery import repair
            state["counters"]["repair"] += 1
            done = repair(self, state)
        else:
            state["counters"]["repair"] += 1
            result = self.builder_attempt(state, "repairer", "Repair", prompt)
        if done is None:
            done = self.output(state, "repairer", "done.json", result, prompt)
        state.pop("repair_awaiting_summary", None)
        self.commit(state, f"Repair round {state['counters']['repair']}")
        state["last_repair_summary"] = {"commit": state["head"], "summary": done.summary}
        disputes = []
        for dispute in done.disputes:
            test = next((t for t in state["last_failing"] if t == dispute.test or t.endswith("." + dispute.test)), None)
            attempts = state["disputes"].get(test, 0) - state.get("disputes_before_revision", {}).get(test, 0)
            if test and test not in state["upheld"] and attempts < self.config.limits.disputes_per_test:
                disputes.append({"test": test, "reason": dispute.reason,
                                 "failure": next((b.get("message", "") for b in state["bugs"] if b["test"] == test), "")})
        state.update(pending_disputes=disputes, next="arbitrate" if disputes else "acceptance")

    def step_arbitrate(self, state):
        disputes = self.write_input("disputes.json", state["pending_disputes"])
        prompt = prompts.arbitrate(self.config, disputes)
        if self.config.agent.browser_test_batches and state.get("browser_test_drafts"):
            from .browser_test_author import browser_evidence
            prompt += browser_evidence(self, state["pending_disputes"])
            tests = {item["test"] for item in state["pending_disputes"]}
            measurements = [item for item in state.get("repair_observations", []) if item["test"] in tests]
            if measurements:
                prompt += "\nSeparate measurements, with the revision and conditions of each run:\n" + json.dumps(measurements)
            result = self.session(state, "arbiter", "Arbitrate disputes", prompt, "readonly",
                                  limit=600, reply_only=True)
        else:
            result = self.session(state, "arbiter", "Arbitrate disputes", prompt, "readonly")
        rulings = self.output(state, "arbiter", "rulings.json", result, prompt)
        pending = {d["test"] for d in state["pending_disputes"]}
        to_fix, clarifications = [], []
        for ruling in rulings.rulings:
            test = next((t for t in pending if t == ruling.test or t.endswith("." + ruling.test)), None)
            if test is None:
                continue
            state["disputes"][test] = state["disputes"].get(test, 0) + 1
            if ruling.ruling == "app_wrong":
                state["upheld"].append(test)
            else:
                to_fix.append({"test": test, "explanation": ruling.explanation, "clarification": ruling.clarification})
                if ruling.clarification:
                    clarifications.append(ruling.clarification.strip())
        for test in pending - {r["test"] for r in to_fix} - set(state["upheld"]):
            state["disputes"][test] = state["disputes"].get(test, 0) + 1  # Unanswered disputes are spent
        if clarifications:
            spec = self.workspace.path / "SPEC.md"
            text = spec.read_text(encoding="utf-8")
            if "## Clarifications" not in text:
                text += "\n\n## Clarifications\n"
            spec.write_text(text + "".join(f"\n- {c}" for c in clarifications) + "\n", encoding="utf-8")
        self.commit(state, "Arbitration")
        self.event("arbitration", {"test_wrong": [r["test"] for r in to_fix], "upheld": state["upheld"]})
        state.pop("failure_checkpoint", None)  # A ruling supplies new evidence for the next repair.
        state["pending_disputes"] = []
        if to_fix:
            state.update(tester_mode="fix", rulings_to_fix=to_fix, tester_feedback=None, next="tester")
        else:
            state["next"] = "acceptance"

    def lint(self) -> tuple[str, list[dict]]:
        report, findings = [], []
        for command in self.config.commands.lint:
            result = self.run_command(command)
            report.append(f"$ {result.command}\nexit {result.exit_code}\n{result.output[-8000:]}")
            if not result.passed:
                findings.append({"severity": "major", "file": "", "line": None,
                                 "issue": f"Linter failed: {result.command}", "fix": result.output[-2000:]})
        return "\n\n".join(report) or "No linters configured.", findings

    def step_review(self, state):
        state["counters"]["review"] += 1
        lint_text, lint_findings = self.lint()
        diff = self.workspace.diff(state["scaffold"], exclude=self.acceptance_dir)
        if len(diff) > MAX_DIFF:
            diff = diff[:MAX_DIFF] + "\n[diff truncated; read the source files directly]\n"
        prompt = prompts.review(self.config, self.write_input("changes.diff", diff), self.write_input("lint.txt", lint_text))
        if self.config.agent.browser_checkpoint_recovery:
            from .browser_recovery import source_snapshot
            prompt += "\nTracked project sources:\n" + json.dumps(source_snapshot(self), ensure_ascii=False)
            prompt += "\nLint output:\n" + lint_text
            result = self.session(state, "reviewer", "Code review", prompt, "readonly", limit=600, reply_only=True)
        else:
            result = self.session(state, "reviewer", "Code review", prompt, "readonly")
        review = self.output(state, "reviewer", "review.json", result, prompt)
        findings = [f.model_dump() for f in review.findings] + lint_findings
        open_findings = [f for f in findings if f["severity"] in {"blocker", "major"}]
        state["minor_findings"] += [{"stage": f"review {state['counters']['review']}", **f}
                                    for f in findings if f["severity"] == "minor"]
        state["open_findings"] = open_findings
        self.event("review", {"open": len(open_findings), "minor": len(findings) - len(open_findings)})
        if open_findings and state["counters"]["fix"] < self.config.limits.review_rounds:
            state["next"] = "fix"
        else:
            state["next"] = "final"

    def step_fix(self, state):
        state["counters"]["fix"] += 1
        findings = self.write_input("findings.json", state["open_findings"])
        if self.config.agent.browser_checkpoint_recovery:
            from .browser_recovery import repair
            repair(self, state, findings=True)
        else:
            self.builder_attempt(state, "repairer", "Fix review findings", prompts.fix_findings(self.config, findings))
        self.commit(state, f"Review fixes {state['counters']['fix']}")
        # A regression from a review fix starts a fresh progress measurement for its repairs.
        state.update(best_failing=None, no_progress_rounds=0, next="acceptance")

    def step_final(self, state):
        results = {}
        ok, feedback = self.own_gates()
        results["own_gates"] = {"passed": ok, "detail": feedback[-2000:]}
        intact = self.workspace.tree_hash(self.acceptance_dir) == state["acceptance_hash"]
        acceptance, command = self.run_acceptance() if ok else (None, None)
        accepted = bool(acceptance and acceptance.total and not acceptance.failing and not acceptance.skipped
                        and command.passed and intact)
        results["acceptance"] = {"passed": accepted, "tests": acceptance.total if acceptance else 0,
                                 "failing": [c.id for c in acceptance.failing] if acceptance else [],
                                 "suite_unchanged": intact}
        lint_text, lint_findings = self.lint()
        results["lint"] = {"passed": not lint_findings}
        art = state.get("approved_game_art") or {}
        art_error = ("The modeled art pass did not deliver reviewed geometry and reference studies"
                     if state.get("is_game") and state.get("modeled_game_assets") and self.config.roles.game_artist
                     and not (art.get("geometry") and art.get("studies")) else "")
        if art.get("assets") or art.get("geometry"):
            try:
                delivery = game_review.capture(self,"delivery",replay=state.get("browser_replay"))
                game_art.verify(art,game_art.saved(self,"delivery"),locked=True)
                lock = game_art.local(self.workspace.path,game_art.LOCK)
                if game_art.read_json(lock) != game_art.pins(art):
                    raise game_art.AssetMismatch("Delivery lost the selected game art lock")
                if self.workspace.changed_paths(state.get("art_review_head") or state["head"]):
                    state["game_art_clips"] = game_art.compare(self,state.get("browser_replay"),"delivery",delivery)
            except (game_review.ReplayInputError, game_art.AssetMismatch) as error:
                art_error = str(error)
            results["game_art"] = {"passed":not art_error, "detail":art_error}
        blocking = state["open_findings"]
        complete = ok and accepted and not lint_findings and not blocking and not art_error
        reasons = [] if complete else [r for r, bad in (("own build or developer tests fail", not ok),
                                                        ("acceptance tests fail or changed", not accepted),
                                                        ("linters fail", bool(lint_findings)),
                                                        (f"{len(blocking)} blocker/major review finding(s) remain", bool(blocking))) if bad]
        if art_error:
            reasons.append(art_error)
        state["stop_reason"] = None if complete else "; ".join(reasons)
        self.finish(state, "completed" if complete else "incomplete", results)

    def step_stop(self, state):
        self.finish(state, "incomplete", {})

    def finish(self, state, status: str, gates: dict):
        state.update(status=status, next="end")
        report = {"status": status, "reason": state["stop_reason"], "gates": gates, "counters": state["counters"],
                  "acceptance_history": state["history"], "open_findings": state["open_findings"],
                  "minor_findings": state["minor_findings"], "scope_violations": state["scope_violations"],
                  "disputes": state["disputes"], "upheld_tests": state["upheld"],
                  "elapsed_seconds": state["elapsed_seconds"], "final_commit": self.workspace.head()}
        if "game_visuals" in state:
            report["game_visuals"] = state["game_visuals"]
            for key in ("artist_vision", "shape_outcome", "finish_outcome", "selected_art_phase", "shape_round", "finish_round"):
                if key in state:
                    report[key] = state[key]
            report["visual_review_status"] = "compared" if "review" in state.get("visual_evidence", {}).get("revised", {}) else "no completed pixel comparison"
            for key in ("game_revision", "reference_images", "reference_review", "planning_images", "browser_replay", "visual_evidence", "frame_rate_fallback", "approved_game_art", "game_art_clips", "art_research", "shape_phase"):
                if key in state:
                    report[key] = state[key]
        state["report"] = report
        (self.dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        (self.dir / "report.md").write_text(render(report), encoding="utf-8")
        self.event("finished", {"status": status, "reason": state["stop_reason"]})


def render(report: dict) -> str:
    lines = [f"# Build {report['status']}", ""]
    if report["reason"]:
        lines += [f"Reason: {report['reason']}", ""]
    lines += [f"- Elapsed: {report['elapsed_seconds'] / 60:.1f} min",
              f"- Rounds: " + ", ".join(f"{k} {v}" for k, v in report["counters"].items()),
              f"- Final commit: `{report['final_commit']}`"]
    if "game_visuals" in report:
        visual = report["game_visuals"]
        lines.append(f"- Game graphics and UI ({visual['model']}): {visual['status']}")
        if "game_revision" in report:
            lines.append(f"- Graphics revision: {report['game_revision']['status']}")
        lines.append(f"- Screenshot review: {report.get('visual_review_status', 'unavailable')}")
        for title, check in report.get("artist_vision", {}).items():
            lines.append(f"- {title} · direct vision {'verified' if check['passed'] else 'unavailable, reviewer only'}")
        for stage in ("shape", "finish"):
            if stage + "_outcome" in report:
                lines.append(f"- {stage.title()} · {report[stage + '_outcome']} · {report.get(stage + '_round', 0)} revisions")
        if "selected_art_phase" in report:
            lines.append(f"- Selected art · {report['selected_art_phase']}")
        shape = report.get("shape_phase")
        if shape and not report["visual_evidence"][shape].get("fit"):
            lines.append("- Shape selection used visual review only. No matched silhouette masks were available.")
        for clip in report.get("game_art_clips", []):
            if clip.get("path"):
                lines.append(f"- [{clip['asset']} in the same scene, previous and selected]({clip['path']})")
            else:
                lines.append(f"- {clip['asset']} comparison unavailable: {clip['unavailable']}")
        for phase, entry in report.get("visual_evidence", {}).items():
            for view, fit in entry.get("fit", {}).items():
                lines.append(f"- {phase} · {view} silhouette overlap {fit['iou']:.1%}")
            if "review" in entry:
                review = entry["review"]
                lines.append(f"\n[{phase} comparison]({review['sheet']}) ({review['model']})\n\n{review['notes']}")
                for image in entry["images"]:
                    if "animation" in image:
                        lines.append(f"\n[{phase} animation]({image['animation']})")
    if report["acceptance_history"]:
        lines.append("- Failing acceptance tests by round: " + " -> ".join(str(h["failing"]) for h in report["acceptance_history"]))
    if report["gates"]:
        lines += ["", "## Final gates", "", "| Gate | Result | Detail |", "| --- | --- | --- |"]
        for name, gate in report["gates"].items():
            detail = {k: v for k, v in gate.items() if k != "passed" and v not in ("", [], None)}
            text = "; ".join(f"{k}: {', '.join(map(str, v[:10])) if isinstance(v, list) else v}" for k, v in detail.items())
            lines.append(f"| {name.replace('_', ' ')} | {'pass' if gate['passed'] else 'FAIL'} | "
                         f"{text.replace('|', '/').replace(chr(10), ' ')[:300]} |")
    else:
        lines += ["", "No final gates ran: the build stopped before the final step."]
    for title, key in (("Open review findings", "open_findings"), ("Minor findings", "minor_findings")):
        if report[key]:
            lines += ["", f"## {title}", ""]
            lines += [f"- [{f['severity']}] {f.get('file') or ''}{':' + str(f['line']) if f.get('line') else ''} "
                      f"{f.get('issue') or f.get('problem', '')}" for f in report[key]]
    if report["scope_violations"]:
        lines += ["", "## Reverted out-of-scope edits", ""]
        lines += [f"- {v['role']}: {', '.join(v['paths'][:10])}" for v in report["scope_violations"]]
    return "\n".join(lines) + "\n"
