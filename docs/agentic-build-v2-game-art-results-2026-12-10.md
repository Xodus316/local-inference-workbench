# Agentic Build v2 Phase 4 Blender 3D Game Art & Starship Trials, December 10, 2026

This update adds an optional **Phase 4 Game-Art Refinement Loop** to `agentic_build_v2` (`--game-art` / `--visual-reference`) that runs on the already-resident Phase 3 multimodal model (**0 extra GPU swaps** on `HyperQwen → Seal2 → Seal2`), enforces offline Blender 3D multi-heading isometric sprite rendering for modeled games, and integrates public visual reference lookup and interactive tactical-game pacing guidance.

## What Was Built

### 1. Phase 4 Visual & Blender 3D Game-Art Loop (Zero Extra GPU Swaps)
- **Host-owned capture, pacing, and Blender verification (`agentic_build_v2/game_art_loop.py`):**
  - Reuses the frozen `agentic_build/tools/` helpers (`game_capture.cjs`, `game_geometry.py`, `game_surface.py`, `game_fit.py`, `game_evidence.py`) to capture deterministic 3-shot gameplay sequences, 6-frame `motion-strip.png` / `motion.webp` strips, and real-time FPS pacing (`pacing.json`).
  - Enforces `validate_art_checkpoint()` when `modeled_game_assets=True` and `require_blender_assets=True`: requires `game-art.json` runtime sprite sheets confirmed `loaded: true, drawn: true` in `art-usage.json` via `HTMLImageElement` (`ctx.drawImage`), verified Blender `.blend` mesh hashes via `game_geometry.py`, visual inspection studies (`studies`), and locked `.blend` geometry hashes during the final material/lighting/VFX/HUD `revision` pass.
  - Writes `game-art.lock.json` on approval.
- **Keyless public visual reference fetcher (`agentic_build_v2/game_art_loop.py`):**
  - Replaced Wikimedia-only lookup with keyless Exa search (`orchestrator.exa_search.ExaResearch`) + MediaWiki `pageimages` API and safe HTML `og:image`/`<img>` extraction (with Wikimedia Commons fallback), keeping the Docker build sandbox completely offline (`--network=none`) while staging crisp PNG references under `.agentic/in/art-references.json`.
- **Multimodal tool loop & vision token accounting (`agentic_build_v2/tool_loop.py`, `agentic_build_v2/lineup_lease.py`, `examples/hyperqwen/seal2_backend.py`):**
  - Added `initial_images` and an in-session `view_image(path)` tool so the game artist visually inspects its own Blender renders and contact sheets before wiring assets into `web/`.
  - Added rolling-window pruning of older `view_image` turns (keeping the 2 most recent viewed turns in context alongside initial screenshots) so cumulative images never hit Seppia's 16-image cap.
  - Added inline PNG 32px vision-tile token accounting in `examples/hyperqwen/seal2_backend.py` (`Bridge._forward`) and blind vision verification (`verify_vision()`) without nested `turn_profile` locks.
- **In-place Phase 4 gate repair (`agentic_build_v2/engine.py`):**
  - When a Blender art pass fails `build`, `dev_tests`, `acceptance`, or `validate_art_checkpoint()`, `_run_art_pass` now gives the artist a focused 25-turn in-place repair pass on top of its existing `.blend` models and rendered sheets before rolling back to `base_sha`, avoiding redundant rebuilds from scratch.
- **Artist Docker image routing (`agentic_build_v2/runner.py`, `agentic_build_v2/config.py`, `agentic_build_v2/schemas.py`, `agentic_build_v2/__main__.py`, `agentic_build/__main__.py`):**
  - Added `image_override` to `LocalRunner` / `DockerRunner` and `resolve_artist_image()` to run Blender inside the dedicated `agentic-game-art` image while keeping standard build/test gates on the base browser image.
  - Extended `PlanAndContract` / `PlanCheckResult` / `WorkflowState` with `is_game`, `modeled_game_assets`, `art_subjects`, `svg_mockup`, `browser_replay`, `ArtResearchQueries`, and `VisualCritiqueResult`.

### 2. Interactive Game Planning, Pacing & Test Isolation Hardening
- **Deliberate capital-ship tactical pacing & 100% shield absorption (`agentic_build_v2/plugins.py`, `agentic_build_v2/prompts.py`):**
  - Removed `"minimal"` planner bias for interactive games; grouped ACs cleanly (`max_length=18`, targeting 10–16 cohesive ACs).
  - Required deliberate tactical pacing (45–120s duels with ship inertia/turn limits), 100% directional shield absorption per quadrant until depleted (no unrequested hull bleed-through), strict target-lock gating before auto-fire, and explicit destruction + explosion + victory/defeat + restart criteria (`blocker` in `plan_check`).
  - Required interactive canvas games to expose a public `worldToScreen(x, y)` helper and banned canvas red/blue pixel-color scanning heuristics and local-asset bans (`No <img>` / `No 3D model files`) in ACs so Phase 4 Blender PNG sprite sheets and canonical ship colors never collide with Phase 1 acceptance tests.
  - Documented `run_playwright_script()`'s `{"ok": True, "result": ...}` return shape and Node-vs-browser evaluation scope cleanly in `tester_guidance()`, and routed test-side `ReferenceError`/`KeyError` defects straight to `arbitrate`.
- **Faster Phase 1 red-check & larger-context tool ergonomics (`agentic_build_v2/red_check.py`, `agentic_build_v2/tool_loop.py`, `agentic_build_v2/config.py`):**
  - Stopped flagging browser-stub `TypeError: Cannot read properties of undefined/null` as a test-author crash during red-check while still catching Python `TypeError` and JS `is not a function` / `SyntaxError` / `ReferenceError`.
  - Expanded `read_file` default span to 600 lines / 28,000 chars and raised default `max_tool_turns` (65), `max_artist_turns` (60), `repair_rounds` (8), `no_progress_rounds` (3), and `review_rounds` (3), plus persisted `state.bugs` prior to `WorkflowStopped`.

## Starship Benchmark Progression (`HyperQwen → Seal2 → Seal2`)

All runs targeted the Starship isometric duel benchmark on a single RTX 3090 (24 GB VRAM) with network-isolated Docker sandboxes and held-out verification against `starship-general-verifier:20261206` (`frontend-syntax`, `browser-boot`, `trusted-browser`, `python-unittest`, `source-binding`).

| Run | Prompt & Pipeline | Held-out Verifier | GPU Swaps | Phase 4 Art Result | Key Outcome / Findings |
|---|---|---|---:|---|---|
| **Baseline (no art loop)** | Expanded Dec 8 brief, Phases 1–3 only | 5/5 PASS | 3 | None | 36-line minimal spec omitted explosions/victory/subsystems; brittle `>4:1` pixel-ratio test distorted ship shape. |
| **Art Pass 1 (2D fallback)** | Concise 1-paragraph original brief + initial Phase 4 | 5/5 PASS | 5 (`0` in Ph. 4) | 2D Canvas (`60.0 FPS`) | Confirmed zero-swap multimodal critique (`8.8–16.6s/pass`) and explosions/victory, but `SPEC.md` banned 3D models, Wikimedia lookup returned 0 images, and 40% shield bleed-through made duels 5s brawls. |
| **Art Pass 2 (Blender enforced)** | Original brief + Exa refs + enforced Blender 3D + tactical pacing | — (stopped `incomplete`) | 7 | Rolled back on color-scanner tests | Proved `Seal2` renders lit 3/4 isometric 3D Blender ships at `60.0 FPS`, and exposed two root causes: Phase 1 tests scanned for red hull pixels (breaking canon green Vor'cha) and cumulative `view_image` hit Seppia's 16-image cap. |
| **Final Run (`art5`)** | Original brief + `worldToScreen` + `view_image` pruning + in-place Phase 4 gate fix | **5/5 PASS** | **3 (`0` in Ph. 3–4)** | **Locked Blender 3D (`revised`, `59.91 FPS`)** | Fetched 2 Memory Alpha ship references via Exa, built verified `.blend` models + 16-heading 3/4 isometric PNG sprite sheets (`galaxy` & `vorcha`, `loaded: true, drawn: true`, `game-art.lock.json`), atmospheric nebula + shaded gas giant backdrop, 4-arc directional shield rings, and compact dark HUD. Ended `incomplete` on 15/16 final acceptance (`test_ac5_sector_shield_absorption`) + 1 open review finding (initial torpedo volley cooldown). |

## Verification

- Unit tests: **29 / 29 PASS** across `tests/test_agentic_build_v2.py`, `tests/test_agentic_general_api.py`, and `tests/test_general_model_routing.py` (including new tests for `view_image` multimodal attachment + transcript stripping, Phase 4 zero-swap flow + in-place repair + rollback, browser-stub `TypeError` red-check classification, and `validate_art_checkpoint()` Blender geometry/drawn-sprite enforcement).
