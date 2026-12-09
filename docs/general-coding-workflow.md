# General coding with Agentic Build

General coding uses Agentic Build for new projects. The planner writes observable acceptance criteria, the plan checker reviews them, and the implementer writes the application and developer tests. An independent model authors acceptance tests against the public specification. The host qualifies those tests against an empty project, freezes their contents, and runs them against the implementation. Repair, dispute arbitration, code review and final verification use the same run directory and Git history.

## Graphics and UI for games

1. **Planning.** The planner draws the intended game view in an SVG block in `SPEC.md`. The host renders it to `visual-evidence/planning/plan.png` before plan approval. Supply reference screenshots using the Workbench Build form, repeated CLI `--visual-reference path.png` arguments, or the Build request’s `visual_references` array of `{label, png_base64}` objects. The run keeps the original PNGs and a local vision reviewer describes them for the planner. Reference URLs and research captions remain text. A new game’s first gameplay screenshot comes after implementation.
2. **Implementation and first art pass.** HyperInkling builds the game. For static browser games the plan checker specifies the entry page, public controls and three successive gameplay moments. The host replays them in Chromium at 1440 × 900 with a fixed clock and random seed, then samples another 900 ms of animation. The vision reviewer compares those images with the planning targets. Seal2 gets the written observations and edits the working game.
3. **Review and refinement.** The host reruns the project checks and recaptures the same encounter. The reviewer compares each candidate with the best saved version and identifies up to three changes. The next attempt uses the selected files and screenshots, plus the latest critique. Failed checks restore the preceding checkpoint. Independent testing proceeds on the selected game.
4. **Comparison.** Open `report.md` in the run directory for the labeled side-by-side frames, animation and reviewer’s assessment. The original PNGs, hashes, replay actions, revision IDs, model, review time and output tokens per second are recorded in the run artifacts. The comparison covers the graphics-stage revisions. Subsequent gameplay repairs have their own commits. [Starship comparison and screenshots](starship-duel-graphics-2026-12-07.md)

The browser capture uses Node, Playwright and Chromium from the project’s sandbox image. The local image reviewer uses an installed Ollama model that reports vision capability. Set `vision_model` in the project profile to select a tag. The default discovers an installed vision model. Review uses CPU to leave the coding GPU available. An existing loopback service is reached on `vision_port` (default 11434). If it is offline, the host can start a temporary local Ollama process using the installed executable. A reviewer outage leaves a resumable checkpoint with the screenshots already saved.

Games served by an application server and native games can supply `commands.capture_game` to replay the same encounter in the project environment and write three PNGs to `.agentic/out/frame-1.png` through `frame-3.png`. The built-in motion capture accompanies the static browser replay. Games without a supported capture path retain the single art pass and the report identifies the missing pixel comparison.

When the GPU is reserved for the run, set `vision_device` to `gpu`. The host releases the coding model, runs the local vision model in a temporary Ollama process, and closes that process before Seal2’s next turn. A broken entry point or input selector in the baseline browser replay gets one correction against the implemented controls before the host freezes the replay for comparison.

The browser replay also runs on a real clock to measure frame rate. A result below both 30 FPS and half the implementation’s frame rate gets a second measurement. If both runs confirm the slowdown, Seal2 receives the measured regression in its revision prompt. If the revision still has a severe slowdown, independent tests get the most recent graphics checkpoint that met the frame-rate check. The report retains the rejected candidate’s frames and measurements for comparison.

The pinned General lineup routes the `game_artist` role to Seal2. When the matching `Qwen4-35B-A3B-vision/mmproj-F16.gguf` is installed beside the weights directory, the native server verifies its hash and loads it. The artist receives the reference images, planning mockup and current gameplay frames as image inputs. Each native request that carries images records their labels and hashes. Installations without the projector use the reviewer's observations. For custom configurations, set `roles.game_artist` to a configured model alias. A model named `seal2` is selected automatically when present. Custom configurations without either setting continue straight to testing.

### Reference-guided modeling and finishing

Before an image-enabled General artist session, the host adds fresh random numbers to temporary copies of the first and last input images. The artist must read them in order through the same bridge without tools. A failed check gets one fresh challenge. A second failure pauses progress at a resumable step. The artist then receives the original images. The report identifies reviewer-only sessions when the projector is unavailable. This check verifies pixel delivery. Visual fidelity is assessed separately.

When the plan checker sets `modeled_game_assets`, the first graphics pass produces editable geometry, an in-game export and untextured studies at matching angles. The reviewer selects the closer shape before finishing starts. The artist receives a Python module at `.agentic/in/game_surface.py` with smooth section interpolation, parametric surface patches, normal offsets, reversed winding and editable Blender meshes. The project defines its own coordinates, surface functions and materials. Build raised details before locking geometry.

The default limits allow three geometry corrections after the initial study (`limits.game_shape_rounds`) and three finishing attempts (`limits.game_finish_rounds`). Both accept 1 through 10. The existing workflow time budget also applies. A ready verdict can end either loop early. The report shows the selected phase, measured views and any exhausted retry budget. A retained checkpoint at the limit can still have unresolved visual differences.

The Docker artist session builds a cached Blender layer on the project's configured toolchain. Local sessions use the installed Blender and the project's shell setting. The artist can search and fetch public sources through OpenCode. Set `game_artist_web_research` to `false` to disable those tools. Store source URLs alongside study images so the next pass can see the reference and the model together.

For example, a board game can ship this project-root `game-art.json`. Paths are relative to the project. An asset ID names one independently replaceable file. Use one ID for pieces that share a single atlas or rendering module.

```json
{
  "assets": {"pawn": "web/pawn.png", "tower": "web/tower.png"},
  "geometry": {"pawn": "art/pawn.blend", "tower": "art/tower.blend"},
  "studies": [{"label": "Tower elevation", "path": "art/profiles.png",
               "reference_mask": "art/tower-target.png", "render_mask": "art/tower-render.png"}]
}
```

For comparable views, supply matching binary PNGs of a single subject, white on black or opaque on transparent. The host freezes each reference mask by label and hash, trims margins and fits each silhouette to a 256-pixel square while preserving aspect ratio. It measures intersection over union (IoU) and samples the outline and internal gaps at five positions. The lowest overlap across views guides selection and triggers another geometry attempt below `limits.game_silhouette_iou` (default 0.90). Visual review resolves ties and judges views without a usable mask pair. The artist provides the masks, so check their alignment when interpreting scores.

The browser recorder hashes files served during the replay and records image use by Canvas 2D and visible image elements. For loaders such as WebGL it verifies resource delivery. The workflow also tracks separate image and model files automatically. The host writes the selected hashes to `game-art.lock.json`, checks them again at delivery and reads an existing lock on the next baseline. A project-native capture with registered assets must produce `.agentic/out/art-usage.json` mapping each observed runtime path to its `sha256` and a `drawn` boolean.

For browser games, the report links a side-by-side animation when two versions of a runtime asset are available. Both panels use the selected scene, inputs, camera and companion assets. The host substitutes only the subject's previous bytes. If an older asset requires a different scene, the report records why an isolated comparison was unavailable.

For a registered Blender file, the host opens the scene in background mode and fingerprints the evaluated mesh vertices, faces and placement. Materials and lights can change during finishing. A change to the approved geometry fails the check. In a follow-up build the plan names the existing subjects to revise in `art_targets`. The host preserves all other locked subjects throughout the graphics pass.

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
