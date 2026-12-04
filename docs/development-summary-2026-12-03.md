# General coding model-selection results through December 3, 2026

**HyperInkling high produced the clearest improvement on Snake.** It built the game three times and passed all 22 frozen cases each time, taking 5.06 stage minutes total to HyperQwen medium’s 14.58. That result did not carry over to Commerce. Both candidates went 0/3 on its implementation gate. Qwen4 was promising as a Snake planner, with three first-round acceptances. No Snake independent-test author qualified a suite.

These experiments replayed individual stages from saved project checkpoints. The strongest implementation, planner or reviewer in one row has yet to be tested together with the other stage leaders in a fresh end-to-end delivery. Earlier full-workflow trials are covered in the [November 27 development summary](development-summary-2026-11-27.md) and [November 28–30 prototype results](development-summary-2026-11-30.md).

## Test design and CPU checks

- **Recovery controls.** The November 26 Windows controls exercised stopping at the verifier budget, correcting only failed test entries, and resuming a settled checkpoint. The imported tree passed 743 core tests with eight skipped and all 43 adapter tests. The final tree passed 775 core tests with eight skipped and all 44 adapter tests.
- **Recorded replay.** Across 37 archives, 99 stage inputs were recorded and 31 were derived from checkpoint-bound artifacts. Twelve recorded inputs used an older schema and were kept for historical comparison only. Eight recorded replays reproduced their original verdicts, covering all seven stages. Derived inputs had no historical verdict. All 46 baseline comparison entries reproduced their prepared input hashes.
- **Controls for scoring.** Snake and Commerce both passed the shared browser-launch, clock and DOM checks. CPU witnesses verified six flawed plans per project, eight defects per reference app, eight corresponding defects per delivered app for code review, and four contract-contradicting test expectations. The clean controls passed. A separate concurrent-update check distinguished the broken and repaired Commerce apps where the archived suite alone passed both. A small rehearsal-timer brief supplied a third, previously unseen planning control.
- **Dispatch and accounting.** The harness exercised three-backend handoffs, tracked load and swap time, and checked ownership and transport drain before switching. Preflight ran 814 core tests with one skip and passed all 54 adapter tests. An initial Snake implementation replay exposed a 44-token framing error on a tool continuation. A two-turn OpenCode probe verified the corrected request count before scoring resumed on a separately labeled runtime. Terminal host rejections counted as model failures. Infrastructure attempts and their receipts were retained separately.

## Hardware and model qualification

The GGUF probes used a 24 GiB RTX 3090 at 65,536 tokens of context. The HyperQwen and HyperInkling baseline deployments used 98,304. Each request’s output allowance also had to fit after its input and framing.

| Deployment | What the fit or tool probe established |
| --- | --- |
| Gemma 4 31B IQ4_XS, Gemma 4 26B Q4_K_M, Gemma 4 31B QAT | All three ran fully on the GPU. IQ4_XS used thinking on. The 26B used thinking and multi-token prediction, including its draft embedding on CUDA after a placement fix. QAT used thinking off and reached 22,442 MiB of device use. |
| Devstral Small 2 and Coder-Next | Both fit on the GPU. Coder-Next UD-IQ2_XXS also passed the OpenCode file-read probe before its implementation draw. |
| Qwen 3.6 A3B | The initial tool challenge failed. A launcher that reported all 41 layers on GPU still mapped 515 MiB of weights on CPU. Pinning the token embedding to CUDA and enabling flash attention verified GPU residency. The scored adapter then completed the read and returned the challenge with extra text. It passed the original content check and missed the supplementary exact-text check. |
| Flash-Next IQ3_XXS | Pinned Strata used VRAM and system RAM with thinking off. It passed the tool challenge. The fit run reached 22,897 MiB of device use and a 25.30 GiB process working set. Structured responses were scored from the original terminal text. |
| Qwen4-35B-A3B UD-IQ4_XS | At high reasoning, llama.cpp b12973 loaded all 42 transformer layers and the KV cache on CUDA. The separate n-gram table was mapped in system RAM. The probe passed an OpenCode read and exact JSON return, reached 21,008 MiB on the GPU and returned to 860 MiB after shutdown. |

## Snake results by stage

Each draw is one fixture and seed. B0 is the historical HyperQwen baseline. Challengers reused its inputs and seeds. A challenger could displace a baseline on equal passes by taking under half its stage time. Once qualification or selection was out of reach, remaining draws or fixed reviews could be withdrawn. A withdrawal can include partial work. It earns no verdict.

Candidate output tokens/s is total generated tokens, including reasoning, divided by the elapsed time of verified native requests, including prefill. It excludes separate checker and reviewer calls. Stage minutes below include host checks and measured partial draws, and exclude backend routing. A time covering two draws is the total for those two draws.

| Stage | Batch and candidate | Result on the measured inputs | Withdrawn | Stage min | Output tokens/s |
| --- | --- | --- | ---: | ---: | ---: |
| 1. Plan | B0 HyperQwen medium | 2/3 within two checks, one infrastructure failure | 0 | 12.23 | 105.24 |
| | B2 Gemma 31B IQ4_XS | 0/3 within two checks, all accepted on rounds 3–4 | 0 | 25.04 | 32.79 |
| | B3 Gemma 26B | First plan exceeded the correction window before cutoff | 3 | 7.06 | 129.71 |
| | B7 Flash-Next | 1/1 within two checks | 2 | 7.84 | 32.20 |
| | B10 Qwen4 | 3/3 on the first check | 0 | 9.79 | 75.36 |
| 2. Check plan | B0 HyperQwen medium | 14/15 decisions, identified 3/3 distinct flaws | 0 | 17.16 | 106.77 |
| | B2 Gemma 31B IQ4_XS | 14/15 decisions, identified 2/3 distinct flaws | 0 | 15.08 | 29.93 |
| | B3 Gemma 26B | 4/6 decisions on clean plans | 9 | 10.70 | 137.01 |
| | B5 Qwen 3.6 A3B | 0/2, two false blockers | 13 | 0.41 | 84.04 |
| | B7 Flash-Next | 0/2, two false blockers | 13 | 3.69 | 26.06 |
| | B10 Qwen4 | 1/3 on a clean plan, two false blockers | 12 | 13.85 | 81.59 |
| 3. Implement | B0 HyperQwen medium | 3/3, all 22 cases each time | 0 | 14.58 | 110.68 |
| | B0 HyperQwen xhigh | 3/3, all 22 cases each time | 0 | 21.19 | 97.47 |
| | B1 HyperInkling high | 3/3, all 22 cases each time | 0 | 5.06 | 208.84 |
| | B7 Flash-Next | 2/2 passed the suite | 1 | 9.76 | 39.24 |
| | B8 Coder-Next | 0/1, compiled and passed 20/22 cases | 2 | 2.84 | 32.59 |
| | B10 Qwen4 | 2/2, all 22 cases each time | 1 | 9.08 | 81.61 |
| 4. Author smoke tests | B0 HyperQwen medium | 2/3 within three author corrections | 0 | 39.65 | 114.82 |
| | B0 HyperQwen off | 0/3 | 0 | 31.25 | 88.84 |
| | B5 Qwen 3.6 A3B | 0/1, never reached reference execution | 2 | 7.47 | 96.02 |
| | B7 Flash-Next | 0/1, reference passed after five corrections | 2 | 24.31 | 22.50 |
| | B10 Qwen4 | First draw exceeded three corrections, two unstarted | 3 | 30.92 | 74.28 |
| 5. Author independent tests | B0 HyperQwen medium | 0/3 qualified | 0 | 217.38 | 108.25 |
| | B1 HyperInkling high | 0/3, all capped before submitting tests | 0 | 16.84 | 197.72 |
| | B2 Gemma 31B IQ4_XS | No qualifying suite, one reference failure before cutoff | 3 | — | 30.67 |
| | B6 Devstral Small 2 | Three drafts, none qualified before cutoff | 3 | 34.48 | 35.32 |
| | B7 Flash-Next | Three drafts, none qualified before cutoff | 3 | 54.01 | 18.22 |
| | B10 Qwen4 | 0/2 scored, both hit an output cap. One saved draft withdrawn before review. | 1 | 71.75 | 77.16 |
| 6. Repair | B0 HyperQwen medium | 3/3 with zero regressions | 0 | 21.59 | 97.40 |
| | B0 HyperQwen xhigh | 3/3 with zero regressions | 0 | 25.74 | 93.69 |
| | B1 HyperInkling xhigh | 1/3, two output caps | 0 | 49.71 | 218.09 |
| | B7 Flash-Next | 3/3 with zero regressions | 0 | 12.62 | 25.59 |
| | B10 Qwen4 | 2/2 with zero regressions | 1 | 15.78 | 71.41 |
| 7. Review code | B0 HyperQwen medium | 3/3 clean, 5/8 planted | 0 | 23.54 | 101.35 |
| | B2 Gemma 31B IQ4_XS | 3/3 clean, 5/8 planted | 0 | 34.37 | 30.46 |
| | B3 Gemma 26B | 3/3 clean, 3/6 planted | 2 | 14.06 | 132.23 |
| | B4 Gemma 31B QAT | 3/3 clean, 3/6 planted | 2 | 4.56 | 6.90 |
| | B7 Flash-Next | 1/3 clean, 2/5 planted | 3 | 17.80 | 15.58 |
| | B9 HyperInkling high | 1/3 clean, 6/8 planted, zero rejected citations | 0 | — | 205.49 |
| | B10 Qwen4 | 1/3 clean including two context exclusions, 4/7 planted, zero rejected citations | 1 | 27.09* | 75.01 |

\* Two Qwen4 clean-review continuations could not fit after the initial input. Their full stage times are unavailable. Gemma B2 independent tests recorded 200.18 elapsed minutes including routing. B9 recorded 34.60 native request minutes, with incomplete stage timings for two capped clean draws.

**Baseline coverage.** B0 covered 50 distinct Snake slots after two superseded infrastructure rows were set aside. Across Snake, Commerce and the unseen timer, B0 planning passed 8/9. On the Snake and Commerce checker controls, it matched 23/27 expected decisions, identified five of six distinct flaws and raised one false blocker on nine clean-plan draws. It consistently missed the Commerce plan’s omission of product SKU test coverage. Qwen4’s 3/3 planning score is promising, although one B0 Snake draw never reached the checker. Qwen4 also spent 9.15 minutes switching backends for planning.

**Strata timing.** Flash-Next’s median engine decoding speed ranged from 34.10 tokens/s on independent tests to 55.65 on repair. Its observed candidate rates are lower because they include prompt processing. Nineteen backend switches contributed to 24.16 minutes of loading and routing across B7.

Snake repair repeated one archived failure across seeds and checked 25 previously passing cases. Flash-Next’s three fixes took 58% of baseline time, above the under-half threshold. Independent-test authors had to qualify on both the reference and the November 25 delivery before running on eight planted variants. None cleared those controls, so Snake defect detection by generated independent suites remains unmeasured. For code review, credit required a serious finding with a host-resolved anchor on a changed line. HyperInkling found the most defects, but its other two clean runs hit their output caps.

All 41 Qwen4 slots on 19 fixtures are accounted for. Its final shutdown record shows the container stopped with PID zero and the bridge closed. The transport-drain flag was false, so the final cleanup audit did not pass. The scored rows and their terminal timing receipts were reconciled separately.

## Commerce finalist results at pause

Each stage had two candidates. The campaign reused 17 archived submissions and independently graded outputs against frozen gates. HyperQwen participated only as a candidate. The schedule contains 26 fixtures, 62 fixture/seed pairs and 124 candidate slots. **94 slots are accounted for and 30 repair slots remain.** Of the 94, the formal grade summary covers 69, including ten withdrawals. One additional independent-test suite was recovered and checked on CPU. The other 24 are host-scored repairs awaiting independent grading.

| Stage | First candidate and outcome | Output tokens/s | Second candidate and outcome | Output tokens/s |
| --- | --- | ---: | --- | ---: |
| 1. Plan | HyperQwen medium 2/3 | 107.55 | Flash-Next 0/3 | 38.63 |
| 2. Check plan | Gemma 31B IQ4_XS 10/12 | 26.92 | HyperQwen medium 9/12 | 103.16 |
| 3. Implement | HyperInkling high 0/3 | 195.31 | HyperQwen medium 0/3 | 92.70 |
| 4. Author smoke tests | HyperQwen medium 3/3 | 107.00 | Flash-Next 1/3 | 33.36 |
| 5. Author independent tests | HyperQwen medium, zero confirmed defect detections from two recovered suites, one capped draw | 109.88 | Gemma 31B IQ4_XS 0/3 qualified on the reference | 28.61 |
| 6. Repair | HyperQwen medium 18/24 host passes, three draws left | 83.94 | Flash-Next, all 27 draws pending | — |
| 7. Review code | HyperInkling high 1/3 clean, 0/3 planted, five withdrawn | 184.52 | HyperQwen medium 0/3 clean, 1/3 planted, five withdrawn | 100.14 |

**Implementation.** All three HyperQwen submissions compiled. One failed API startup. The other two failed API, held-out and unit tests. Two HyperInkling submissions compiled. One then failed startup and unit tests, and the other failed API, held-out, unit and persistence-seeding checks. The third failed backend compilation after correction. An earlier Windows path-length error was reproduced on CPU and the runner moved to a shorter workspace before final scoring.

**Independent tests.** HyperQwen seeds 1 and 3 passed both the clean Commerce reference and the Run 25 delivery. For each suite, six planted apps still passed and two produced inconclusive frontend type-check failures while the candidate tests themselves passed. Neither suite reached the seven-of-eight detection bar. The 109.88 tokens/s includes all three seeds through each scored or recovered attempt.

**Code review.** Before dispatch, a CPU audit found that verification fields disclosed which fixtures were planted. All 117 chunks were refrozen with identical neutral fields for both candidates, preserving source, anchors and validator. HyperQwen diagnosed one additional defect but cited the line above the change. Its clean false blockers ruled it out even though the recorded withdrawal reason incorrectly said six planted hits were unreachable. Each candidate’s five withdrawn variants remain untested.
