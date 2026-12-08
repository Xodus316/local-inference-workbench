# Agentic Build

A from-scratch build workflow that works the way you would in a chat window: plan, build with tools, have a different model test it, repair, review, and finish when the host's own checks pass.

```
prompt -> plan -> plan check -> implement + self-test
       -> game graphics and UI (replay, vision critique, one Seal2 revision and comparison)
       -> independent tests <-> repair -> review -> fix -> back to tests -> done
```

Agentic Build is the engine for General coding. LangGraph routes between steps. Models work through bounded OpenCode sessions. The host measures progress from Git diffs, exit codes and JUnit results. [General coding setup](../docs/general-coding-workflow.md)

**Status: prototype.** The workflow logic is covered by CPU tests with scripted agents. The first live trial (Windows, RTX 3090) confirmed OpenCode inside the sandbox, the HyperQwen and Ollama hand-offs and the networking; its Wordfreq run stopped at the plan step because the planner answered in chat instead of writing a file, which led to the reply contract below.

## Context budget

OpenCode keeps `context - output_tokens` for the conversation and compacts the session when a turn reaches it. A large output reservation therefore shrinks working memory: in snake-2, `hyperqwen-xhigh` with 65,536 of 98,304 reserved compacted 19 times in two sessions, at about 33K tokens each time, and re-read the same files after every summary. The builders now use `high` thinking with 32,768 reserved, leaving 65,536 for the conversation; medium and high share one HyperQwen server. A turn whose reasoning reaches the output limit ends the session with `length`, and the host runs the gates and retries as usual. The Gemma profiles keep 16,384 of 32,768, because their planner and reviewer turns use up to about 10K output tokens.

## Builder sessions

Small decisions use a fresh, tool-free session when the complete tracked text and task inputs fit the model's budget. Larger projects retain file tools. The default first decision budget is six minutes (`limits.verdict_seconds`). Each role still uses its configured model. Consecutive groups on the same pinned model reuse the resident backend with fresh conversations.

The independent tester writes small groups of criteria (soft target `limits.test_group_size`, default three). Explicitly linked criteria stay together. The host discovers and runs each group against the empty control before checkpointing it. A later group can use the regular tester tools when its framework needs shared fixtures. Passing the final gate still requires the entire frozen suite, developer checks and review.

Projects can configure cheap commands in `commands.preflight` and a focused JUnit command in `commands.focused_tests`. The latter reads exact previously failing case IDs from `.agentic/in/failed-tests.json` and writes `{junit}`. The bundled unittest command supports this automatically. Unknown selections, incomplete reports or any improvement trigger the full suite. Repeating the same failures after a repair on an identical tracked tree triggers a short diagnosis before another implementation attempt. Docker launch failures retry once and preserve the stage for resumption if the retry fails.

An implementer or repairer **attempt** is a time box of `limits.builder_session_seconds` (20 minutes in the examples). After each attempt the host runs the gates, and the next attempt starts with their result, plus a note when the previous one ran out of time.

- If a session ends because one turn used the whole output allowance on reasoning (finish reason `length`), the host continues within the same attempt, with a note to work in smaller steps, as long as at least two minutes of the attempt remain. In snake-3b, three of four attempts ended this way before writing a file, and each had cost a whole attempt. These continuations are counted as `output_limit_continuations`, and session events carry `ended_at_output_limit`.
- If the build passes but the implementer's own developer tests still fail after the last implement attempt, the run continues to independent testing instead of stopping. Those tests can be wrong themselves: in snake-3b they asserted the wrong restart behaviour, and the game passed 14 of 15 held-out cases. The failures go to the repairer as `<developer tests>`, alongside the acceptance results, and the final gate still requires them to pass. A failing build still stops implementation.

## Sandbox image

Agents can read anything in their image. `sandbox.must_not_exist` lists paths that must not be there, such as a held-out evaluator; before the first step the host checks them in the image and refuses to run if any exist. The Snake example uses `agentic-build/snake-agent`, built by `examples/snake-agent.Dockerfile` from the pinned verifier with `/opt/evaluation` removed.

## Replies and files

Agents write **code and tests** with tools. **Documents and verdicts** are the session's final reply, the way you would read an answer in a chat window: the planner replies with the spec, and the plan checker, reviewer, arbiter and builders end with one JSON object. The host saves and validates the reply, so no step depends on a model choosing to call a write tool.

- `SPEC.md`: an outer ```` ```markdown ```` fence and any preamble before the first heading are removed. A `SPEC.md` the planner wrote with a tool in the same session is used only if the reply has no criteria.
- Plan revisions: the planner gets the current `SPEC.md` in its prompt and is told to change only what the blockers require. It may answer a blocker it thinks is mistaken in a final `## Responses to plan check` section. The host removes that section from `SPEC.md` and gives it to the next plan check, together with the diff from the previous version. The checker withdraws blockers the planner disproved, and treats anything the revision dropped as a blocker. Unverified beliefs about what a tool can do are `minor`.
- JSON: the whole reply if it is JSON, otherwise the last top-level JSON value in it (fenced or not), validated against the step's schema. Prose before the verdict may contain braces or example objects. Objects nested in an array or wrapper are never promoted, and a wrong-shaped last value fails. A valid `.agentic/out/<name>` file is accepted when the reply is not.
- OpenCode checks for context overflow after every turn, including the answer. When it compacts a session right after a turn that ended normally, it writes a summary turn and sends itself "Continue if you have next steps", so the model carries on from a summary of a finished task. The host watches the event stream and stops the session at that point, keeping the answer. Summary turns are never taken as replies, and earlier turns that ended normally are checked when the final reply is unusable. For Gemma profiles OpenCode compacts once a turn reaches `context - output_tokens` (16,384 of 32,768). Mid-task compaction is left alone.
- An unusable reply gets `output_fix_attempts` retries. The retry is a fresh session that is given the original task, its previous reply and why it was rejected. These retries are counted as `output_fixes` and do not use up `plan_revisions`, which counts plan-checker revisions only.

## Steps

| Step | Who | What the host checks |
| --- | --- | --- |
| Plan | Planner | The planner replies with the spec; the host saves it as `SPEC.md` and requires acceptance criteria `AC-1`, `AC-2`, ... |
| Plan check | Plan checker | Blockers go back to the planner, up to `plan_revisions` times. Optional human approval (`approve_plan`). |
| Implement | Implementer | Writes code and its own tests, runs and fixes them. Host reruns setup, build and developer tests; failures go back, up to `implement_attempts`. |
| Game graphics and UI | Seal2 and local vision reviewer | Compare the planning mockup, supplied references and gameplay at a fixed viewport. Seal2 makes one revision from the screenshot critique. The host retains the frames and reruns the gates. |
| Independent tests | Tester | May write only under `tests/acceptance/`. Every `AC-n` must appear in a test, and every test must fail on the plan-only project (red check). Problems go back, up to `tester_fix_attempts`. |
| Acceptance | Host | Runs the frozen suite (restored if anything changed it). Failures become bug reports for repair. |
| Repair | Repairer | Fixes the app; edits to tests are reverted. May dispute a test, which the arbiter rules on from `SPEC.md` alone. A `test_wrong` or `spec_ambiguous` ruling sends that test back to the tester. |
| Review | Reviewer | Linters run first; failures count as major findings. Blocker and major findings go to Fix, then back to Acceptance. Review gets at most `review_rounds` fix rounds. |
| Final | Host | Clean rerun of build, developer tests, the unchanged acceptance suite and linters. Writes `report.md` and `report.json`. |

The run stops with an `incomplete` report when the failing-test count fails to improve for `no_progress_rounds` rounds, after `repair_rounds`, or at `wall_clock_seconds`.

## Models on one RTX 3090

Use `--general-lineup PATH/TO/state/general-lineup-pin.json` on the start command
to use the installed General models with either example. The run saves the exact
deployment hash and role assignments for resume. Planning and independent testing
use General's planner and test author. The implementer owns developer tests.
Review fixes use General's repairer, and test disputes use its plan checker.
This option uses the shipped backend owners and model bridges with the installed deployment pin.
The workflow uses its build and acceptance gates and a per-turn output
reservation of up to 32,768 tokens to leave room for tool sessions.

| Role | Example profile | Model |
| --- | --- | --- |
| Planner, arbiter | `gemma-26b-planner` | Ollama `gemma4:26b-a4b-it-mtp-q4_K_M` |
| Plan checker | `hyperqwen-medium` | HyperQwen: Qwen 3.8 27B W4A16 AutoRound-fast, medium thinking |
| Implementer, repairer, fixer | `hyperqwen-high` | HyperQwen, high thinking, 98,304 context, 32,768 output |
| Tester, reviewer | `gemma-31b` | Ollama `gemma4:31b-iq4_xs` |

`kind: "hyperqwen"` starts an owned vLLM container from the pinned allowlist in `examples/hyperqwen/native_launch_profile.py`: image digest, model directory, vLLM settings and the model and cache volumes. The API key is generated per run and passed by environment variable name, never in a command line. Both HyperQwen profiles share one container; reasoning effort is a per-session OpenCode setting.

Only one model is resident at a time. Before HyperQwen starts, resident Ollama models are unloaded (`keep_alive: 0`). Before a Gemma session, the HyperQwen container is stopped. All servers are stopped and removed when the command exits.

## Setup (Windows, Docker Desktop)

1. Use the HyperQwen image and the `hyperqwen-commerce-models` and `hyperqwen-commerce-cache` volumes already provisioned for the workbench.
2. In Ollama, `ollama pull` the Gemma tags, or edit the profiles to match `ollama list`.
3. Download the **Linux x64** OpenCode release you validated (1.19.0) and set `sandbox.opencode_binary` to its path. It is mounted read-only into each sandbox.
4. Install the workbench: `pip install -e .`

## Run

```powershell
python -m agentic_build start --config agentic_build\examples\snake.config.json --run runs\snake-1 --prompt-file snake-prompt.txt
python -m agentic_build status --run runs\snake-1
python -m agentic_build resume --run runs\snake-1    # after Ctrl-C, a failure, or a code fix
python -m agentic_build approve --run runs\snake-1   # when approve_plan is true
```

A run directory holds `state.json`, `events.jsonl`, one transcript per session in `sessions/`, `report.md`/`report.json`, and `workspace/`, the git repository with one commit per step. Resume resets the workspace to the last commit and reruns the interrupted step.

## Configuration

- `commands`: owned by you, not the models. `acceptance` must write JUnit XML to `{junit}`. `{python}` expands to the sandbox's Python. `.agentic/tools/junit_unittest.py` turns Python unittest discovery into JUnit XML without extra packages.
- `sandbox.kind: "docker"`: gates run with `--network none`. Agent sessions join `agent_network`, which also holds HyperQwen and is created if missing. Ollama is reached through `host.docker.internal`.
- `sandbox.kind: "local"`: everything runs on this machine. Agents get no shell unless `allow_host_shell` is true. Intended for tests and trusted experiments.
- `limits`: every loop is bounded. The defaults match the 2-hour ceiling.

The Gemma profiles advertise a 32,768-token context to OpenCode, but Ollama's
OpenAI-compatible endpoint uses the server's context length and silently drops
the start of a prompt that does not fit. So activating an Ollama profile loads
the model and reads the context Ollama actually gave it from `/api/ps`; if it is
smaller than the profile's `context`, the step fails before any session, with a
resumable error. Fix it by giving the model a larger context in Ollama, either
an alias created from a Modelfile with `PARAMETER num_ctx 32768` (only that
model) or `OLLAMA_CONTEXT_LENGTH=32768` for the whole server, or lower the
profile's `context`. If Ollama does not report the context, the activation
event carries a warning instead. The first Windows trial loaded the 31B alias
at 8192 with the existing server settings.

## Verify on first run

- OpenCode's Linux binary runs inside the sandbox image. Both images are glibc-based.
- Sandboxed agents reach HyperQwen by container name on `agentic-build`, and Ollama at `host.docker.internal:11434`.
- OpenCode honours the path-scoped `edit` permissions. The host also enforces write scope from the git diff, so this is defence in depth.
- Gemma's thinking setting through Ollama's OpenAI-compatible endpoint. The profiles leave `reasoning_effort` unset for Gemma.
- 32K context is enough for Gemma's tool sessions once Ollama loads it (the host now refuses a smaller loaded context).
- Each model follows the reply contract: the planner's final message is the spec, and verdict steps end with only the JSON object.

## Known limits

- The tester is told to test only through the public interface, and may write only tests. It can still read the source; full black-box isolation would need a separate checkout.
- Agent containers on `agentic-build` are not cut off from the internet. Use an internal network plus containerised Ollama to close that.
- HyperQwen ownership is simplified compared with the workbench's audited receipts: a named and labelled container, stopped and removed on exit.
- No reference implementation is required, so a wrong test can survive if it fails on the empty project and nobody disputes it. Disputes and the review catch some of these, not all.
