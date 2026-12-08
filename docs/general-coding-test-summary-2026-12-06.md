# General coding test summary through December 6, 2026

On December 7, Agentic Build became the General coding engine. The model-selection results below describe the earlier trials. [December 7 workflow and gameplay results](agentic-build-results-2026-12-07.md)

The seven-stage Snake and Commerce comparison found the clearest cross-project gains in plan checking and repair. Gemma 31B IQ4_XS made 24/27 correct plan-checking decisions with zero false blockers. Qwen4-opt fixed 24/27 Commerce defects. In the subsequent six-draw Commerce pilot, Qwen4 on Seppia Seal2 fixed 5/5 selected defects against Qwen4-opt’s 4/5, including a smoke failure every finalist had missed. No independent-test author qualified on either project. [Final rankings, closest runners-up and throughput for every stage](model-selection-results-2026-12-06.md)

## Fixtures, controls and backend qualification

The November 25 Snake delivery and Commerce Run 25 supplied completed projects for replay. Across 37 archived runs, the harness indexed 99 recorded stage inputs and 31 derived inputs. Twelve recorded inputs used an older schema and were retained for historical comparison. Eight recorded CPU replays reproduced their original verdicts and covered all seven stages. The 46 prepared baseline comparisons reproduced their input hashes. A new rehearsal-timer brief provided an unseen planning control. [Snake delivery](snake-end-to-end-2026-11-25.md) · [Commerce delivery](development-summary-2026-11-25.md) · [Recovery and prototype trials preceding the campaign](development-summary-2026-11-30.md)

Both projects passed the shared browser, clock and DOM controls. CPU witnesses distinguished six flawed plans per project, eight defects per reference app, eight corresponding variants per delivered app for code review, and four contradictory test expectations. A separate concurrent PUT-and-click check exposed a Commerce defect the archived suite missed. The harness also exercised three-backend handoff, exact-owner shutdown and transport drain. Preflight ran 814 core tests with one skip and passed all 54 adapter tests. [CPU proofs, placement checks and tool-call probes](development-summary-2026-12-03.md)

## Snake candidate screening

The initial GGUF fit probes used a 24 GiB RTX 3090 and a 65,536-token context. HyperQwen and HyperInkling used 98,304. Flash-Next used Strata with system RAM. The later Qwen4-opt and Seal2 deployments used 200,000. The table highlights the result that best explains each batch. Early withdrawals are counted separately in the stage tables. [Original Snake stage tables](development-summary-2026-12-03.md) · [Completed Qwen4 and Qwen4-opt results](model-selection-results-2026-12-06.md#final-snake-draws)

| Batch | Candidate | Snake outcome |
| --- | --- | --- |
| B0 | HyperQwen | Medium passed 3/3 implementations and 3/3 repairs, qualified 2/3 smoke suites and found 5/8 planted review defects. The baseline also tested reasoning off for smoke and extra-high for implementation and repair. |
| B1 | HyperInkling | High passed all 22 implementation cases on each of three draws in 5.06 total stage minutes. HyperQwen medium needed 14.58. No independent suite qualified. Extra-high passed 1/3 repairs. |
| B2 | Gemma 31B IQ4_XS, thinking on | Made 14/15 correct plan-checking decisions and found 5/8 planted review defects. All three plans needed more than two checker rounds. |
| B3 | Gemma 26B | Its first plan exceeded the correction window. Its checker accepted 4/6 clean plans before cutoff. |
| B4 | Gemma 31B QAT | Passed 3/3 clean reviews and found 3/6 attempted planted defects at 6.90 output tokens/s. Two draws were withdrawn. |
| B5 | Qwen 3.6 35B A3B | Raised false blockers on both attempted plan checks. Its one attempted smoke suite never reached reference execution. |
| B6 | Devstral Small 2 | Produced three independent-test drafts. None qualified before cutoff. |
| B7 | Flash-Next | Passed both attempted implementations and all three repairs. Its scored smoke suite passed the reference after five author corrections against a limit of three. |
| B8 | Coder-Next | Compiled and passed 20/22 implementation cases. The other two draws were withdrawn. |
| B9 | HyperInkling high | Found 6/8 planted defects with zero rejected citations. Only 1/3 clean reviews passed. |
| B10 and follow-up | Qwen4 IQ4_XS on llama.cpp | All three plans passed the first check. Completing the third implementation brought it to 3/3 full suites at 75.45 output tokens/s. |
| B11 | Qwen4-opt | Across all seven stages, 20 passes, 19 failures and two withdrawals. Passed 3/3 plans, 2/3 implementations and 3/3 repairs. Passed 3/3 clean reviews and found 6/8 planted defects. |

## Commerce finalists and the Qwen4-opt extension

The schedule closed with **89 passes, 64 failures and 18 withdrawals across 171 draws**. These include the 47-slot Qwen4-opt extension. Codex graded sealed submissions against the stage gates. HyperQwen participated as a candidate. The extension had a single candidate, so its identity was inferable. [Per-model scores, candidate tokens/s and receipt hashes](model-selection-results-2026-12-06.md#final-commerce-comparison)

| Stage | Commerce result |
| --- | --- |
| Planning | HyperQwen medium passed 2/3. Flash-Next and Qwen4-opt each went 0/3. |
| Plan checking | Gemma 31B IQ4_XS made 10/12 correct decisions and HyperQwen made 9/12. |
| Implementation | HyperQwen, HyperInkling and Qwen4-opt each went 0/3 on the complete suite. Qwen4-opt compiled all three and passed 39, 42 and 44 of 49 reported cases. |
| Smoke tests | HyperQwen qualified 3/3 suites and Flash-Next qualified 1/3. |
| Independent tests | HyperQwen, Gemma 31B IQ4_XS and Qwen4-opt each went 0/3. Two HyperQwen suites passed both clean controls but detected zero confirmed mutants against a 7/8 bar. |
| Repair | Qwen4-opt passed 24/27, HyperQwen 21/27 and Flash-Next 15/22 with five withdrawals. Qwen4-opt and HyperQwen each passed all three concurrent-update draws. |
| Code review | No reviewer qualified. Qwen4-opt passed 3/8 scored draws, HyperInkling 1/6 and HyperQwen 0/6. |

## Qwen4 engine and client tests

The engine comparison covered llama.cpp, PolyStrata, freetoken, Qwen4-opt and Seppia, plus a Q8_0 offload trial. In the near-full-context coding rerun with roughly 196K uncached input tokens and 384 generated tokens, median decode rates were **187.7 tokens/s for Seal2**, **171.9 for Qwen4-opt** and **162.6 for Seppia FP8**. FP8 had the shortest whole request at 33.7 seconds. A separate Qwen4-opt implementation trial passed all 22 Snake cases on three draws. [Engine versions, quantizations, placement and per-seed timings](qwen4-200k-decode-2026-12-04.md)

With Seppia fixed, OpenCode and Pi each passed all 22 Snake cases on three seeds. Median time through verification was 172.3 seconds for OpenCode and 64.6 for Pi. Both repaired the browser suite. Only OpenCode’s repair placed food correctly when one board cell remained. [Matched client trials and repair control](qwen4-opencode-pi-2026-12-05.md)

## Matched Commerce Seal2 pilot

One implementation and five repairs reused seed 1, the original fixture hashes and the Commerce host at `93fa915`. The candidate used Qwen4-35B-A3B UD-IQ4_XS with high reasoning on native Seppia v0.5.0, DFlash2 and Seal2. A two-turn tool-call probe and terminal token-count checks preceded scoring. The six pilot draws are separate from the 171-draw schedule. [Draw-level verdicts, token counts, timings and hashes](../benchmarks/reports/model-selection-2026-12/commerce-seal2-pilot.json)

| Draw and checkpoint | Seal2 | Qwen4-opt | HyperQwen medium | HyperInkling high |
| --- | ---: | ---: | ---: | ---: |
| Implementation · 1 | Fail · 195.65 | Fail · 31.91 | Fail · 92.43 | Fail · 200.58 |
| Compiler repair · 3 | Pass · 187.80 | Pass · 55.92 | Fail · 84.75 | — |
| Smoke repair · 20 | Pass · 193.67 | Fail · 74.33 | Fail · 94.29 | — |
| Smoke repair · 24 | Pass · 170.58 | Pass · 98.96 | Pass · 77.33 | — |
| Regression repair · 54 | Pass · 160.11 | Pass · 44.63 | Fail · 84.40 | — |
| Concurrent PUT and click · 77 | Pass · 126.04 | Pass · 44.66 | Pass · 80.47 | — |
| **Five repairs combined** | **5/5 · 182.42** | **4/5 · 69.73** | **2/5 · 84.41** | — |

Each cell gives the verdict and verified output tokens/s including reasoning. The denominator is native request time including prefill. The combined rate divides total output tokens by total native seconds. Seal2 used 19.85 native minutes for the five repairs and Qwen4-opt used 62.85. HyperInkling had no matched repair draws. On checkpoint 20 Seal2 preserved all 13 previously passing checks. On checkpoint 77 it preserved all 61 and passed three rounds of the concurrency witness.

On implementation, Seal2 and Qwen4-opt both compiled the 79-file app and passed 39/49 reported cases. Both failed the Python unit-test, trusted API and trusted held-out gates. Seal2 took 8.02 native minutes and Qwen4-opt took 97.48. HyperQwen reached both compiler gates and failed API startup. HyperInkling stopped during backend compiler repair.

## Workflow selected and verified

The installed development lineup uses HyperQwen medium for planning, Gemma 31B IQ4_XS for plan checking, HyperInkling high for implementation and its smoke suite, and HyperQwen medium for independent tests. Qwen4 Seal2 handles repair and code review. Smoke ownership follows the implementer by design. Independent-test authorship remains an assignment with no qualifying benchmark result.

The initial routing change passed 887 tests with two skips across the split regression run. The deployment check prepared the four packages and closed their leases. The Seal2 integration then passed 99 focused tests with one skip. A live check repaired arithmetic on three inputs, resolved a review citation to the faulty source line, settled six requests in one native process and released the GPU. Seal2’s measured quality advantage is on the five selected Commerce repairs. Its code-review check verified integration. Full comparative Seal2 review scores and a fresh end-to-end delivery with this lineup remain unmeasured.
