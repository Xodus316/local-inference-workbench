# Agentic Build trials, December 7, 2026

All six timed runs completed their build, developer tests, frozen independent acceptance suite, code review and final checks. An external checker then verified each archived commit. The updated Agentic Build workflow finished the refactor 36% faster. Across the three tasks, its total elapsed time increased from 2h 00m 54s to 2h 17m 09s, or 13.4%. [Machine-readable results and per-stage times](../benchmarks/reports/agentic-build-2026-12-07.json)

## Paired coding tasks

| Task | Baseline Agentic Build | Updated Agentic Build | Independent tests passed, baseline / updated |
|---|---:|---:|---:|
| Bug fix: sum repeated signed quantities while retaining key order and zero totals | 37m 04s | 42m 05s | 17 / 14 |
| Feature: add overlapping windows over an iterable and preserve the existing pairs API | 32m 17s | 62m 14s | 9 / 18 |
| Refactor: share the invoice subtotal calculation and preserve signed-cent behavior | 51m 33s | 32m 51s | 8 / 32 |

Each pair started with the same Python source, prompt, General model pin, offline image, quality checks and 90-minute workflow budget. The runs used one RTX 3090 serially, with a cold model start for each run. Each arm authored its own acceptance suite. The held-out checks were identical within each pair and failed on each starting project. The refactor checker also inspected whether both public invoice functions called the shared helper. There was one run per task and version. The historical General engine was outside this timing comparison. [Tasks, prompts and scoring code](../benchmarks/agentic_build_speed/)

Planning and plan checking together took **39m 45s** across the baseline runs and **15m 16s** across the updated runs. Independent test authoring increased from **45m 34s** to **88m 25s**. Two 20-minute authoring timeouts occurred on the updated feature. The baseline refactor also had a 20-minute timeout. The host ran the complete acceptance stage in about two to three seconds on each of these small Python tasks.

## What changed after the benchmark

The shared workflow now gives the independent test author one output format, accepts empty support files alongside substantive tests, and resumes outstanding criteria from a verified group when its files still match the checkpoint. The benchmark versions stayed frozen for all six runs.

In a separate live feature replay, the corrected author resumed with **11 verified tests** and two outstanding criteria. It qualified the suite in **2m 42s**, including the cold model load. The corresponding stretch of the timed feature run had taken **45m 09s**. All 11 original tests survived, the author added eight, and all 19 passed on the implementation. This measures one authoring checkpoint. An end-to-end timing of the corrected version across all three tasks remains open.

The bug-fix run had discarded a batch over an empty package file. Replaying the draft recovered nine cases. Six caught the original bug and all nine passed on the repaired implementation. A discarded refactor draft yielded another 15 cases that failed on the empty control and passed on the implementation. [Checkpoint and draft replay evidence](../benchmarks/reports/agentic-build-2026-12-07.json)

## Starship verification and playtest

The Agentic Starship run reached commit `14d2dc94eaa0dc4293fba051ba4451adeae672eb` after a series of checkpoint continuations. Recorded acceptance failures fell from **10 to 5 to 1 to 1 to 0**. An independent replay of the final gate on December 7 took **3m 16s**. The build and JavaScript syntax checks passed, all **4 developer tests** and **15 frozen acceptance tests** passed, and the acceptance suite failed on the empty control. The earlier completed Seal2 review had **zero blocking and eight minor findings**. The three held-out browser checks passed for the visible play area, advancing simulation and course input. The Starship profile had no separate lint command.

The operator ranked the playable versions in this order:

1. Opus version
2. Astra version
3. Original workflow version
4. Agentic version

Agentic Build is now the General coding engine. The automated checks established that its Starship build met those tested behaviors. The operator preferred the gameplay of all three other versions. [Workflow and models](general-coding-workflow.md)
