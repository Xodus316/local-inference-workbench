# Agentic Build v2 (Option B Prototype)

A contract-first, two-model local coding workflow designed to fix the core latency, test-qualification, and fragmentation issues observed in the v1 `agentic_build/` engine.

## What Changed vs. `agentic_build/`

| Area | v1 (`agentic_build/`) | v2 (`agentic_build_v2/`) |
| --- | --- | --- |
| **Model schedule** | 4–5 models ping-ponging across 7+ steps on one GPU | **3-phase residency lineup:** Phase 1 `hyperqwen` → Phase 2 `hyperinkling` → Phase 3 `seal2` (**2 GPU swaps total**, including Phase 3 review fixes!) |
| **Interface contract** | Prose `SPEC.md` only; implementer & tester interpret signatures/DOM separately | **Contract-first:** Planner emits `SPEC.md` + **executable contract stubs** (`NotImplementedError` / `data-testid` HTML) compiled before testing |
| **Independent tests** | Runs *after* implementation with read access to app source; red check accepts syntax/import crashes | Runs **before** implementation against `contract_commit` stubs (true black-box); **strict AST + red check** rejects `SyntaxError`/`NameError`/`_FailedTest` |
| **Execution primitives** | OpenCode spawned for every step + `CompactionWatch` + regex JSON extraction | **Direct HTTP structured JSON Schema** for verdicts/tests + **thin host-controlled tool loop** (`tool_loop.py`) with immediate tool-time scope enforcement |
| **Repair safety** | Commits regressions without rollback; `diagnose` only fires on byte-identical git tree | **Automatic rollback to `best_commit`** on regression + **failing-set diagnosis** whenever exact failing test IDs repeat |
| **Plan check** | Fresh session can promote prior `minor` to `blocker` and abort with zero code | **Blocker ratchet:** revision checks cannot escalate locked `minor` issues or invent unrelated blockers |
| **Planner web docs** | Optional Exa lookup wired in General v1 only | **Host-owned `planner_research`** (Exa by default, or Ollama/Brave) runs once in Phase 1 while Model A is warm; cached across revisions & resumes |
| **Task sizing** | Same full waterfall for 15-line bugfixes and full apps | **Tier router:** `localized` (repro test → patch → verify), `standard`, and `interactive` |
| **Extensibility** | ~1,365-line `workflow.py` mixing game/Blender/browser branches in an untyped dict | Typed Pydantic `WorkflowState` + pluggable `DomainPlugin` (`PythonPlugin`, `BrowserAppPlugin`) |

## Quick Start

```powershell
# Run offline verification suite (no GPU needed)
python -m unittest discover -s tests -p "test_agentic_build_v2*.py" -v

# Run against local OpenAI-compatible servers (vLLM / Seppia / llama.cpp / Ollama /v1)
python -m agentic_build_v2 start --config agentic_build_v2/examples/two-model-python.config.json --run runs/demo --prompt "Build a CLI word frequency counter..."

# Localized bug fix on an existing repository (auto-routes to `localized` tier)
python -m agentic_build_v2 start --config agentic_build_v2/examples/two-model-python.config.json --run runs/bugfix --seed-dir path/to/repo --prompt "Fix off-by-one in merge_ranges"
```

## Wiring Your Existing GPU Arbiter / General Lineup

Pass `--lineup-pin state/general-lineup-pin.json` (or set `"general_lineup_pin"` in your config JSON) to use `GeneralLineupLease` ([lineup_lease.py](lineup_lease.py)), which reuses your pinned `hyperqwen`, `hyperinkling`, and `seal2` hardware owners from `examples/hyperqwen/general_lineup.py` with exact-owner stop, transport drain, and manifest verification before every GPU swap.
