# RTX 3090 results for Glimmer and Nano

26 December 2026 · Windows · RTX 3090 24 GB · Core i5-12600K · 64 GB RAM

**We restored Glimmer 1.5 Windows Turbo for all ten model roles.** Independent Seal2 review remains opt-in. Both Nano configurations wrote tests that caught a bug Turbo missed. On Starship Duel, however, Nano spent 32 times as long authoring tests as Glimmer did in the earlier run. The hybrid workflow then stopped at reference validation before a game could be built.

The test machine used Windows Turbo 0.7.5 after the upgrade. This report records the local trials. The [published setup guide](glimmer-windows.md) describes the earlier 0.3.0 pin. See the [December 22 results](glimmer-nano-results-2026-12-22.md) for the earlier scored Snake and Commerce trials.

## Starship Duel with three models

We used the same full prompt, browser profile, live research, vision and three supplied images. Glimmer handled research, planning and plan checks. We assigned test authoring and visual critique to Nano Basalt, implementation and art to Glimmer, and review to Seal2.

| Check | Earlier Glimmer run | Hybrid run |
| --- | ---: | ---: |
| Acceptance criteria | 18 | 18 |
| Test authoring attempts | 2 | 3 |
| Tester turns | 16 | 122 |
| Authoring through baseline validation | 4m 16s | 2h 16m 58s |
| Tests frozen for implementation | 19 | 42 |
| Ship plans and supplied camera screenshot verified | 3/3 | 3/3 |
| Additional gameplay screenshot | Accepted | Uncertain |
| Furthest stage | Component implementation | Reference validation |
| Elapsed when paused or stopped | 56m 50s, paused | 2h 31m 49s, incomplete |

Authoring time includes the model switch and all attempts. The hybrid run loaded Glimmer in 31.8 s and switched once to Basalt in 96.2 s. The two plans had different wording. Neither elapsed total measures a completed game.

Basalt's first attempt left six criteria uncovered. On the second, one test passed on the empty starter app because it checked the test files themselves. The third attempt added real mouse input at both requested resolutions. The host accepted the 42-test suite after checking it against the starter app. Its accuracy against a completed game remains unknown.

The first additional screenshot was byte-identical across runs. Glimmer had accepted it as gameplay evidence. Basalt recognized the HUD and effects but questioned the viewing angle and whether it could identify the ships. The next results were a promotional collage and a retail cover. The workflow required that extra reference despite having verified both ship plans and the supplied camera view. No override or replacement run was counted. Seal2 never received game code to review.

**What to improve.** Tell the critic which claim each image needs to support. A camera reference can establish the viewing angle even when it cannot establish hull geometry. Check whether existing verified images already meet that need before requiring another search.

## Short workflow comparison

One run per runtime used the archived Fast workflow at `16b301e`, one 200,000-token slot, seed 1, extra-high reasoning and a 6,144-token response cap. Glimmer 1.5 30B INT4 used DFlash-2 and vision. Nano used Basalt-Ampere MXFP4 with dynamic vision or Strata Ultra with DMTP-5 and CPU vision. Docker ran generated code with networking disabled.

| Check | Turbo 0.7.5 | Forge 0.2.5 | Nano Basalt | Nano Strata |
| --- | ---: | ---: | ---: | ---: |
| Fresh Python workflow | Completed | Stopped in planning | Stopped in review | Stopped in review |
| Generated acceptance tests passed | 20/20 | No suite | 7/7 | 8/8 |
| Independent cases passed | 1,365/1,365 | No code | 1,365/1,365 | 1,365/1,365 |
| Deliberately broken implementations caught | 5/6 | No suite | 6/6 | 6/6 |
| New scene and browser click | Pass | Pass | Pass at turn limit | Mockup cut off |
| Repair own damaged scene | Click passed at limit | Click passed at limit | Passed on rerun | No scene |
| Repair shared hidden ring | Failed | Passed | Passed | Click passed at limit |
| Strict JSON after restart | 2/2 | 0/2 | 2/2 | 2/2 |
| Screenshot transcription | 4/4 in 2.3 s | 4/4 in 1.2 s | 4/4 in 9.5 s | Timed out at 60 s |
| First launch to ready | 17.79 s | 18.11 s | 34.52 s | 247.20 s |
| Restart to ready | 17.11 s | 18.82 s | 34.68 s | 251.77 s |
| Main work, excluding startup | 310 s | 276 s | 1,753 s | 1,087 s |
| Additional shared tasks, first attempt | 106 s | 91 s | 582 s | 742 s |
| Same frozen Python implementation | 21.85 s | 20.77 s | 187.17 s on rerun | 103.00 s |
| Peak whole-GPU use, MiB | 21,937 | 20,168 | 22,438 | 22,055 |

**The frozen Python task is the fairest timing comparison.** All four passed the same 16 tests and 1,365 independent inputs. All four also found both planted plan defects, passed 13 checks each on the pricing repair and review fix, identified the exact faulty line, resolved both disputes and correctly judged all three shared images.

Turbo missed the mutation that discards duplicates before taking the lower median. Forge linked Python documentation to gameplay during planning and twice returned valid JSON with the wrong fields on restart. Both Nano reviewers incorrectly reported missing tests. The host excluded the acceptance directory from the review diff without telling the reviewer. Test results and suite visibility should be explicit in the review request.

The docking drill required a click to turn the ring green and change the HUD to **DOCKED**. Both Nano mockups reached the cap. Basalt recovered on the built-in retry. Strata returned a streaming error that stopped scene creation. Docker timed out before two Basalt tasks started. After restart, the same scene repair passed in 111.85 s and the frozen Python task passed with the original test hash. Those reruns are excluded from first-attempt totals. An empty launcher session was excluded too.

## Nano memory, speed and context

These separate text-only runs used Basalt-Ampere 0.11.0-ampere.2 with INT8 KV and verification window 4, or Strata 0.2.44 with engine 0.1.96, Ultra, DMTP-5 and elastic BF16 KV. Rates include reasoning tokens. The [19 request measurements](../benchmarks/reports/nano-probes-2026-12-26.csv) include response lengths, finish reasons and elapsed times. Each row repeats its server's launch time.

| Setup | Launch | Python tok/s | Snake tok/s | Commerce tok/s | Near-200K recall | Peak GPU |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Basalt 1,048,576, HDD | 489.2 s | 28.2 | 32.1 | 37.8 | Skipped | 17.88 GiB |
| Basalt 200K, NVMe | 37.5 s | 46.1 | 46.2 | 45.2 | 66.1 s | 23.20 GiB |
| Strata 200K, SATA SSD | 76.3 s | 35.6 | 51.8 | 50.5 | 667.2 s | 23.51 GiB |
| Strata 200K adjusted, SATA SSD | 123.8 s | 42.5 | 49.8 | 47.6 | 80.7 s | 23.21 GiB |

- **Capacity.** Allocation checks ranged from 200,000 to 1,048,576 tokens. An initial 42 GiB Basalt budget would have placed 319 experts on disk, so we stopped before generation. After resolving a missing cuBLAS dependency, a 44 GiB budget loaded the million-token configuration and ran short requests. The longest verified input was 199,858 tokens. Context, storage and caching changed between runs.
- **Retrieval.** All three 200K runs recovered the first-line code and last row number once. Strata tokenized the same input as 199,848 tokens. Adjusting its VRAM budget to 21.5 GiB, disabling the conversation cache and allowing 20 GiB of pageable expert RAM reduced recall time by a factor of 8.27. These settings changed together.
- **Memory.** Basalt at 200K used a 39 GiB expert budget and 3,712 GPU expert slots with no reported disk expert reads. Adjusted Strata held 42.21 GiB of experts in RAM. We saw paging with automatic settings and no sampled model-drive reads or page-outs during adjusted text inference. With vision, minimum available system RAM fell to 1.46 GiB on Strata versus 5.66 GiB on Basalt. The machine used no dedicated SSD expert tier in the completed comparisons.
- **Output quality.** All four arithmetic probes returned seven. Every Python sample hit 768 tokens and every Snake sample hit 4,096. Strata hit the Commerce cap twice. Basalt stopped early both times, saying the task was too large for one response. These were timing samples with no new Snake or Commerce correctness scores.

## Deployment and rollback checks

The upgraded Glimmer endpoint passed strict JSON and screenshot checks through the local Open WebUI configuration. Search was enabled and its service passed a health check. The three-model preflight verified Basalt vision and structured output, a Seal2 structured review response, and a clean handoff back to Glimmer.

The hybrid configuration passed 75 regression tests with three skips. After restoring the pre-trial lineup and removing two hybrid-only checks, 73 tests passed with three skips. We verified all ten roles in the Python, browser and Starship profiles. Enabling independent review changes only the reviewer. Strata and its dedicated model copies were removed from the test machine. Basalt remains available for separate experiments.
