"""Contract-first, two-model workflow engine (Option B prototype).

Phase 1 (Verifier resident once):
    plan_contract -> plan_check (with blocker ratchet) -> author_tests (against stubs + strict red check)
Phase 2 (GPU swap #1 -> Builder resident once):
    implement (blind to acceptance tests) -> plugin.after_implement -> acceptance <-> repair
    (with automatic best-commit rollback on regression + failing-set diagnosis trigger)
Phase 3 (GPU swap #2 -> Verifier resident once):
    arbitrate (if disputes) -> review -> [optional fix -> acceptance] -> final
"""
from __future__ import annotations

import json
import math
import shutil
import time
import traceback
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from agentic_build import junit
from agentic_build.workspace import Workspace, matches

from . import prompts, red_check
from .config import Config, ModelProfile
from .llm import HttpLLMClient, LLMClient
from .plugins import DomainPlugin, get_plugin
from .runner import JUNIT, CommandResult, make_runner
from .schemas import (
    ArbitrationOutput,
    DiagnosisOutput,
    FailureSnapshot,
    PlanAndContract,
    PlanCheckResult,
    PlannerDocQueries,
    ReviewOutput,
    TestBatchOutput,
    WorkflowState,
)
from .tool_loop import ScopePolicy, normalize_relpath, run_tool_loop

STEPS = (
    "plan_contract",
    "plan_check",
    "author_tests",
    "implement",
    "acceptance",
    "diagnose",
    "repair",
    "arbitrate",
    "review",
    "fix",
    "final",
    "stop",
)


class GraphEnvelope(TypedDict):
    state: dict[str, Any]


class WorkflowStopped(Exception):
    """Expected workflow stop (exhausted budget, unresolvable gate, or wall-clock cap)."""


@dataclass
class ResolvedEndpoint:
    model_name: str
    base_url: str
    model_id: str
    api_key: str | None = None


class SimpleModelLease:
    """Tracks single-GPU residency and exact swap counts across roles."""

    def __init__(self, config: Config, log: Callable[[str, dict[str, Any]], None]):
        self.config = config
        self.log = log
        self.active: str | None = None

    def acquire(self, model_name: str, state: WorkflowState) -> ResolvedEndpoint:
        profile = self.config.models[model_name]
        if self.active is not None and self.active != model_name:
            state.gpu_swaps += 1
            self.log("gpu_swap", {"from": self.active, "to": model_name, "total_swaps": state.gpu_swaps})
        self.active = model_name
        state.active_model = model_name
        return ResolvedEndpoint(model_name=model_name, base_url=profile.base_url, model_id=profile.model)

    def close(self) -> None:
        self.active = None


def resolve_tier(config: Config, workspace: Workspace, prompt: str) -> str:
    if config.tier != "auto":
        return config.tier
    if config.plugin == "browser":
        return "interactive"
    # Existing seeded project with tracked source files -> localized fast path
    tracked = [
        p for p in workspace._git("ls-files").splitlines()
        if p and p not in {".gitignore", "SPEC.md"} and not p.startswith(".agentic/")
    ]
    if tracked and len(prompt) < 1500:
        return "localized"
    return "standard"


class _ResearchArtifactStore:
    """Durable per-run JSON artifact store matching orchestrator.research.WebResearch's receipt protocol."""

    def __init__(self, root: Path):
        self.root = root / "research"
        self.root.mkdir(parents=True, exist_ok=True)

    def artifact(self, run_id: str, stage: str, kind: str) -> Path:
        return self.root / f"{stage}-{kind}.json"

    def save_artifact(self, run_id: str, stage: str, kind: str, data: Any) -> None:
        path = self.artifact(run_id, stage, kind)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)


class WorkflowRun:
    def __init__(
        self,
        directory: str | Path,
        config: Config,
        *,
        llm: LLMClient | None = None,
        runner: Any = None,
        plugin: DomainPlugin | None = None,
        lease: Any = None,
        researcher: Any = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.dir = Path(directory).resolve()
        self.config = config
        self.workspace = Workspace(self.dir / "workspace")
        self.state_path = self.dir / "state.json"
        self.llm: LLMClient = llm or HttpLLMClient()
        self.plugin: DomainPlugin = plugin or get_plugin(config.plugin)
        self.clock = clock
        self.runner = runner or self._make_runner(config)
        if lease is not None:
            self.lease = lease
        elif config.general_lineup_pin:
            from .lineup_lease import GeneralLineupLease
            self.lease = GeneralLineupLease(config, self.dir, config.general_lineup_pin, self.event)
        else:
            self.lease = SimpleModelLease(config, self.event)
        self.researcher = researcher
        self.state: WorkflowState | None = (
            WorkflowState.model_validate_json(self.state_path.read_text(encoding="utf-8-sig"))
            if self.state_path.exists()
            else None
        )
        self._step_deadline: float | None = None
        self.checkpoint_guard: Callable[[], None] | None = None
        self.external_deadline: float | None = None

    def approve_plan(self) -> None:
        assert self.state is not None
        if self.state.status != "awaiting_approval":
            raise ValueError(f"Run is {self.state.status}, not awaiting plan approval")
        self.state.plan_approved = True
        self.state.status = "paused"
        self.state.next_step = self.state.resume_at or "author_tests"
        self.state.resume_at = self.state.next_step
        self.save()
        self.event("plan_approved", {"next_step": self.state.next_step})

    @staticmethod
    def _make_runner(config: Config):
        return make_runner(config.sandbox)

    @classmethod
    def create(
        cls,
        directory: str | Path,
        config: Config,
        prompt: str,
        *,
        seed_dir: str | Path | None = None,
        **kwargs,
    ) -> "WorkflowRun":
        directory = Path(directory).resolve()
        if directory.exists():
            raise FileExistsError(f"{directory} already exists; use resume")
        directory.mkdir(parents=True)
        (directory / "config.json").write_text(config.model_dump_json(indent=2), encoding="utf-8")
        run = cls(directory, config, **kwargs)
        head = run.workspace.init()
        if seed_dir is not None:
            src = Path(seed_dir).resolve()
            for item in sorted(src.rglob("*")):
                if ".git" in item.parts or "__pycache__" in item.parts:
                    continue
                if item.is_file():
                    dest = run.workspace.path / item.relative_to(src)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(item, dest)
            head = run.workspace.commit("Seed existing project")
        run.plugin.install_harness(run.workspace.path)
        tier = resolve_tier(config, run.workspace, prompt)
        first_step = "author_tests" if tier == "localized" else "plan_contract"
        criteria = ["AC-1"] if tier == "localized" else []
        state = WorkflowState(
            run_id=uuid.uuid4().hex,
            prompt=prompt,
            tier=tier,
            next_step=first_step,
            head=head,
            scaffold_commit=head,
            contract_commit=head,
            criteria=criteria,
        )
        run.state = state
        run.save()
        run.event("created", {"tier": tier, "plugin": run.plugin.name, "first_step": first_step})
        return run

    # ---- Persistence & Telemetry ----------------------------------------------------------------

    def save(self) -> None:
        assert self.state is not None
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(self.state.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(self.state_path)

    def event(self, kind: str, data: dict[str, Any] | None = None) -> None:
        line = {"time": time.time(), "kind": kind, **(data or {})}
        with (self.dir / "events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, default=str) + "\n")

    @property
    def acceptance_dir(self) -> str:
        return self.config.commands.acceptance_dir.strip("/")

    def commit(self, state: WorkflowState, message: str) -> str:
        state.head = self.workspace.commit(message)
        self.event("commit", {"message": message, "sha": state.head})
        return state.head

    # ---- Execution & Graph ----------------------------------------------------------------------

    def execute(self) -> WorkflowState:
        assert self.state is not None
        state = self.state
        if state.status in {"completed", "incomplete", "awaiting_approval"}:
            return state
        if state.status in {"failed", "paused"} and state.resume_at:
            state.next_step = state.resume_at
        state.status = "running"
        state.resume_at = None
        state.error = None
        self.save()

        if self.config.sandbox.kind == "docker" and self.config.sandbox.must_not_exist:
            found = self.runner.present(self.config.sandbox.must_not_exist, self.workspace.path)
            if found:
                state.status = "failed"
                state.resume_at = state.next_step
                state.error = f"Forbidden paths exist in sandbox image: {', '.join(found)}"
                self.save()
                return state

        graph = StateGraph(GraphEnvelope)
        for name in STEPS:
            graph.add_node(name, self._wrap_step(name))
        routes = {**{n: n for n in STEPS}, END: END}
        router = lambda env: env["state"]["next_step"] if env["state"]["next_step"] in STEPS else END
        graph.add_conditional_edges(START, router, routes)
        for name in STEPS:
            graph.add_conditional_edges(name, router, routes)
        try:
            graph.compile().invoke({"state": state.model_dump()}, {"recursion_limit": 200})
        finally:
            self.lease.close()
        return self.state

    def _wrap_step(self, name: str):
        def node(envelope: GraphEnvelope) -> GraphEnvelope:
            state = self.state = WorkflowState.model_validate(envelope["state"])
            started = self.clock()
            wall_deadline = started + self.config.limits.wall_clock_seconds - state.elapsed_seconds
            self._step_deadline = (
                min(wall_deadline, self.external_deadline)
                if self.external_deadline is not None
                else wall_deadline
            )
            step_name = name
            if name not in {"final", "stop"} and state.elapsed_seconds >= self.config.limits.wall_clock_seconds:
                state.stop_reason = f"Wall-clock limit ({self.config.limits.wall_clock_seconds}s) reached"
                step_name = "stop"
            if state.head:
                self.workspace.reset(state.head)
            self.plugin.install_harness(self.workspace.path)
            if self.checkpoint_guard is not None:
                try:
                    self.checkpoint_guard()
                except BaseException:
                    state.status = "paused"
                    state.resume_at = step_name
                    state.next_step = "end"
                    self._settle(started)
                    raise
            self.event("step_start", {"step": step_name})
            try:
                getattr(self, "step_" + step_name)(state)
            except WorkflowStopped as stopped:
                state.stop_reason = str(stopped)
                state.next_step = "stop"
            except KeyboardInterrupt:
                state.status = "paused"
                state.resume_at = step_name
                state.next_step = "end"
                self._settle(started)
                raise
            except Exception as err:
                if type(err).__name__ in {"WorkflowPaused", "RunCancelled"}:
                    state.status = "paused"
                    state.resume_at = step_name
                    state.next_step = "end"
                    self._settle(started)
                    raise
                state.status = "failed"
                state.resume_at = step_name
                state.next_step = "end"
                state.error = f"{type(err).__name__}: {err}"
                self.event("step_failed", {"step": step_name, "error": state.error, "tb": traceback.format_exc()[-2000:]})
            self._settle(started)
            return {"state": state.model_dump()}

        return node

    def _settle(self, started: float) -> None:
        assert self.state is not None
        self._step_deadline = None
        self.state.elapsed_seconds = round(self.state.elapsed_seconds + (self.clock() - started), 3)
        self.state.head = self.workspace.head()
        self.save()

    # ---- Helpers: LLM & Host Gates --------------------------------------------------------------

    def _remaining_timeout(self, default: int) -> int:
        if self._step_deadline is None:
            return default
        left = math.ceil(self._step_deadline - self.clock())
        if left <= 0:
            raise WorkflowStopped(f"Wall-clock limit ({self.config.limits.wall_clock_seconds}s) reached")
        return max(1, min(default, left))

    def _structured(self, state: WorkflowState, role: str, messages: list[dict[str, Any]], schema_model: type):
        model_name, profile = self.config.profile_for(role)
        endpoint = self.lease.acquire(model_name, state)
        started = self.clock()
        res = self.llm.complete_structured(
            role=role,
            model_name=model_name,
            base_url=endpoint.base_url,
            model_id=endpoint.model_id,
            api_key=endpoint.api_key,
            profile=profile,
            messages=messages,
            schema_model=schema_model,
            timeout=self._remaining_timeout(self.config.limits.llm_timeout_seconds),
            retries=self.config.limits.structured_retries,
        )
        self.event("llm_structured", {
            "role": role, "model": model_name, "schema": schema_model.__name__,
            "seconds": round(self.clock() - started, 2), "retries": res.retries,
            "prompt_tokens": res.usage.prompt_tokens, "completion_tokens": res.usage.completion_tokens,
        })
        return res.value

    def _tool_session(
        self,
        state: WorkflowState,
        role: str,
        label: str,
        system_prompt: str,
        user_prompt: str,
        scope: ScopePolicy,
        *,
        mask_paths: list[str] | None = None,
    ):
        model_name, profile = self.config.profile_for(role)
        endpoint = self.lease.acquire(model_name, state)
        started = self.clock()
        seq = sum(state.counters.values())
        transcript = self.dir / "sessions" / f"{seq:03d}-{role}-{label}.json"

        def _run_cmd(cmd: str) -> tuple[int | None, str]:
            r = self.run_command(cmd, mask_paths=mask_paths)
            return r.exit_code, r.output

        result = run_tool_loop(
            llm=self.llm,
            role=role,
            model_name=model_name,
            base_url=endpoint.base_url,
            model_id=endpoint.model_id,
            api_key=endpoint.api_key,
            profile=profile,
            workspace=self.workspace.path,
            scope=scope,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            run_cmd=_run_cmd,
            max_turns=self.config.limits.max_tool_turns,
            timeout=self._remaining_timeout(self.config.limits.llm_timeout_seconds),
            max_output_chars=self.config.limits.max_tool_output_chars,
            transcript_path=transcript,
        )
        self.event("tool_session", {
            "role": role, "model": model_name, "label": label, "ok": result.ok,
            "reason": result.reason, "turns": result.turns, "compactions": result.compactions,
            "files_modified": result.files_modified,
            "seconds": round(self.clock() - started, 2),
        })
        return result

    def run_command(self, command: str, cwd: Path | None = None, *, mask_paths: list[str] | None = None) -> CommandResult:
        started = self.clock()
        timeout = self._remaining_timeout(self.config.limits.command_timeout_seconds)
        try:
            res = self.runner.run(command, cwd or self.workspace.path, timeout, mask_paths=mask_paths)
        except TypeError:
            res = self.runner.run(command, cwd or self.workspace.path, timeout)
        self.event("command", {
            "command": command, "exit_code": res.exit_code, "timed_out": res.timed_out,
            "seconds": round(self.clock() - started, 3),
        })
        return res

    def run_own_gates(self, *, include_dev_tests: bool = True) -> tuple[bool, str, str | None]:
        c = self.config.commands
        gates = [("setup", c.setup), ("build", c.build)]
        if include_dev_tests and c.dev_tests:
            gates.append(("dev_tests", c.dev_tests))
        for label, cmd in gates:
            if not cmd:
                continue
            res = self.run_command(cmd)
            if not res.passed:
                return False, f"{label} failed (`{res.command}`, exit {res.exit_code}):\n{res.output[-5000:]}", label
        return True, "", None

    def run_acceptance(self, cwd: Path | None = None) -> tuple[junit.Results | None, CommandResult]:
        root = cwd or self.workspace.path
        report = root / JUNIT
        report.parent.mkdir(parents=True, exist_ok=True)
        report.unlink(missing_ok=True)
        res = self.run_command(self.config.commands.acceptance, root)
        return junit.read(report), res

    def run_lint(self) -> tuple[str, list[dict[str, Any]]]:
        chunks, findings = [], []
        for cmd in self.config.commands.lint:
            res = self.run_command(cmd)
            chunks.append(f"$ {res.command}\nexit {res.exit_code}\n{res.output[-4000:]}")
            if not res.passed:
                findings.append({
                    "severity": "major", "file": "", "line": None,
                    "issue": f"Linter failed: {res.command}", "fix": res.output[-2000:],
                })
        return "\n\n".join(chunks) or "No linters configured.", findings

    def _read_commit_files(self, sha: str, *, exclude_acceptance: bool = True) -> dict[str, str]:
        """Read regular text files directly from a specific Git commit (keeps tester blind to implementation)."""
        files: dict[str, str] = {}
        for rel in self.workspace._git("ls-tree", "-r", "--name-only", sha).splitlines():
            if not rel or rel == ".gitignore" or rel.startswith(".agentic/"):
                continue
            if exclude_acceptance and matches(rel, self.acceptance_dir):
                continue
            try:
                files[rel] = self.workspace._git("show", f"{sha}:{rel}")
            except RuntimeError:
                continue
        return files

    def _read_acceptance_files(self) -> dict[str, str]:
        root = self.workspace.path / self.acceptance_dir
        if not root.is_dir():
            return {}
        out: dict[str, str] = {}
        for p in sorted(root.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts:
                out[p.relative_to(self.workspace.path).as_posix()] = p.read_text(encoding="utf-8", errors="replace")
        return out

    def _resolve_researcher(self):
        if self.researcher is not None:
            return self.researcher
        from orchestrator.research import create_researcher
        return create_researcher(self.config.planner_research)

    def _run_planner_research(self, state: WorkflowState) -> dict[str, Any]:
        """Run optional host-owned public doc lookup once per run while Model A is already resident."""
        cfg = self.config.planner_research
        if not cfg.enabled:
            return {"status": "disabled", "provider": cfg.provider, "queries": [], "sources": [], "errors": []}
        msgs = prompts.planner_doc_queries_messages(self.config, state.prompt)
        proposed: PlannerDocQueries = self._structured(state, "planner", msgs, PlannerDocQueries)
        queries = proposed.queries[: cfg.max_queries]
        if not queries:
            report = {"status": "skipped", "provider": cfg.provider, "queries": [], "sources": [], "errors": []}
        else:
            provider = self._resolve_researcher()
            if not provider.available():
                report = {
                    "ok": False,
                    "status": "unavailable",
                    "provider": cfg.provider,
                    "queries": queries,
                    "sources": [],
                    "errors": [provider.readiness().get("reason") or "unavailable"],
                }
            else:
                store = _ResearchArtifactStore(self.dir)
                report = provider.search(
                    queries,
                    store,
                    state.run_id,
                    guard=lambda: self._remaining_timeout(cfg.timeout_seconds),
                    stage_prefix="planner_doc_search",
                )
        state.planner_documentation = report
        self.save()
        self.event("planner_research", {
            "provider": cfg.provider,
            "status": report.get("status"),
            "queries": report.get("queries", []),
            "sources": len(report.get("sources", [])),
            "errors": report.get("errors", []),
        })
        return report

    # ---- Phase 1: Architect / Verifier (Contract-First) -----------------------------------------

    def step_plan_contract(self, state: WorkflowState) -> None:
        state.counters["plan"] += 1
        if state.planner_documentation is None:
            self._run_planner_research(state)
        spec_path = self.workspace.path / "SPEC.md"
        prior_spec = spec_path.read_text(encoding="utf-8") if spec_path.is_file() else None
        stub_errors: list[str] = []

        for attempt in range(self.config.limits.structured_retries + 1):
            msgs = prompts.plan_and_contract_messages(
                self.config, self.plugin, state.prompt,
                prior_spec=prior_spec,
                blockers=state.active_plan_blockers or None,
                stub_errors=stub_errors or None,
                planner_docs=state.planner_documentation,
            )
            plan: PlanAndContract = self._structured(state, "planner", msgs, PlanAndContract)
            stub_errors = self.plugin.validate_contract(self.workspace.path, plan)
            for entry in plan.contract_files:
                try:
                    rel = normalize_relpath(entry.path)
                except ValueError as err:
                    stub_errors.append(str(err))
                    continue
                if matches(rel, self.acceptance_dir) or matches(rel, "tests") or rel == "SPEC.md":
                    stub_errors.append(f"Contract stub cannot occupy {rel} (keep contract_files strictly to minimal app interface stubs, never tests/)")
            if not stub_errors:
                break
            self.event("contract_stub_rejected", {"attempt": attempt + 1, "errors": stub_errors})
        else:
            raise WorkflowStopped("Contract stubs failed validation: " + "; ".join(stub_errors[:5]))

        # Write SPEC.md and executable contract stubs cleanly from scaffold_commit
        assert state.scaffold_commit is not None
        self.workspace.reset(state.scaffold_commit)
        self.plugin.install_harness(self.workspace.path)
        spec_path.write_text(plan.render_spec_md(), encoding="utf-8", newline="\n")
        written_paths: list[str] = []
        for entry in plan.contract_files:
            rel = normalize_relpath(entry.path)
            target = self.workspace.path / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(entry.content, encoding="utf-8", newline="\n")
            written_paths.append(rel)

        sha = self.commit(state, f"Plan & contract stubs v{state.counters['plan']}")
        state.contract_commit = sha
        state.contract_paths = written_paths
        state.criteria = [c.id for c in plan.acceptance_criteria]
        if self.config.skip_plan_check:
            if self.config.approve_plan and not state.plan_approved:
                state.status = "awaiting_approval"
                state.resume_at = "author_tests"
                state.next_step = "end"
            else:
                state.next_step = "author_tests"
        else:
            state.next_step = "plan_check"

    def step_plan_check(self, state: WorkflowState) -> None:
        spec_md = (self.workspace.path / "SPEC.md").read_text(encoding="utf-8")
        contracts = {p: (self.workspace.path / p).read_text(encoding="utf-8") for p in state.contract_paths if (self.workspace.path / p).is_file()}
        msgs = prompts.plan_check_messages(
            self.config, state.prompt, spec_md, contracts,
            prior_blockers=state.active_plan_blockers if state.plan_checked_once else None,
            locked_minors=state.locked_plan_minors if state.plan_checked_once else None,
            planner_docs=state.planner_documentation,
        )
        check: PlanCheckResult = self._structured(state, "plan_checker", msgs, PlanCheckResult)

        # Blocker Ratchet: revision rounds cannot promote prior minor items or invent unrelated blockers.
        blockers: list[dict[str, Any]] = []
        minors: list[dict[str, Any]] = []
        locked_minor_texts = {m["problem"].strip().lower() for m in state.locked_plan_minors}
        for issue in check.issues:
            dumped = issue.model_dump()
            if issue.severity == "blocker":
                is_ratcheted = (
                    state.plan_checked_once
                    and (
                        issue.problem.strip().lower() in locked_minor_texts
                        or (state.active_plan_blockers and not issue.addresses_prior_blocker)
                    )
                )
                if is_ratcheted:
                    dumped["severity"] = "minor"
                    dumped["ratcheted_from_blocker"] = True
                    minors.append(dumped)
                    self.event("plan_blocker_ratcheted", {"problem": issue.problem[:200]})
                else:
                    blockers.append(dumped)
            else:
                minors.append(dumped)

        state.plan_checked_once = True
        state.locked_plan_minors.extend(minors)
        state.minor_findings.extend({"stage": "plan", **m} for m in minors)

        if blockers:
            if state.counters["plan"] > self.config.limits.plan_revisions:
                raise WorkflowStopped(f"Plan still had {len(blockers)} unresolved blocker(s) after {self.config.limits.plan_revisions} revision(s)")
            state.active_plan_blockers = blockers
            state.next_step = "plan_contract"
            return

        state.active_plan_blockers = []
        if self.config.approve_plan and not state.plan_approved:
            state.status = "awaiting_approval"
            state.resume_at = "author_tests"
            state.next_step = "end"
            return
        state.next_step = "author_tests"

    def step_author_tests(self, state: WorkflowState) -> None:
        """Author black-box acceptance tests strictly against contract_commit (never implementation)."""
        localized = state.tier == "localized"
        spec_md = (
            state.prompt if localized
            else (self.workspace.path / "SPEC.md").read_text(encoding="utf-8")
        )
        # Always author against contract_commit (stubs) or scaffold_commit (existing repo), never app implementation
        base_sha = state.contract_commit or state.scaffold_commit
        assert base_sha is not None
        contract_files = self._read_commit_files(base_sha, exclude_acceptance=True)
        existing_tests = self._read_acceptance_files()

        if state.tester_mode == "fix":
            batches = [state.criteria]
        else:
            remaining = [c for c in state.criteria if c not in state.tested_criteria]
            size = self.config.limits.test_group_size
            batches = [remaining[i:i + size] for i in range(0, len(remaining), size)] or [state.criteria]

        acc_root = self.workspace.path / self.acceptance_dir
        acc_root.mkdir(parents=True, exist_ok=True)
        feedback = state.tester_feedback

        if self.config.tester_uses_tools:
            allowed_reads = {"SPEC.md", *state.contract_paths}
            acc = self.acceptance_dir
            scope = ScopePolicy(
                can_read=lambda p: (
                    p in allowed_reads
                    or matches(p, acc)
                    or matches(p, ".agentic/tools")
                    or (localized and not p.startswith(".git/"))
                ),
                can_write=lambda p: matches(p, acc),
                allow_shell=self.config.sandbox.allow_host_shell or self.config.sandbox.kind == "docker",
            )
            for attempt in range(self.config.limits.test_author_attempts):
                state.counters["tester_attempts"] += 1
                sys_p, user_p = prompts.author_tests_tool_prompts(
                    self.config, self.plugin, spec_md, contract_files, state.criteria,
                    feedback=feedback,
                    rulings=state.rulings_to_fix if state.tester_mode == "fix" else None,
                    localized_mode=localized,
                )
                mask_paths = self.plugin.tester_mask_paths(self.workspace.path) if state.tester_mode == "fix" else []
                self._tool_session(
                    state, "tester", f"tests-{state.counters['tester_attempts']}", sys_p, user_p, scope,
                    mask_paths=mask_paths,
                )
                with self.workspace.snapshot_with(base_sha, self.acceptance_dir) as snap:
                    self.plugin.install_harness(snap)
                    red_results, cmd = self.run_acceptance(snap)
                report = red_check.validate_acceptance_suite(
                    acceptance_root=acc_root,
                    expected_criteria=state.criteria,
                    red_results=red_results,
                    command_output=cmd.output,
                )
                self.event("red_check", {"ok": report.ok, "suite_size": report.suite_size, "problems": report.problems[:5]})
                if report.ok:
                    state.tested_criteria = list(state.criteria)
                    state.suite_size = report.suite_size
                    feedback = None
                    break
                feedback = "\n".join(report.problems)
            else:
                raise WorkflowStopped(f"Independent tests failed red-check validation: {feedback}")
        else:
            for batch in batches:
                batch_ok = False
                for _ in range(self.config.limits.test_author_attempts):
                    state.counters["tester_attempts"] += 1
                    msgs = prompts.author_tests_messages(
                        self.config, self.plugin, spec_md, contract_files, batch,
                        feedback=feedback,
                        rulings=state.rulings_to_fix if state.tester_mode == "fix" else None,
                        existing_tests=existing_tests or None,
                        localized_mode=localized,
                    )
                    draft: TestBatchOutput = self._structured(state, "tester", msgs, TestBatchOutput)

                    # Validate paths stay strictly under acceptance_dir
                    staged_paths: list[Path] = []
                    backups: dict[Path, str | None] = {}
                    path_error: str | None = None
                    for entry in draft.files:
                        try:
                            rel = normalize_relpath(entry.path)
                        except ValueError as err:
                            path_error = str(err)
                            break
                        if not matches(rel, self.acceptance_dir):
                            rel = f"{self.acceptance_dir}/{rel}"
                        dest = self.workspace.path / rel
                        backups[dest] = dest.read_text(encoding="utf-8") if dest.is_file() else None
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_text(entry.content, encoding="utf-8", newline="\n")
                        staged_paths.append(dest)

                    if path_error:
                        feedback = path_error
                        for dest, old in backups.items():
                            if old is None and dest.exists():
                                dest.unlink()
                            elif old is not None:
                                dest.write_text(old, encoding="utf-8")
                        continue

                    # Strict red check against contract stubs (not empty dir, not implementation!)
                    with self.workspace.snapshot_with(base_sha, self.acceptance_dir) as snap:
                        self.plugin.install_harness(snap)
                        red_results, cmd = self.run_acceptance(snap)

                    expected_so_far = list(dict.fromkeys([*state.tested_criteria, *batch]))
                    report = red_check.validate_acceptance_suite(
                        acceptance_root=acc_root,
                        expected_criteria=expected_so_far,
                        red_results=red_results,
                        command_output=cmd.output,
                    )
                    self.event("red_check", {"ok": report.ok, "suite_size": report.suite_size, "problems": report.problems[:5]})
                    if report.ok:
                        state.tested_criteria = expected_so_far
                        state.suite_size = report.suite_size
                        existing_tests = self._read_acceptance_files()
                        feedback = None
                        batch_ok = True
                        break

                    # Revert failed batch draft and retry with exact diagnostics
                    for dest, old in backups.items():
                        if old is None and dest.exists():
                            dest.unlink()
                        elif old is not None:
                            dest.write_text(old, encoding="utf-8")
                    feedback = "\n".join(report.problems)

                if not batch_ok:
                    raise WorkflowStopped(f"Independent tests for {batch} failed red-check validation: {feedback}")

        sha = self.commit(state, "Frozen independent acceptance tests")
        state.acceptance_commit = sha
        state.acceptance_hash = self.workspace.tree_hash(self.acceptance_dir)
        state.tester_feedback = None
        state.rulings_to_fix = []
        was_fix = state.tester_mode == "fix"
        state.tester_mode = "author"
        state.next_step = "acceptance" if was_fix else "implement"

    # ---- Phase 2: Lead Builder (Warm Resident Implementation + Repair) --------------------------

    def step_implement(self, state: WorkflowState) -> None:
        state.counters["implement"] += 1
        localized = state.tier == "localized"
        spec_md = state.prompt if localized else (self.workspace.path / "SPEC.md").read_text(encoding="utf-8")
        sys_p, user_p = prompts.implement_prompts(
            self.config, spec_md, state.contract_paths,
            plugin=self.plugin, feedback=state.implement_feedback, localized_mode=localized,
        )
        # Builder is BLIND to acceptance tests during initial implementation!
        acc = self.acceptance_dir
        scope = ScopePolicy(
            can_read=lambda p: not matches(p, acc) and not p.startswith(".git/"),
            can_write=lambda p: not matches(p, acc) and p != "SPEC.md" and not p.startswith(".agentic/"),
            allow_shell=self.config.sandbox.allow_host_shell or self.config.sandbox.kind == "docker",
        )
        self._tool_session(
            state, "implementer", f"impl-{state.counters['implement']}", sys_p, user_p, scope,
            mask_paths=[self.acceptance_dir],
        )
        ok, feedback, failed_gate = self.run_own_gates(include_dev_tests=True)
        self.commit(state, f"Implementation attempt {state.counters['implement']}" + ("" if ok else " (gates failing)"))

        if ok:
            state.implement_feedback = None
            self.plugin.after_implement(self, state)
            state.next_step = "acceptance"
        elif state.counters["implement"] < self.config.limits.implement_attempts:
            state.implement_feedback = feedback
            state.next_step = "implement"
        elif failed_gate == "dev_tests":
            # Build passes; let frozen acceptance tests + repairer resolve developer test discrepancies
            self.event("dev_tests_deferred", {"attempt": state.counters["implement"]})
            state.implement_feedback = None
            self.plugin.after_implement(self, state)
            state.next_step = "acceptance"
        else:
            raise WorkflowStopped(f"Implementation failed {failed_gate} after {state.counters['implement']} attempts: {feedback[:400]}")

    def step_acceptance(self, state: WorkflowState) -> None:
        # Guarantee acceptance test integrity
        if state.acceptance_hash and self.workspace.tree_hash(self.acceptance_dir) != state.acceptance_hash:
            changed = [p for p in self.workspace.changed_paths(state.acceptance_commit) if matches(p, self.acceptance_dir)]
            self.workspace.restore(changed, state.acceptance_commit)
            self.commit(state, "Restore frozen acceptance tests")
            self.event("acceptance_restored", {"paths": changed})

        build_ok, build_fb, _ = self.run_own_gates(include_dev_tests=False)
        dev_ok, dev_fb = True, ""
        if build_ok and self.config.commands.dev_tests:
            dev_res = self.run_command(self.config.commands.dev_tests)
            if not dev_res.passed:
                dev_ok = False
                dev_fb = f"dev_tests failed (`{dev_res.command}`, exit {dev_res.exit_code}):\n{dev_res.output[-5000:]}"
        results, cmd = self.run_acceptance() if build_ok else (None, None)

        bugs: list[dict[str, Any]] = []
        failing: list[str] = []
        if not build_ok:
            bugs = [{"test": "<build>", "message": build_fb[-3000:]}]
            failing = ["<build>"]
        elif results is None or results.total == 0:
            bugs = [{"test": "<acceptance suite>", "message": (cmd.output if cmd else "")[-3000:]}]
            failing = ["<acceptance suite>"]
        else:
            bad = results.failing + results.skipped
            bugs = [{"test": c.id, "status": c.status, "message": c.message} for c in bad]
            failing = [c.id for c in bad]
            if not bad and cmd and not cmd.passed:
                bugs = [{"test": "<acceptance command>", "message": cmd.output[-3000:]}]
                failing = ["<acceptance command>"]
        if build_ok and not dev_ok:
            bugs.append({"test": "<dev_tests>", "message": dev_fb[-3000:]})
            failing.append("<dev_tests>")

        whole_suite_fail = failing[:1] in (["<build>"], ["<acceptance suite>"])
        count = max(state.suite_size, 1) if whole_suite_fail else len(failing)
        sig = sorted(failing)

        # Automatic best-commit rollback on repair regression
        rolled_back = False
        if (
            state.counters["repair"] > 0
            and state.best_commit is not None
            and state.best_failing is not None
            and count > state.best_failing
        ):
            diff_preview = self.workspace.diff(state.best_commit, exclude=self.acceptance_dir)[:600]
            self.workspace.restore(self.workspace.changed_paths(state.best_commit), state.best_commit)
            self.commit(state, f"Rollback repair regression ({count} > best {state.best_failing})")
            state.counters["rollbacks"] += 1
            rolled_back = True
            state.failed_repair_notes.append(
                f"Repair round {state.counters['repair']} regressed failing count from {state.best_failing} to {count} "
                f"(failing: {', '.join(sig[:5])}); rolled back. Diff excerpt:\n{diff_preview}"
            )
            self.event("repair_rollback", {"from_failing": count, "restored_best": state.best_failing, "commit": state.best_commit})
            # Re-measure or preserve best failure state so repairer retries from best_commit
            count = state.best_failing
            state.no_progress_rounds += 1
        elif count == 0:
            state.best_failing = 0
            state.best_commit = state.head
            state.no_progress_rounds = 0
        elif state.best_failing is None or count < state.best_failing:
            state.best_failing = count
            state.best_commit = state.head
            state.no_progress_rounds = 0
        else:
            state.no_progress_rounds += 1

        state.failure_history.append(FailureSnapshot(
            round=state.counters["repair"],
            failing_count=count,
            failing_ids=sig,
            commit=state.head or "",
            rolled_back=rolled_back,
        ))
        self.event("acceptance", {"failing": count, "rolled_back": rolled_back, "tests": results.total if results else 0})

        if count == 0:
            state.bugs = []
            state.last_failing = []
            state.consecutive_same_failures = 0
            skip_rev = (state.tier == "localized" and self.config.skip_review_for_localized) or self.config.limits.review_rounds == 0
            state.next_step = "final" if skip_rev else "review"
            return

        if state.no_progress_rounds >= self.config.limits.no_progress_rounds:
            raise WorkflowStopped(f"No progress for {state.no_progress_rounds} rounds; {count} failing: {', '.join(sig[:5])}")
        if state.counters["repair"] >= self.config.limits.repair_rounds:
            raise WorkflowStopped(f"Repair round limit ({self.config.limits.repair_rounds}) reached; {count} failing: {', '.join(sig[:5])}")

        if not rolled_back:
            state.bugs = bugs
            state.last_failing = failing

        # Trigger diagnosis whenever the exact failing test set repeats (even if git tree changed!)
        effective_sig = sorted(state.last_failing) if rolled_back else sig
        if effective_sig == state.previous_failing_signature and state.counters["repair"] > 0:
            state.consecutive_same_failures += 1
        else:
            state.consecutive_same_failures = 1
        state.previous_failing_signature = effective_sig

        state.next_step = "diagnose" if state.consecutive_same_failures >= 2 else "repair"

    def step_diagnose(self, state: WorkflowState) -> None:
        state.counters["diagnose"] += 1
        spec_md = state.prompt if state.tier == "localized" else (self.workspace.path / "SPEC.md").read_text(encoding="utf-8")
        test_sources = self._read_acceptance_files()
        msgs = prompts.diagnose_messages(
            spec_md, state.bugs, state.diagnoses, state.upheld_tests,
            test_sources=test_sources or None,
        )
        diag: DiagnosisOutput = self._structured(state, "repairer", msgs, DiagnosisOutput)
        dumped = diag.model_dump()
        if dumped in state.diagnoses:
            raise WorkflowStopped("Diagnosis repeated an identical hypothesis without new evidence")
        state.diagnoses.append(dumped)
        state.consecutive_same_failures = 0
        self.event("diagnosis", dumped)

        if diag.route in {"dispute", "execution"} and state.counters["arbitrate"] < self.config.limits.max_arbitrations:
            eligible = [
                t for t in diag.tests
                if not t.startswith("<")
                and t not in state.upheld_tests
                and state.dispute_counts.get(t, 0) < self.config.limits.disputes_per_test
            ]
            if eligible:
                state.pending_disputes = [
                    {"test": t, "reason": diag.evidence, "failure": next((b["message"] for b in state.bugs if b["test"] == t), "")}
                    for t in eligible
                ]
                state.next_step = "arbitrate"
                return
        state.next_step = "repair"

    def step_repair(self, state: WorkflowState) -> None:
        state.counters["repair"] += 1
        sys_p, user_p = prompts.repair_prompts(
            self.config, state.bugs,
            upheld=state.upheld_tests,
            diagnoses=state.diagnoses,
            rollback_notes=state.failed_repair_notes,
        )
        acc = self.acceptance_dir
        # Repairer can READ failing acceptance tests, but WRITE is strictly blocked at tool-call time
        scope = ScopePolicy(
            can_read=lambda p: not p.startswith(".git/"),
            can_write=lambda p: not matches(p, acc) and p != "SPEC.md" and not p.startswith(".agentic/"),
            allow_shell=self.config.sandbox.allow_host_shell or self.config.sandbox.kind == "docker",
        )
        res = self._tool_session(state, "repairer", f"repair-{state.counters['repair']}", sys_p, user_p, scope)
        self.commit(state, f"Repair round {state.counters['repair']}")

        disputes = []
        if state.counters["arbitrate"] < self.config.limits.max_arbitrations:
            for d in res.summary.disputes:
                matched = next((t for t in state.last_failing if t == d.test or t.endswith("." + d.test)), None)
                if (
                    matched
                    and not matched.startswith("<")
                    and matched not in state.upheld_tests
                    and state.dispute_counts.get(matched, 0) < self.config.limits.disputes_per_test
                ):
                    disputes.append({
                        "test": matched,
                        "reason": d.reason,
                        "failure": next((b["message"] for b in state.bugs if b["test"] == matched), ""),
                    })
        state.pending_disputes = disputes
        state.next_step = "arbitrate" if disputes else "acceptance"

    # ---- Phase 3: Independent Verifier (Arbitration + Review) -----------------------------------

    def step_arbitrate(self, state: WorkflowState) -> None:
        state.counters["arbitrate"] += 1
        spec_md = state.prompt if state.tier == "localized" else (self.workspace.path / "SPEC.md").read_text(encoding="utf-8")
        msgs = prompts.arbitrate_messages(spec_md, state.pending_disputes, self._read_acceptance_files())
        out: ArbitrationOutput = self._structured(state, "arbiter", msgs, ArbitrationOutput)

        pending_ids = {d["test"] for d in state.pending_disputes}
        to_fix, clarifications = [], []
        for ruling in out.rulings:
            matched = next((t for t in pending_ids if t == ruling.test or t.endswith("." + ruling.test)), None)
            if not matched:
                continue
            if ruling.ruling == "app_wrong":
                state.dispute_counts[matched] = state.dispute_counts.get(matched, 0) + 1
                if matched not in state.upheld_tests:
                    state.upheld_tests.append(matched)
            else:
                # Test was ruled defective or spec ambiguous; reset per-test dispute quota so a
                # still-broken rewritten test can be disputed again (bounded by max_arbitrations).
                state.dispute_counts.pop(matched, None)
                to_fix.append(ruling.model_dump())
                if ruling.clarification.strip():
                    clarifications.append(ruling.clarification.strip())

        if clarifications and (self.workspace.path / "SPEC.md").is_file():
            spec = self.workspace.path / "SPEC.md"
            text = spec.read_text(encoding="utf-8")
            if "## Clarifications" not in text:
                text += "\n\n## Clarifications\n"
            spec.write_text(text + "".join(f"\n- {c}" for c in clarifications) + "\n", encoding="utf-8")
        self.commit(state, "Arbitration")
        state.pending_disputes = []
        state.previous_failing_signature = []
        state.consecutive_same_failures = 0
        self.event("arbitration", {"upheld": state.upheld_tests, "to_fix": [r["test"] for r in to_fix]})

        if to_fix:
            state.tester_mode = "fix"
            state.rulings_to_fix = to_fix
            state.next_step = "author_tests"
        else:
            state.next_step = "acceptance"

    def step_review(self, state: WorkflowState) -> None:
        state.counters["review"] += 1
        lint_text, lint_findings = self.run_lint()
        spec_md = state.prompt if state.tier == "localized" else (self.workspace.path / "SPEC.md").read_text(encoding="utf-8")
        base_sha = state.scaffold_commit or state.head
        diff_text = self.workspace.diff(base_sha, exclude=self.acceptance_dir)
        budget = max(8000, self.config.inline_char_budget("reviewer", spec_md + lint_text))
        if len(diff_text) > budget:
            diff_text = diff_text[:budget] + "\n... [diff truncated to model budget] ..."
        msgs = prompts.review_messages(spec_md, diff_text, lint_text)
        review: ReviewOutput = self._structured(state, "reviewer", msgs, ReviewOutput)

        all_findings = [f.model_dump() for f in review.findings] + lint_findings
        state.open_findings = [f for f in all_findings if f["severity"] in {"blocker", "major"}]
        state.minor_findings.extend({"stage": f"review-{state.counters['review']}", **f} for f in all_findings if f["severity"] == "minor")
        self.event("review", {"open": len(state.open_findings), "minor": len(all_findings) - len(state.open_findings)})

        if state.open_findings and state.counters["fix"] < self.config.limits.review_rounds:
            state.next_step = "fix"
        else:
            state.next_step = "final"

    def step_fix(self, state: WorkflowState) -> None:
        state.counters["fix"] += 1
        sys_p, user_p = prompts.fix_findings_prompts(self.config, state.open_findings)
        acc = self.acceptance_dir
        scope = ScopePolicy(
            can_read=lambda p: not p.startswith(".git/"),
            can_write=lambda p: not matches(p, acc) and p != "SPEC.md" and not p.startswith(".agentic/"),
            allow_shell=self.config.sandbox.allow_host_shell or self.config.sandbox.kind == "docker",
        )
        self._tool_session(state, "fixer", f"fix-{state.counters['fix']}", sys_p, user_p, scope)
        self.commit(state, f"Review fixes {state.counters['fix']}")
        state.open_findings = []
        state.next_step = "acceptance"

    def step_final(self, state: WorkflowState) -> None:
        gates: dict[str, dict[str, Any]] = {}
        ok, fb, failed_gate = self.run_own_gates(include_dev_tests=True)
        gates["own_gates"] = {"passed": ok, "detail": fb[-1000:]}
        intact = (state.acceptance_hash is None) or (self.workspace.tree_hash(self.acceptance_dir) == state.acceptance_hash)
        # Always run acceptance unless build/setup itself failed, so a flaky dev test never misreports acceptance as 0 tests.
        can_run_acc = ok or failed_gate == "dev_tests"
        results, cmd = self.run_acceptance() if can_run_acc else (None, None)
        accepted = bool(results and results.total and not results.failing and not results.skipped and cmd and cmd.passed and intact)
        gates["acceptance"] = {
            "passed": accepted,
            "tests": results.total if results else 0,
            "failing": [c.id for c in results.failing] if results else [],
            "suite_unchanged": intact,
        }
        _, lint_findings = self.run_lint()
        gates["lint"] = {"passed": not lint_findings, "issues": len(lint_findings)}
        gates.update(self.plugin.final_checks(self, state))

        complete = ok and accepted and not lint_findings and not state.open_findings and all(g.get("passed", True) for g in gates.values())
        reasons = []
        if not ok:
            reasons.append("build or developer tests failed")
        if not accepted:
            reasons.append("acceptance tests failed or changed")
        if lint_findings:
            reasons.append("linters failed")
        if state.open_findings:
            reasons.append(f"{len(state.open_findings)} open review finding(s)")
        state.stop_reason = None if complete else "; ".join(reasons)
        self._finish(state, "completed" if complete else "incomplete", gates)

    def step_stop(self, state: WorkflowState) -> None:
        self._finish(state, "incomplete", {})

    def _finish(self, state: WorkflowState, status: str, gates: dict[str, Any]) -> None:
        state.status = status
        state.next_step = "end"
        report = {
            "status": status,
            "tier": state.tier,
            "plugin": self.plugin.name,
            "reason": state.stop_reason,
            "gpu_swaps": state.gpu_swaps,
            "elapsed_seconds": state.elapsed_seconds,
            "counters": state.counters,
            "gates": gates,
            "failure_history": [f.model_dump() for f in state.failure_history],
            "open_findings": state.open_findings,
            "minor_findings": state.minor_findings,
            "upheld_tests": state.upheld_tests,
            "planner_research": (
                {
                    "provider": state.planner_documentation.get("provider"),
                    "status": state.planner_documentation.get("status"),
                    "queries": state.planner_documentation.get("queries", []),
                    "sources": len(state.planner_documentation.get("sources", [])),
                }
                if state.planner_documentation
                else None
            ),
            "final_commit": self.workspace.head(),
        }
        state.report = report
        (self.dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        (self.dir / "report.md").write_text(render_report(report), encoding="utf-8")
        self.event("finished", {"status": status, "gpu_swaps": state.gpu_swaps, "reason": state.stop_reason})


def render_report(report: dict[str, Any]) -> str:
    lines = [
        f"# Build v2 — {report['status']}",
        "",
        f"- **Tier:** `{report['tier']}` · **Plugin:** `{report['plugin']}`",
        f"- **GPU swaps:** {report['gpu_swaps']} · **Elapsed:** {report['elapsed_seconds']:.1f}s",
        f"- **Counters:** " + ", ".join(f"{k}={v}" for k, v in report["counters"].items()),
        f"- **Final commit:** `{report['final_commit']}`",
    ]
    if report.get("reason"):
        lines.insert(2, f"> Reason: {report['reason']}\n")
    if report.get("failure_history"):
        curve = " -> ".join(
            f"{h['failing_count']}{'(rollback)' if h['rolled_back'] else ''}" for h in report["failure_history"]
        )
        lines.append(f"- **Acceptance failures:** {curve}")
    if report.get("gates"):
        lines += ["", "## Final gates", "", "| Gate | Passed | Detail |", "| --- | --- | --- |"]
        for name, gate in report["gates"].items():
            detail = {k: v for k, v in gate.items() if k != "passed" and v not in ("", [], None)}
            lines.append(f"| {name} | {'PASS' if gate.get('passed') else 'FAIL'} | {json.dumps(detail)[:200]} |")
    return "\n".join(lines) + "\n"
