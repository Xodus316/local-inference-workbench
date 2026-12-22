# Why Agentic Build v2 now defaults to Glimmer Windows Turbo

22 December 2026 · RTX 3090, 24 GB VRAM · 64 GB system memory · Windows host

**Glimmer Windows Turbo matched Nano on every scored Snake and Commerce run and completed the work substantially sooner.** On the short workflow, Glimmer produced the same working code with or without a separate Seal2 reviewer. Moving to Seal2 cost over two minutes. The new default therefore keeps all ten model roles on Glimmer and offers [independent Seal2 review](glimmer-windows.md) when another model's judgment matters.

Two limits affect this decision. The seven recurring Commerce failures are still open, and none of the three shortened lineups completed a new interactive scene. Keep the independent host checks. Model-written tests missed real defects, including swapped side shields.

## Implementation trials

Each score cell lists three runs in order. Time is the median in seconds through verification, including compilation and allowed fixes. The [36-run CSV](../benchmarks/reports/glimmer-nano-implementation-2026-12-22.csv) contains per-run scores, times, token counts, failed cases and extra attempts. These trials replayed the implementation step from archived inputs. They exclude startup, routing and time spent on invalid attempts. The workflow section below counts startup.

| Deployment | Snake out of 22 | Median s | Commerce out of 49 | Median s |
| --- | --- | ---: | --- | ---: |
| Glimmer stock Meta INT4 | 22, 22, 22 | 106.6 | 42, 42, 42 | 485.3 |
| **Glimmer Windows Turbo** | **22, 22, 22** | **67.2** | **42, 42, 42** | **397.2** |
| Glimmer Linux Turbo | 22, 22, 21 | 61.2 | 42, 41, 35 | 336.6 |
| Glimmer vLLM Humming W4A16 | 22, 22, 22 | 102.1 | 42, 35, 42 | 624.6 |
| Glimmer Unsloth UD-IQ4_XS | 22, 22, 22 | 128.4 | 42, 41, 42 | 467.6 |
| NemoChonk Nano Ultra | 22, 22, 22 | 585.0 | 42, 42, 42 | 1,915.2 |

Windows Turbo reduced median time against stock by 37% on Snake and 18% on Commerce. Nano took 8.70 times as long on Snake and 4.82 times as long on Commerce. Linux Turbo won on median time, but lost one Snake case and eight Commerce cases across the three runs compared with Windows Turbo. Humming needed another 1,496.2 seconds for two stalled attempts and a dispatch error. Two earlier stock file path errors cost 679.8 seconds. A Linux evidence-copy restart happened after scoring. The interrupted, ungraded Humming attempt is excluded.

All 18 Commerce implementations missed concurrent click totals, revenue rounding and timestamps, deleted-product pricing, two report queries, frontend report tables and persisted counters. Some variants also missed other cases. Several Glimmer submissions passed a Java BigDecimal to a MongoDB increment that arrived as a string. That explains observed errors in those runs. The underlying cause was not verified across every submission. Nano needed two failed compiler checks across Commerce versus seven for Windows Turbo. The separate Commerce browser check was unavailable in the frozen image. The 49 cases are the observed suite.

**Controls.** OpenCode 1.19.0 replayed the Snake and Commerce fixtures. Windows Turbo and Nano matched on fixture and suite hashes. The older matched Seal2 Commerce seed 1 scored 39/49 in 655.0 s versus Windows Turbo's 42/49 in 397.2 s. Earlier Snake comparisons used a different harness revision. The [older end-to-end Snake comparison](agentic-build-v2-results-2026-12-09.md) used a different 15-check verifier.

- Glimmer 1.5 used DFlash-2, xhigh reasoning, one slot, temperature 1, top-p 0.95 and top-k 64. The stock qualification loaded all 53 target and 6 draft layers on CUDA. Windows Turbo used a 200,000-token context and Q8 KV cache. Startup GPU use was 18,663 MiB for the text-only Windows configuration versus 21,349–21,371 MiB for stock FP16 KV. The [manifest](../agentic_build_v2/examples/glimmer-win.files.json) includes the separately tested vision projector. The deployment comparison varied runtime and cache settings as well as weight packaging.
- [NemoChonk Nano 95B-A7B Preview Ultra](https://huggingface.co/strata-engine/NemoChonk-Nano-95B-A7B-Preview-Strata/tree/d0bfcb0caf0f74feb6537c84bc82a1efff98fb36) used Strata 0.2.36, engine 0.1.88, high reasoning and DMTP-5 at 200,000 tokens. The text server placed 4,713 of 14,336 experts in the GPU pool. Speculation used greedy decoding, so Nano's three rows per task represent repetitions rather than independent samples.

## Starship Duel

Each deployment received the same prompt for a two-ship browser game, brokered web research and a requirement to test the result. Screenshot access varied as shown. Each game was playable and received a partial pass. There was one attempt per deployment, with runtime recovery allowed. Times cover first request through final answer and exclude startup and independent review.

| Measurement | Windows Turbo text | Windows Turbo vision | Nano Ultra vision |
| --- | ---: | ---: | ---: |
| Elapsed | ~11m 51s | 11m 35s | 3h 05m 46s |
| Completed requests | 27 | 30 | 70 |
| Searches / page opens | 8 / 8 | 11 / 9 | 9 / 16 |
| Screenshots supplied | 0 | 11 | 19 |
| Generated tokens | 52,453 | 60,727 | 87,880 |
| Model HTTP seconds | 362.4 | 386.5 | 8,813.4 |
| Checks reproduced / claimed | 33/37 | 35/35 | 34/34 |
| Independent directional shield checks | 32/32 | 32/32 | 16/32 |
| Opening at 1280 × 720 | Enemy clipped | Enemy offscreen with indicator | Both ships visible |

The shield checker fired from four sides at four headings and two viewport sizes. Nano reversed port and starboard on every lateral hit. Its own suite shared that assumption. Nano framed both ships best at the start. The text Glimmer run overstated its test count. The vision run reproduced its claim and handled targeting, movement and automatic fire, but the enemy center started about 212 pixels below the 720p playfield. Active pursuit led to victories in 31.1 and 24.4 seconds at the two resolutions. Passive trials sometimes exceeded 148 seconds. These are limited observations of game balance.

Glimmer's standalone image transcription probe succeeded. DFlash-2 accepted 12,182 draft tokens after the first screenshot. Nano accepted none after image input on the tested runtime. Nano's elapsed time includes a 300-second stall and recovery after 60 calls and a second recovery after 66 calls when the requested completion would exceed the context. The final run preserved history, adjusted the GPU reserve and limited subsequent output to available space. Differences in tokenizers, runtime and web requests confound speed attribution. The 16-second difference between Glimmer trials does not establish a speed benefit from vision.

## Short workflow trials

The initial Glimmer-only Python trial ran four unittest methods. Three used subtests whose failing cases disappeared from the JUnit stub record. The host saw a change from one to four recorded cases and correctly stopped after 159.2 s. A repeat using plain assertions finished in 163.1 s with 16/16 tests. Both implementations passed 1,365 independent inputs and both suites killed six deliberate defects. Model requests for the initial combined exercise spanned 6m 53s, with overlapping probes and no startup included. Its docking scene worked. The artist repaired the hidden ring but reached the nine-turn limit before signaling completion.

For the new comparison each lineup started with no model process resident on the card. The three runs were sequential in table order. Each used the same plain-assertion instruction, cached summary of Python's median_low documentation, pricing bugs, control frames and 6,144-token response budget. Research retrieval was simulated from verified material. The standard v2 engine handled the Python build. Separate probes exercised roles that the successful build would otherwise skip. [Machine-readable timing and outcomes](../benchmarks/reports/glimmer-lineups-2026-12-22.json) include the stage breakdown.

| Lineup | First load | Handoff | Work | Release | Observed total |
| --- | ---: | ---: | ---: | ---: | ---: |
| Previous default, HyperQwen then Seal2 | 120.1 s | 157.1 s | 186.4 s | 1.2 s | 7m 45s |
| Fast, Glimmer throughout | 203.3 s | None | 171.1 s | 1.2 s | 6m 16s |
| Balanced, Glimmer then Seal2 for the final phase | 30.0 s | 135.3 s | 160.7 s | 1.1 s | 5m 27s |

A load includes file checks and server readiness. A handoff includes releasing the previous model. File verification alone took 183.1 s on Glimmer's first launch and 11.8 s on its second. The operating system cache was left intact. Balanced had the shortest observed run. Replacing just the first load with the same value for each Glimmer run gives a **124.9-second advantage for Fast**. At the first load cost, Fast would take 6m 16s and Balanced 8m 20s. At the second, they would take 3m 22s and 5m 27s. These are estimates from one run each. Failed stages shortened the runs.

| Probe | Previous default | Fast | Balanced |
| --- | --- | --- | --- |
| Bad plan | Rejected without explanation | Both mistakes identified | Both mistakes identified |
| Python workflow | Stopped at test authoring | Completed, 17/17 | Completed, 17/17 |
| Hidden inputs | No implementation | 1,365/1,365 | 1,365/1,365 |
| Faults caught | No qualified suite | 6/6 | 6/6 |
| Pricing repair / review fix | 13/13 each | 13/13 each | 13/13 each |
| Disputed expectations | 2/2 | 2/2 | 2/2 |
| New scene | Draft truncated twice | Tool output rejected after layout | Draft truncated twice |

HyperQwen's two test submissions arrived as single lines. The host found no executable acceptance criteria. This observation does not isolate generation from transport. Both Glimmer runs recovered from a truncated test draft and produced byte-identical source and acceptance tests. Every pricing probe included three visible and ten hidden cases. Both models routed diagnosis correctly but initially inferred the wrong source-level cause from limited evidence. Both fixed it after inspection. Seal2 named the correct file and line for the negative-count defect. Glimmer omitted the location. Seal2 also incorrectly reported that the valid Python build had no acceptance tests because the review diff excluded them.

**Matched follow-ups.** With the same previously approved contract and frozen suite, Glimmer took 19.5 s and Seal2 28.3 s through the Python gates. Both passed 16/16 and all 1,365 hidden inputs. Glimmer finished in seven implementation turns. Seal2 hit ten turns, left a redundant test runner and passed the actual unchanged host gates. Both vision models accepted the valid initial and docked frames, rejected the missing target and restored it in eight turns. Both passed the click test and cited the correct gameplay test. Seal2 supplied the requested reference ID. Glimmer relied on the unique-title fallback. Follow-ups added 106.7 s for Glimmer and 96.3 s for Seal2 outside the table. These results do not convert any failed original stage into a pass.

The Balanced test moved arbitration, review, fixes and visuals together. The new independent-review option moves only the reviewer, so repeated fixes can cause additional swaps. The reduced test budgets were chosen for screening. They do not predict long-project reliability.

## Live integration and residency

A separate hardware check started a managed server in 235.3 s, including verification. Two distinct Python planning jobs reused that server and reached the plan approval boundary in 8.0 s and 5.8 s without any model reload. These are planning times only. Total GPU use stayed at 21,115 MiB (20.6 GiB) between jobs, up from 1,248 MiB before launch. Switching to the independent Seal2 reviewer took 143.4 s. It rejected a deliberately incorrect plan, and GPU use returned to 1,256 MiB after shutdown.

The original image challenge consumed its entire 100-token allowance twice without a usable transcription. With a 2,048-token allowance, three fresh challenges passed on the first attempt, including a two-image request through the resident client. This checks that pixels reach the model. It does not establish drawing quality. [Foreground residency](glimmer-windows.md#reuse-glimmer-for-a-sequence-of-jobs) is optional because holding that much VRAM can prevent other jobs from using the card.
