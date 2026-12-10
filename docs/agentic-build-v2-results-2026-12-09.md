# Agentic Build v2 trials, December 9, 2026

All live trials ran the static browser Snake benchmark on a single RTX 3090 (24 GB VRAM) using pinned local models, network-isolated Docker gate sandboxes (`--network=none`, agent image without `/opt/evaluation`), and independent held-out evaluation against `snake-browser-verifier:20261125-v3` (15 blind browser checks plus `frontend-syntax`, `browser-boot`, `python-unittest`, and `source-binding`).

Across four consecutive zero-intervention runs spanning three model lineups, **every delivered Snake implementation passed 15 / 15 held-out blind browser checks** (60 / 60 combined) with **zero structured-output retries** across 25 structured calls (`PlannerDocQueries`, `PlanAndContract`, `PlanCheckResult`, `DiagnosisOutput`, `ArbitrationOutput`, `ReviewOutput`).

## Zero-intervention Snake trials

| Metric | Run 1 (`HQ → HI → Seal2`) | Run 2 (`HQ → Seal2 → Gemma31`) | Run 3 (`HQ → Seal2 → Seal2`) | Run 4 (`HQ → Seal2 → Seal2`, optimized) |
|---|---:|---:|---:|---:|
| **Held-out blind verifier** | **15 / 15 PASS** | **15 / 15 PASS** | **15 / 15 PASS** | **15 / 15 PASS** |
| **Total wall-clock time** | 53.6 min (`3,214s`) | 43.5 min (`2,608s`) | 51.0 min (`3,062s`) | **34.5 min** (`2,072s`, `-32%`) |
| **GPU swaps / load time** | 7 (`14.7 min`) | 4 (`8.0 min`) | 3 (`7.7 min`) | **1 (`4.3 min`)** |
| **Structured calls (retries)** | 8 (`0` retries, `5.3 min`) | 6 (`0` retries, `5.3 min`) | 6 (`0` retries, `3.3 min`) | **5 (`0` retries, `3.2 min`)** |
| **Phase 1 — HyperQwen (`plan` + `tests`)** | `plan=1`, 4 test sessions (`19.1 min`) | `plan=1`, 2 test sessions (`11.5 min`) | `plan=1`, 3 test sessions (`22.8 min`) | `plan=1`, 3 test sessions (`15.0 min`) |
| **Phase 2 — Builder (`implement` + `repair`)** | HyperInkling (`11.1 min`, 1 rollback) | Seal2 (`13.1 min`, 0 rollbacks) | Seal2 (`13.8 min`, 0 rollbacks) | Seal2 (`7.9 min`, 0 rollbacks) |
| **Phase 3 — Arbitrate & Review** | Seal2: 2 arb (`11.7s`/`12.0s`), review `141.5s` (8 minor) | Gemma 31B: 1 arb (`57.4s`), review `178.1s` (1 minor) | Seal2: 1 arb (`32.5s`), review `72.5s` (11 minor) | Seal2: **0 arb**, `review-1` `61.5s` (2 open) → `fix-1` `49.1s` → `review-2` `70.0s` (0 open) |
| **Workflow final status** | `completed` | `completed` | `completed` | `incomplete` (1 flaky unseeded dev test) |

*Lineup shorthand:* `HQ` = HyperQwen (`qwen3.8-27b`, medium, 98K), `HI` = HyperInkling (`inkling-2-mini`, high, 98K), `Seal2` = Qwen4 on Seal2 (`qwen4-35b-a3b-ud-iq4-xs`, high, 200K), `Gemma31` = Gemma 4 31B (`gemma31-iq4`, medium, 65K).

## Key findings from the trials

1. **Lineup selection (`HyperQwen → Seal2 → Seal2`):**
   - Keeping **Qwen4 Seal2** warm across Phase 2 (`implement`, `repair`, `diagnose`) and Phase 3 (`arbitrate`, `review`, `fix`) eliminates GPU swaps between building, arbitration, code review, and review fixes. In Run 4, all of Phase 2 + Phase 3 (including `review-1` → `fix-1` → re-acceptance → `review-2`) completed in **13.4 minutes** with **1 total GPU swap** (`4.3 min` total load time).
   - **Seal2** produced cleaner Phase 2 builds (`0` rollbacks across Runs 2–4 vs. `1` rollback for HyperInkling in Run 1) and far deeper Phase 3 code reviews than Gemma 4 31B (`8–11` concrete minor/major findings in `61–142s` vs. `1` minor finding in `178s` for Gemma 4 31B, catching real issues such as dead helpers, spurious key bindings, unguarded `localStorage.getItem`, and Space swallowing focused button clicks).
2. **Self-healing mechanisms validated live:**
   - **Strict `red_check`:** Caught vacuous passes and JS `SyntaxError`/`TypeError` test-author crashes against contract stubs before Phase 2 started (Runs 1, 3, and 4).
   - **Automatic `repair_rollback`:** Reverted a regressive repair commit (`3 > best 2`) back to the best verified commit in Run 1.
   - **Test-aware `diagnose` + `test_wrong` quota reset:** Allowed builders to pinpoint subtle test-side defects (such as `await find('food').length` operator precedence or adding the food cell to the obstacle set in a pathfinder) and resolve them via arbitration while keeping the tester blind to `web/`.
   - **Warm `review → fix → re-review`:** In Run 4, Seal2's fresh-context review flagged 2 open findings, fixed both on the same warm model in `49.1s`, re-passed 15 / 15 acceptance tests in `13.1s`, and confirmed `0` open findings on re-review.
3. **Why Run 4 ended `incomplete` despite 15 / 15 held-out pass:**
   - Seal2's own `tests/dev/test_game.py:test_eating_grows_and_scores` called `run_playwright_script(...)` without `seed=42`. It passed 5 consecutive times (including 70 seconds earlier on the same final commit `b9817a21`) and flaked once on an unseeded food spawn in `step_final`, which previously skipped `run_acceptance()` when `dev_tests` failed.
   - Follow-up fixes updated `BrowserAppPlugin.builder_guidance()` to instruct deterministic `seed=42` usage in developer tests and updated `step_final` to still execute `acceptance` when only `dev_tests` fails.

## Engineering fixes validated during development

During the initial live debugging trial (which finished `completed` with 14 / 15 held-out checks; the lone miss was `Restart` returning to `Ready` instead of `Running`) and subsequent clean runs, the following root causes were fixed in `agentic_build_v2/` and covered with regression tests:

- **Non-xgrammar structured output:** Embedded the compact JSON Schema directly in the system prompt and retry feedback in `agentic_build_v2/llm.py` alongside `response_format: json_schema`, dropping Seal2 and Gemma 4 31B structured calls to **0 retries**.
- **Blind diagnosis & dispute lockout:** Supplied acceptance test sources to `step_diagnose`, routed both `dispute` and `execution` diagnoses to `arbitrate`, and stopped burning `disputes_per_test` on `test_wrong` / `spec_ambiguous` rulings (bounded instead by `Limits.max_arbitrations`).
- **Black-box & harness isolation:** Masked `tests/acceptance` during `implement`, masked `web/` during `author_tests` in fix mode (`BrowserAppPlugin.tester_mask_paths`), and mounted `/work/.agentic/tools:ro`.
- **Safe server shutdown & Docker container cleanup:** Guarded `browser_harness.py`'s `static_server` with `atexit` + `sys.is_finalizing()` (eliminating Python-exit deadlocks) and tagged `DockerRunner` containers with `--name=v2-sandbox-...` + `docker rm -f` on timeout or cancellation.
- **Speed optimizations (`51.0 min → 34.5 min`):** Added offline/Playwright `builder_guidance()` (eliminating offline `npm install` hangs and `impl-2` retries), explicit masked-`web/` instructions in test-fix mode, a 5-turn `finish`/dispute budget nudge in `tool_loop.py`, `hyperqwen.thinking_token_budget = 4096`, `max_tool_turns = 35`, and removed duplicate `build` execution in `step_acceptance`.

## Automated test suite verification

After promoting `agentic-build-v2` to the default General coding workflow (CLI, two-step `general_cli.py`, and Workbench Build API with `approve_plan` + lazy `GeneralLineupLease`):

- `tests/test_agentic_build_v2.py` + `tests/test_agentic_general_api.py` + `tests/test_general_model_routing.py`: **25 / 25 passed** (`35.1s`).
- `tests/test_agentic_build.py`: **92 / 92 passed** (`0` regressions, 2 skipped).

[General coding workflow guide](general-coding-workflow.md)
