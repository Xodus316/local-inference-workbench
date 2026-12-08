# General coding with Agentic Build

General coding uses Agentic Build for new projects. The planner writes observable acceptance criteria, the plan checker reviews them, and the implementer writes the application and developer tests. An independent model authors acceptance tests against the public specification. The host qualifies those tests against an empty project, freezes their contents, and runs them against the implementation. Repair, dispute arbitration, code review and final verification use the same run directory and Git history.

## Graphics and UI for games

1. **Planning.** The planner draws the intended game view in an SVG block in `SPEC.md`. The host renders it to `visual-evidence/planning/plan.png` before plan approval. Supply reference screenshots using the Workbench Build form, repeated CLI `--visual-reference path.png` arguments, or the Build request’s `visual_references` array of `{label, png_base64}` objects. The run keeps the original PNGs and a local vision reviewer describes them for the planner. Reference URLs and research captions remain text. A new game’s first gameplay screenshot comes after implementation.
2. **Implementation and first art pass.** HyperInkling builds the game. For static browser games the plan checker specifies the entry page, public controls and three successive gameplay moments. The host replays them in Chromium at 1440 × 900 with a fixed clock and random seed, then samples another 900 ms of animation. The vision reviewer compares those images with the planning targets. Seal2 gets the written observations and edits the working game.
3. **One informed revision.** The host reruns the project checks and recaptures the same encounter. The reviewer identifies up to three visible problems for Seal2 to address. After that revision, the host repeats the checks and capture. If an art pass breaks a configured gate, the host restores the revision that preceded that pass. Independent testing proceeds on the resulting game.
4. **Comparison.** Open `report.md` in the run directory for the labeled side-by-side frames, animation and reviewer’s assessment. The original PNGs, hashes, replay actions, revision IDs, model, review time and output tokens per second are recorded in the run artifacts. The comparison covers the graphics-stage revisions. Subsequent gameplay repairs have their own commits. [Starship comparison and screenshots](starship-duel-graphics-2026-12-07.md)

The browser capture uses Node, Playwright and Chromium from the project’s sandbox image. The local image reviewer uses an installed Ollama model that reports vision capability. Set `vision_model` in the project profile to select a tag. The default discovers an installed vision model. Review uses CPU to leave the coding GPU available. An existing loopback service is reached on `vision_port` (default 11434). If it is offline, the host can start a temporary local Ollama process using the installed executable. A reviewer outage leaves a resumable checkpoint with the screenshots already saved.

Games served by an application server and native games can supply `commands.capture_game` to replay the same encounter in the project environment and write three PNGs to `.agentic/out/frame-1.png` through `frame-3.png`. The built-in motion capture accompanies the static browser replay. Games without a supported capture path retain the single art pass and the report identifies the missing pixel comparison.

When the GPU is reserved for the run, set `vision_device` to `gpu`. The host releases the coding model, runs the local vision model in a temporary Ollama process, and closes that process before Seal2’s next turn. A broken entry point or input selector in the baseline browser replay gets one correction against the implemented controls before the host freezes the replay for comparison.

The browser replay also runs on a real clock to measure frame rate. A result below both 30 FPS and half the implementation’s frame rate gets a second measurement. If both runs confirm the slowdown, Seal2 receives the measured regression in its revision prompt. If the revision still has a severe slowdown, independent tests get the most recent graphics checkpoint that met the frame-rate check. The report retains the rejected candidate’s frames and measurements for comparison.

The pinned General lineup routes the `game_artist` role to Seal2. For custom configurations, set `roles.game_artist` to a configured model alias. A model named `seal2` is selected automatically when present. Custom configurations without either setting continue straight to testing.

## Run from the command line

Install the repository with `python -m pip install .`. Provision Git, Docker, the Linux OpenCode executable, and the models in your project profile. Copy one of the example profiles and set its sandbox image, executable path, build command, developer tests and acceptance command for your project. The acceptance command writes JUnit XML to `{junit}`. Pick an agent image that excludes private evaluators. [Example profiles](../agentic_build/examples/) · [Model and sandbox setup](../agentic_build/README.md)

```powershell
general-coding start --config project.agentic.json --run runs/example --prompt-file brief.txt --general-lineup state/general-lineup-pin.json
general-coding status --run runs/example
general-coding resume --run runs/example
```

The optional lineup flag reads the installed deployment pin and verifies the model identities. Omitting it uses the models and roles in the project profile. The sandbox and gate commands come from that profile in both cases. Use `general-coding approve --run runs/example` if the profile requires approval of the plan. The application is in `runs/example/workspace`. The machine-readable verdict and human-readable report are in `report.json` and `report.md` at the run root.

For a prepare/approve split, the existing General launcher takes the same project profile or the Workbench service configuration described below. The request JSON contains `mode` set to `build`, a `prompt`, and optionally `sources`. Preparation prints a manifest hash. Starting inference requires that hash and the execute flag.

```powershell
python examples/hyperqwen/general_workflow.py prepare --data runs/trial --config project.agentic.json --request request.json --pin state/general-lineup-pin.json
python examples/hyperqwen/general_workflow.py start --data runs/trial --manifest-sha256 <printed-hash> --execute
```

## Workbench service and desktop

Enable General in the service configuration and submit a normal Build request from the UI, `Runtime.prepare`, or `POST /api/runs`. Use absolute paths in a service configuration. The following fragment selects the pinned models. A deployment with its own model endpoints can omit `lineup_pin`.

```json
{
  "build": {
    "enabled": true,
    "general_coding": {
      "policy": "agentic-build-v1",
      "workflow_config": "/path/to/project.agentic.json",
      "lineup_pin": "/path/to/state/general-lineup-pin.json"
    }
  }
}
```

Preparation freezes the prompt, attachments, role profiles, project commands and installed agent image ID in the approval. The normal approval starts the run. Pauses take effect at a checkpoint. The result identifies the workspace and includes the final report and downloadable text files. Binary files and large outputs remain in the workspace. Set the service run timeout to accommodate the project. The engine also enforces the project profile's wall-clock and stage limits.

For a new deployment, `"general_coding": {}` selects Agentic Build with the bundled Python example profile. Configure the profile for the project's language and installed models before running. Existing approved General v1 runs retain their original engine. When migrating an operator configuration, select `agentic-build-v1`, move the project checks into the Agentic profile, and prepare a new run. A separately provisioned trusted browser or reference evaluator can also be run against the final commit, as in the Starship trial. [Historical General v1 configuration and replay](general-coding-v1.md)

## Models used in the December trials

| Step | Model |
|---|---|
| Plan and independent acceptance tests | HyperQwen, medium |
| Plan check and test disputes | Gemma 31B IQ4_XS, medium |
| Implementation and developer tests | HyperInkling, high |
| Repair, repeated-failure diagnosis and code review | Qwen4 on Seal2, high |
| Build, test execution, suite integrity and final verdict | Host commands |

The speed trials measured the engine before the follow-up test-author fix. A separate live replay measured the fix at the feature checkpoint. [Results and limitations](agentic-build-results-2026-12-07.md)
