# Final Snake and Commerce model-selection results

December 6, 2026. Each trial replayed one stage of the General coding workflow from a frozen project checkpoint. The Commerce comparison finished with 89 passes, 64 failures and 18 withdrawals across 171 scheduled draws. Codex scored the sealed Commerce submissions against the stage gates. The supplemental Qwen4-opt schedule had a single candidate, so its identity was inferable during grading.

## Quality rankings across both projects

The ranking compares candidates evaluated on both projects for the same role. Each rate pair gives **Snake / Commerce output tokens per second**. Rates divide verified completion tokens, including reasoning, by candidate request time, including prompt processing. Separate reviewer calls are excluded. A withdrawal earns no pass or failure.

| Step | Quality leader and output tok/s | Closest runner-up and output tok/s | Evidence |
| --- | --- | --- | --- |
| 1. Planning | HyperQwen medium · 105.24 / 107.55 | Qwen4-opt · 191.75 / 219.58 | HyperQwen passed 2/3 on each project. One Snake draw failed before its checker ran. Qwen4-opt passed 3/3 Snake and 0/3 Commerce. Each Commerce plan required an unavailable offline dependency. Snake allowed up to two checker rounds. Commerce graded the first submission. |
| 2. Plan checking | Gemma 31B IQ4_XS · 29.93 / 26.92 | HyperQwen medium · 106.77 / 103.16 | Both identified 5/6 distinct planted flaws. Gemma got 24/27 decisions right with zero false blockers on nine clean inputs. HyperQwen got 23/27 with one false blocker. Gemma missed the Snake HTML entry issue. HyperQwen missed the excluded Commerce SKU tests. |
| 3. Implementation | HyperQwen medium · 110.68 / 92.70 | Qwen4-opt · 95.83 / 37.33 | Both compiled on 6/6 draws. HyperQwen passed three complete Snake suites, Qwen4-opt two. Neither passed a complete Commerce suite. Qwen4-opt passed 39, 42 and 44 of 49 Commerce cases and had the strongest partial Commerce builds. |
| 4. Smoke tests | HyperQwen medium · 114.82 / 107.00 | Flash-Next · 22.50 / 33.36 | HyperQwen qualified 2/3 Snake suites and 3/3 Commerce suites. Flash-Next qualified 1/3 on Commerce. Its scored Snake suite required five author corrections against a limit of three. Its other two Snake draws were withdrawn. |
| 5. Independent tests | No qualifier. Closest was HyperQwen medium · 108.25 / 109.88 | Qwen4-opt · 197.84 / 207.02 | Two HyperQwen Commerce suites passed both clean controls but recorded zero confirmed mutant detections against a 7/8 bar. One Qwen4-opt Snake suite passed the reference and failed the delivered app. Neither earned a qualifying score on either project. |
| 6. Repair | Qwen4-opt · 99.57 / 54.92 | HyperQwen medium · 97.40 / 83.96 | Both passed 3/3 Snake repairs. Qwen4-opt won Commerce 24/27 to 21/27, gaining two compiler fixes and one Run 25 fix. All three seeds for both models passed the concurrent PUT/click witness. |
| 7. Code review | Qwen4-opt · 179.27 / 187.46 | HyperInkling high · 205.49 / 184.52 | Both found 6/8 planted Snake defects. Qwen4-opt passed 3/3 clean Snake reviews and Inkling passed 1/3. On Commerce they each passed 1/3 clean reviews. Qwen4-opt located 3/5 attempted planted defects and earned full credit on two. Inkling located 0/3. No Commerce reviewer qualified. |

Implementation is ranked by complete suites among models that compiled every draw. HyperInkling high tied HyperQwen on Snake at 3/3 and took 5.06 stage minutes versus 14.58 for HyperQwen. It passed both Commerce compiler gates on two of three draws. Startup and discovery failures left incomplete per-case measurements for several Commerce submissions.

## Final Commerce comparison

Entries give passes / scored draws and candidate output tok/s. Flash-Next withdrew five repairs after its seventh failure. At code review, HyperQwen and HyperInkling each withdrew five draws and Qwen4-opt withdrew three.

| Step | HyperQwen medium | HyperInkling high | Gemma 31B IQ4_XS | Flash-Next | Qwen4-opt |
| --- | --- | --- | --- | --- | --- |
| Planning | 2/3 · 107.55 | — | — | 0/3 · 38.63 | 0/3 · 219.58 |
| Plan checking | 9/12 · 103.16 | — | 10/12 · 26.92 | — | — |
| Implementation | 0/3 · 92.70 | 0/3 · 195.31 | — | — | 0/3 · 37.33 |
| Smoke tests | 3/3 · 107.00 | — | — | 1/3 · 33.36 | — |
| Independent tests | 0/3 · 109.88 | — | 0/3 · 28.61 | — | 0/3 · 207.02 |
| Repair | 21/27 · 83.96 | — | — | 15/22 · 23.92 | 24/27 · 54.92 |
| Code review | 0/6 · 100.14 | 1/6 · 184.52 | — | — | 3/8 · 187.46 |

Qwen4-opt's 24 repairs comprised 9/9 compiler fixes, 6/9 smoke fixes and 9/9 Run 25 fixes. Every model failed all three seeds on smoke checkpoint 20. HyperQwen finished its 27 draws in 182.17 stage minutes and Qwen4-opt in 331.77. HyperQwen passed 16 of the same 22 draws on which Flash-Next passed 15. [Commerce grades, timings and submission-packet hashes](../benchmarks/reports/model-selection-2026-12/commerce-results.json)

## Final Snake draws

The original Qwen4 IQ4_XS deployment completed its third Snake implementation after the December 3 report, finishing 3/3 at 75.45 output tok/s. The subsequent B11 Qwen4-opt deployment used a 200,000-token context. Its full campaign accounted for 41 slots across 19 fixtures, with 20 passes, 19 failures and two withdrawals.

| Qwen4-opt step | Snake quality | Output tok/s |
| --- | --- | ---: |
| Planning | 3/3 accepted on the first check | 191.75 |
| Plan checking | 3/15 correct decisions | 184.34 |
| Implementation | 2/3 passed all 22 cases. The third build compiled and passed 15/22. | 95.83 |
| Smoke tests | 0/2 scored, one withdrawn | 180.17 |
| Independent tests | 0/2 scored, one withdrawn | 197.84 |
| Repair | 3/3 fixed the archived defect, preserving 25 previously passing checks each time | 99.57 |
| Code review | 3/3 clean, 6/8 planted defects found, zero host-rejected citations | 179.27 |

The separate December 4 engine comparison recorded a 3/3 Qwen4-opt Snake implementation result using its own relay and trials. The cross-project ranking uses the B11 General workflow draws. [B11 Snake outcomes and throughput](../benchmarks/reports/model-selection-2026-12/snake-qwen4-opt-results.json) · [Earlier Snake candidates and evaluation methods](development-summary-2026-12-03.md) · [Separate engine comparison](qwen4-200k-decode-2026-12-04.md)
