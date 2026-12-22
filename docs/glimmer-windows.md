# Glimmer Windows Turbo for Agentic Build v2

New General coding jobs use Muse Glimmer 1.5 30B INT4 with DFlash-2 and the vision projector. The planner, plan checker, tester, implementer, repairer, arbiter, reviewer, fixer, game artist and visual critic share one model. Host checks and the frozen acceptance suite still control delivery. The [trial results](glimmer-nano-results-2026-12-22.md) explain why the default changed and where it failed.

## Configure the verified Windows build

The tested host had an RTX 3090 with 24 GB VRAM and 64 GB RAM. Use Python 3.11 or newer, Git and Docker Desktop. From a source checkout, install with `python -m pip install -e .`. Make the profile's sandbox image available before starting. The Python profile uses `python:3.12-slim`. The browser profile needs a local image with Node, Chromium and the project test tools.

1. Put the Windows Turbo server and its DLLs together in a dedicated directory. The [Windows Turbo release](https://github.com/ApatheticMioz/glimmer-turbo-win/releases/tag/v0.3.0) and the [model release](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-INT4-GGUF) are separate downloads. Check the license terms for each.
2. Put the target, draft model and vision projector in a second directory. The [file manifest](../agentic_build_v2/examples/glimmer-win.files.json) gives every required filename and SHA-256. Managed startup requires the exact tested files. If using a different build, operate it separately and supply an explicit project profile.
3. Include the matching CUDA 13 runtime DLLs in the server directory. The trial used CUDA Runtime 13.1.80 and cuBLAS 13.2.0.9. The downloaded v0.3.0 CPU DLL failed with an illegal instruction on the test PC. The measured deployment used an AVX2 rebuild of that DLL and retained the release CUDA kernels. Use `--release-cpu` for the original DLL on a compatible CPU, or omit that option for the tested AVX2 build. The two pins have distinct hashes.
4. Run the following from the checkout. Replace the two example directories. Omit `--seal2-from` if no existing Seal2 installation is available.

```powershell
python -m agentic_build_v2.glimmer configure --release-cpu --bin-dir C:\Models\Turbo\bin --weights-dir C:\Models\Glimmer --seal2-from state/general-lineup-pin.json
general-coding start --run runs/example --prompt-file brief.txt
```

Configuration writes a new, ignored `state/glimmer-lineup.json` beside the source packages. It copies only the Seal2 entry from the optional trusted local lineup. The old lineup stays intact. Use `--output` for a different location and pass that file as `--lineup-pin` when starting a build. For a non-editable installation, use an explicit writable output location. Never publish a local lineup or a run directory.

The [Python profile](../agentic_build_v2/examples/glimmer-python.config.json) and [browser profile](../agentic_build_v2/examples/glimmer-browser.config.json) use a 200,000-token context, up to 32,768 output tokens per response, xhigh reasoning, temperature 1, top-p 0.95 and top-k 64. The short role trials used a smaller 6,144-token ceiling. The [managed launcher](../agentic_build_v2/glimmer.py) enables flash attention, Q8 KV cache, a single slot and the image projector. It binds to loopback port 19876 with a temporary API key, verifies model identity and terminates its own child when the run closes. If no managed lineup exists, the profile expects an already running OpenAI-compatible server on that endpoint with `GLIMMER_API_KEY` supplied by the operator.

## Request independent review

```powershell
general-coding start --independent-review --run runs/second-opinion --prompt-file brief.txt
```

The managed lineup must include Seal2. Only the reviewer role moves to Seal2, including any gameplay assessment using that role. The arbiter, fixer and art roles stay on Glimmer. A subsequent fix and re-review can require more than one swap. This narrower option differs from the Balanced experiment, which moved the entire final phase to Seal2. Use the [older Python](../agentic_build_v2/examples/two-model-python.config.json) or [older browser](../agentic_build_v2/examples/two-model-browser.config.json) profile with the original pin to reproduce the earlier routing.

In Workbench set `build.general_coding.policy` to `agentic-build-v2`. Omit `workflow_config` for Glimmer Python, or point it to the Glimmer browser JSON. Set `lineup_pin` to the new pin path if needed and `independent_review` to true for a second model. An old pin without Glimmer needs an explicit legacy profile or a replacement pin. Existing approved jobs resume with their saved profiles.

## Reuse Glimmer for a sequence of jobs

Resident mode is opt-in. It keeps one server process open across separate CLI or Workbench jobs. It also reserves most of a 3090 while idle. Use this for a dedicated coding session with trusted, sequential jobs. Stop it before using any other GPU workload or managed lineup. The server can retain its prompt cache. Use managed jobs when clean process boundaries matter.

Set `GLIMMER_API_KEY` to the same fresh random secret of at least 32 characters in the server and client environments. Use a secret manager or inherited environment. Keep the key out of config files, prompts and command arguments. Start the foreground server in the first terminal and wait for readiness.

```powershell
python -m agentic_build_v2.glimmer serve
```

In the client terminal run jobs sequentially.

```powershell
general-coding start --resident --run runs/one --prompt-file one.txt
general-coding start --resident --run runs/two --prompt-file two.txt
```

For Workbench, use `resident_glimmer: true` in the General coding settings and omit `lineup_pin`. Do not combine resident mode with independent review. Press Ctrl+C in the server terminal to release the GPU. There is no automatic startup service or background idle timer.
