# OpenCode and Pi on Qwen4 with Seppia v0.5.0

On December 5, 2026, OpenCode recovered the previously failed Snake seed 2. It wrote all four files and passed all 22 frozen browser cases in 114.4 seconds including verification. Pi completed the same seed in 64.6 seconds. Both clients passed all three implementation seeds on their first attempt.

| Task | Seed | OpenCode generation | Pi generation | OpenCode with verification | Pi with verification |
|---|---:|---:|---:|---:|---:|
| Implement Snake | 1 | 143.1 s | 20.9 s | 172.3 s | 48.0 s |
| Implement Snake | 2 | 76.7 s | 36.9 s | 114.4 s | 64.6 s |
| Implement Snake | 3 | 188.7 s | 40.9 s | 214.7 s | 65.5 s |
| Repair score persistence | 1 | 244.3 s | 145.6 s | 272.7 s | 172.3 s |

Across the three Snake implementations, Pi made 14 model requests and generated 22,308 tokens. OpenCode made 24 requests and generated 70,938 tokens. Median generation plus verification time was 64.6 seconds with Pi and 172.3 seconds with OpenCode.

## Repair quality

The archived game failed one of 22 browser cases. The two clients received the same original source and failure receipt. Each saved repair passed 22/22 on three browser-suite runs. Both changed only `web/snake.js` and avoided placing food directly ahead of the snake. OpenCode allowed that cell if it was the only empty cell. Pi excluded it unconditionally.

A separate isolated check ran each saved food-placement function on a connected, 399-segment snake with one empty cell directly ahead. The original and OpenCode returned that cell. Pi returned no food. This check exercises the placement function independently of the browser suite. The frozen suite uses random food positions. Its unmodified starting project scored 21/22, 22/22 and 22/22 on three fresh runs.

## Runtime and measurement

- One RTX 3090, Seppia v0.5.0 native Windows release, Qwen4-35B-A3B UD-IQ4_XS, DFlash2 and Seal2. OpenCode 1.19.0 and Pi 1.8.0 used the same loopback endpoint. The forwarding layer preserved native streaming and tool calls and applied the same seed, high reasoning effort, 65,536 output cap, temperature 1, top-p 0.95 and top-k 20.
- Seppia reported 200,000 available context tokens and 616,000,000 bytes of GPU KV, with host and disk KV parking disabled. The largest individual prompt was 42,836 tokens on Snake and 61,904 on repair. Sampled Windows process counters showed 20,546–20,610 MiB dedicated and 402.5 MiB shared. Windows reports shared memory for the process as a whole.
- Each draw used a fresh worktree and client state. Seppia reported zero reused tokens on the first model request of every draw and reused live prefixes within a draw. Clients retained their native tool schemas and system prompts. Both could search and read project files, and writes were limited to the same approved paths. The independent Docker verifier ran the unchanged compile and browser checks.
- Stage times sum the measured client and verifier durations with the model loaded. CPU verification could overlap the next GPU draw. The additional browser rechecks and last-cell check are excluded from these times.

## Comparison with Qwen4-opt

With OpenCode, Seppia v0.5.0 finished the three verified Snake builds in a median of 2m 52s. The earlier Qwen4-opt MTP profile took 7m 57s and also passed 22/22 on all three seeds. The 2.8× difference compares the complete client and engine configurations across the two studies. Seppia reused the live GPU prefix across tool calls. Qwen4-opt's tested cache settings caused it to reread the prompt on each turn. The amount of generated work and the streaming relay also differed.

The latest near-full-context high-effort coding measurements remain 171.9 tokens/s for Qwen4-opt, 130.6 for the earlier Seppia Seal2 build and 145.5 for the earlier Seppia FP8 build. The v0.5.0 client comparison used shorter prompts, so its ranking at roughly 196K input tokens remains open. [Earlier engine comparison](qwen4-200k-decode-2026-12-04.md)

[Per-run timings, token counts, repair repeats and last-cell results](../benchmarks/reports/qwen4-opencode-pi-2026-12-05.json)
