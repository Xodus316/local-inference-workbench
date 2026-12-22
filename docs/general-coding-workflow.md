# General coding with Agentic Build v2

General coding defaults to **Agentic Build v2** (`agentic_build_v2`, policy `agentic-build-v2`): a contract-first, phase-grouped workflow built directly on local OpenAI-compatible HTTP APIs and a thin host-controlled coding tool loop (no OpenCode binary required).

## How the default workflow runs

1. **Phase 1 — Verifier (`hyperqwen`, medium, 98K, 4K thinking budget):**
   - Before planning, the verifier reads the brief and identifies external behaviors, standards, entities and visual references that affect the result. The host runs its public searches, retains source URLs and image receipts, and passes the evidence to planning. Self-contained requests can skip lookup with a recorded rationale. Plan revisions reuse the evidence.
   - `plan_contract` emits `SPEC.md`, observable acceptance criteria (`AC-1..AC-n`), and minimal executable interface stubs (`contract_commit`).
   - `plan_check` verifies the contract with a one-way blocker ratchet (prior minor issues cannot escalate to blockers on revision).
   - `author_tests` writes black-box acceptance tests strictly against `contract_commit` (with app directories masked during test fixes). Host-side `red_check` compiles every test, enforces executable `AC-n` coverage, rejects vacuous passes and Python/JS test-author crashes, and freezes `tests/acceptance/`.
2. **Phase 2 — Lead Builder (`seal2`, high, 200K) — 1 GPU swap from Phase 1:**
   - `implement` runs a thin host tool loop (`list_files`, `read_file`, `search_text`, `write_file`, `edit_file`, `run_command`, `finish`) with tool-time `ScopePolicy`, `--tmpfs` masking of `tests/acceptance`, stuck-loop detection, and host-controlled auto-compaction at 75% of the context window.
   - `acceptance` runs `build`, `dev_tests`, and the frozen acceptance suite in network-isolated Docker containers (`--network=none`) with automatic container cleanup on timeout.
   - `repair` fixes failing checks with automatic rollback to `best_commit` on regressions. Repeated failures trigger `diagnose` with acceptance test source visibility so genuine test-side defects route cleanly to `arbitrate`.
3. **Phase 3 — Arbitration, Code Review & Fix (`seal2`, high, 200K — 0 swaps from Phase 2):**
   - `arbitrate` resolves test disputes strictly from `SPEC.md` and test source (`test_wrong` rulings reset per-test dispute quota, bounded by `max_arbitrations`).
   - `review` runs in a fresh context over the full diff and lint output (`ReviewOutput` JSON schema enforced in both `response_format` and system prompt). Any `blocker`/`major` finding runs `fix` on the same warm model, re-runs `acceptance`, and finishes with `final` host gates (`report.json` and `report.md`).

> Legacy `agentic-build-v1` (OpenCode + game graphics/Blender refinement) remains supported when selected explicitly via `"policy": "agentic-build-v1"` or a legacy v1 profile config.

## Scene and reference quality

When a brief names a game as a positive reference, the workflow aims to **match or exceed its quality** in each requested aspect. A reference for gameplay sets expectations for controls, responsiveness, pacing and outcomes within the requested scope. An art reference sets expectations for composition, form, readability, lighting and effects. A title can supply either aspect or both. The planner respects explicit differences and uses original content.

Research records each title and aspect. The plan links gameplay targets to retrieved documents and observable acceptance criteria, and art targets to supplied or retrieved images. Missing sources, targets or criteria block the plan. The final gameplay reviewer checks the implementation and the passing tests against the cited material. Each verdict must cite a passing test for the corresponding criterion. A below-target, missing or unverified verdict prevents completion.

### Linking research to quality targets

The host assigns each reference and aspect a stable ID within the run, such as R1 for appearance and R2 for gameplay. The planner receives these IDs with the eligible document or image numbers. The display title can describe the target in more detail. A supporting image can have its own optional standard, but cannot satisfy a required benchmark. Gameplay still needs a matching document and an observable acceptance criterion. Reviewers return the same reference IDs with their evidence.

If the rest of the plan is valid, the planner can correct just the target links. When contract validation stops before the first plan commit, one explicit resume can reuse complete research without spending a plan revision or final repair attempt. Older checkpoints with unambiguous exact title and aspect pairs remain readable.

### Validating visual references

When public image research is enabled, the planner checks the original brief against retrieved material and lists the public subjects that need separate references. A benchmark named for appearance needs its own image. Both the initial search suggestions and the independent subject searches are available for retrieval. Missing coverage stops planning. One research resume can retry just the missing subjects, preserving the other records and the final repair budget. The host checks each candidate against publisher metadata or URL paths, ignores query strings and generated labels, and skips repeated image content. Factual gameplay citations must identify the work. Supplied images stay local.

Before the artist starts, the vision reviewer inspects each image against the brief and records visible evidence. Missing, ambiguous and conflicting matches block asset creation. The host can replace a rejected web image twice while keeping its citation number and the other approved images. It never silently replaces a supplied image. The host checks file hashes on subsequent scene attempts. The visual review shares the artist's model by default. See the visual reference section in `report.md` and the full `reference_checks` in `report.json` for decisions and source details. This checks relevance, not authorship or licensing.

### Reviewing composition and graphics

The planner describes visible results and respects constraints from the user, project and environment. The plan checker flags invented restrictions on rendering tools, camera movement, world extent or asset formats. The screenshot dimensions describe the test viewport. They do not set the size of the world.

Before production, the host renders the proposed SVG and rejects malformed or blank output. The visual reviewer compares the sketch with the brief and relevant verified references. It must support each judgment about perspective, composition and relative scale with visible evidence. It considers how much room the interaction needs, whether objects share the environment's viewpoint, and whether an image is a close-up or an example of intended framing. There are two layout attempts, including any usable planner sketch. A missing or rejected sketch gets a focused drafting pass. Repeated failure stops production without spending an artist attempt. Approval is tied to the contract, references and image hash.

For visually demanding browser projects, the workflow runs `scene_assets` after the independent tests are frozen and before full implementation. The artist creates original assets and one representative scene at the real application entry point. The acceptance suite stays hidden. The reviewer judges the rendered scene at normal size. The artist gets the feedback and can revise in place, with two total attempts by default (`game_art.scene_attempts`). Exhaustion stops the run before full implementation.

Register principal image assets under their planned IDs in `game-art.json`. The browser replays the same inputs with each registered image hidden in turn. HTML images and Canvas 2D image draws are supported. For games, the host checks that pixels change inside the playfield. The largest visible canvas outside interface panels is the default playfield. Mark the main interactive container with `data-scene-root` for a DOM or layered scene. Mark overlay controls with `data-scene-ui`. Keep thumbnails and studies outside the playfield. For a canvas-based HUD drawn inside the same canvas, the visual reviewer must also confirm that the registered subjects appear in play.

The per-phase `art.json` records whole-page visibility and `scene_frames` for registered assets. Each measured frame includes the changed pixel count, bounds relative to the playfield, playfield dimensions and fraction of its area affected. The reviewer compares scale with the brief and the reference framing. The workflow imposes no universal size ratio. Modeled projects with Blender verification enabled require verified geometry and rendered studies.

The scene and final graphics reviews evaluate perspective, composition, relative scale, materials, lighting, detail, depth and coherence in the intended style. A missing or failed check prevents approval even if the functional tests pass. `report.md` summarizes the layout and rendering decisions. `report.json` includes the individual checks and scene errors.

## Comparing the first running interface

For browser projects with supplied or researched reference images or a planning mockup, the workflow captures the first runnable implementation before acceptance and repair. This also happens when the build succeeds and developer tests fail. The visual reviewer receives the labeled reference images, mockup and actual browser frames. Its findings go to subsequent implementation, repair and code review. The run report links the comparison sheet and records the reviewed commit. Network access for research stays on the host.

## Existing projects, verification and recovery

Use `general-coding start --seed-dir <project>` with a v2 profile for an existing project. The verifier distinguishes externally visible changes from behavior-preserving refactors. A bug or new feature needs a failing reproduction on the original project. Additional tests named `test_preserve_*` must pass on the original project. A pure refactor requires passing characterization tests before and after implementation.

The host freezes the JUnit test identities and their multiplicities alongside the acceptance files. Implementation checks, visual edits and final verification compare the observed cases against this manifest. Older checkpoints reconstruct the manifest from the frozen baseline and saved suite size.

After a final gate fails, `general-coding resume --run <directory>` starts a focused repair from the saved verified checkpoint. The report records the checkpoint and failed gates. The repair uses the remaining wall-clock budget and reruns the final checks. Set `limits.final_repair_attempts` to adjust the default of one recovery attempt. Earlier phases and the accepted art pass remain available in the run history.

The optional later art phase can refine approved scenes. Final verification recaptures the delivered revision after any rollback or repair. Visual completion requires a ready verdict, the planned runtime assets, and a match or better for each art target. The report records the selected scene, comparison sheets, test evidence and quality verdicts. These are model judgments grounded in the captured evidence. The tactical duel has a separate [benchmark art brief](../benchmarks/starship-duel/art-direction.md).

## Legacy graphics and UI for games (`agentic-build-v1`)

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

Install the repository with `python -m pip install .`. Provision Git, Docker (for sandboxed project profiles), and your pinned local models. Copy one of the v2 example profiles ([two-model-python.config.json](../agentic_build_v2/examples/two-model-python.config.json) or [two-model-browser.config.json](../agentic_build_v2/examples/two-model-browser.config.json)) and configure its build, developer test, and acceptance commands. No OpenCode executable is needed for `agentic-build-v2`.

```powershell
general-coding start --config agentic_build_v2/examples/two-model-browser.config.json --run runs/example --prompt-file brief.txt --general-lineup state/general-lineup-pin.json
general-coding status --run runs/example
general-coding resume --run runs/example
```

The optional `--general-lineup` (or `--lineup-pin`) flag reads `general-lineup-pin.json`, verifies model manifests, and defaults to **Phase 1 = `hyperqwen`**, **Phase 2 + Phase 3 = `seal2`** (while honoring any explicit role overrides such as `hyperinkling` or `gemma31-iq4`). Use `general-coding approve --run runs/example` if `approve_plan: true` is set. The delivered workspace is in `runs/example/workspace`, with machine-readable and human-readable reports in `report.json` and `report.md`.

For a prepare/approve split, the General launcher accepts the same v2 profile or Workbench service configuration:

```powershell
python examples/hyperqwen/general_workflow.py prepare --data runs/trial --config agentic_build_v2/examples/two-model-browser.config.json --request request.json --pin state/general-lineup-pin.json
python examples/hyperqwen/general_workflow.py start --data runs/trial --manifest-sha256 <printed-hash> --execute
```

## Workbench service and desktop

Enable General in the service configuration and submit a normal Build request from the UI, `Runtime.prepare`, or `POST /api/runs`. `"general_coding": {}` now selects **`agentic-build-v2`** automatically with the bundled Python profile. Use absolute paths in service configurations:

```json
{
  "build": {
    "enabled": true,
    "general_coding": {
      "policy": "agentic-build-v2",
      "workflow_config": "/path/to/project.v2.config.json",
      "lineup_pin": "/path/to/state/general-lineup-pin.json"
    }
  }
}
```

Workbench General v2 requires a Docker profile with `gate_network` set to `none`. The bundled Python profile uses `python:3.12-slim`. Make the configured image available locally before preparation. Preparation freezes the prompt, attachments, role profiles, project commands, and Docker image ID in the approval. For trusted CLI projects, an explicit `sandbox.kind` of `local` uses the local test runner. Set `allow_host_shell` to enable agent shell tools in stages that do not require filesystem masks. Pauses take effect at step boundaries. Existing approved `agentic-build-v1` and `general-coding-v1` runs retain their original engines. [Historical General v1 configuration and replay](general-coding-v1.md)

## Default General coding lineup (`agentic-build-v2`)

| Phase / Step | Default Model |
|---|---|
| Phase 1: Plan, plan check & independent acceptance tests | HyperQwen (`hyperqwen`, medium, 98K, 4K thinking) |
| Phase 2: Implementation, repair & repeated-failure diagnosis | Qwen4 on Seal2 (`seal2`, high, 200K) |
| Phase 3: Dispute arbitration, code review & review fixes | Qwen4 on Seal2 (`seal2`, high, 200K — 0 GPU swaps from Phase 2) |
| Red check, build, tests, suite integrity & final verdict | Host commands (`--network=none` Docker / local) |

Optional 3-model overrides remain supported via `roles.builder` / `roles.phase3` (for example `hyperinkling` in Phase 2 or `gemma31-iq4` in Phase 3). [December 9 Agentic Build v2 trial results](agentic-build-v2-results-2026-12-09.md) · [Historical December 7 v1 results](agentic-build-results-2026-12-07.md)
