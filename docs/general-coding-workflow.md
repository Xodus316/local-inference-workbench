# General coding with Agentic Build

General coding uses Agentic Build for new projects. The planner writes observable acceptance criteria, the plan checker reviews them, and the implementer writes the application and developer tests. An independent model authors acceptance tests against the public specification. The host qualifies those tests against an empty project, freezes their contents, and runs them against the implementation. Repair, dispute arbitration, code review and final verification use the same run directory and Git history.

## Graphics and UI for games

The plan checker marks playable visual games with `is_game`. After HyperInkling implements the approved game, Seal2 takes a dedicated graphics and UI turn. It can revise artwork, animation, effects, layout and HUD readability while preserving the game’s controls and mechanics. The pass receives the approved specification and works directly on the implemented game. It applies to games across platforms.

The host checkpoints the candidate and reruns the configured setup, preflight, build and developer checks. If the edits break a gate, the host restores the pre-pass implementation before independent testing. If the check is interrupted, resuming the run checks the saved candidate. The final report records the model, revision and outcome. Visual quality still requires playtesting. [Starship comparison and screenshots](starship-duel-graphics-2026-12-07.md)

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
