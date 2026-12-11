"""Clean Domain Plugin abstraction so workflow engine stays small and stack-agnostic."""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Protocol

from .schemas import PlanAndContract, WorkflowState


class DomainPlugin(Protocol):
    name: str

    def install_harness(self, workspace: Path) -> list[str]:
        """Install frozen, versioned host helper files into .agentic/tools/."""
        ...

    def planner_guidance(self) -> str: ...

    def tester_guidance(self, acceptance_dir: str) -> str: ...

    def builder_guidance(self) -> str: ...

    def validate_contract(self, workspace: Path, plan: PlanAndContract) -> list[str]:
        """Validate that executable contract stubs compile / are well-formed before testing."""
        ...

    def after_implement(self, run: Any, state: WorkflowState) -> None:
        """Optional domain hook (e.g., post-implementation browser capture or visual polish)."""
        ...

    def final_checks(self, run: Any, state: WorkflowState) -> dict[str, dict[str, Any]]:
        """Optional extra final gates reported alongside build/dev/acceptance/lint."""
        ...

    def tester_mask_paths(self, workspace: Path) -> list[str]:
        """Workspace paths hidden from the tester's sandbox so tests stay black-box."""
        ...


SHARED_BROWSER_HARNESS = '''"""Frozen shared browser test harness (HTTP static server + Playwright helper).

Imported by both developer and independent acceptance tests so models never reinvent
server lifecycle, port binding, or Playwright clock setup from scratch.
"""
from __future__ import annotations

import atexit
import functools
import http.server
import json
import os
import socketserver
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


class _ReusableServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


@contextmanager
def static_server(directory: str | Path):
    """Serve `directory` on an ephemeral 127.0.0.1 port and shut down cleanly."""
    handler = functools.partial(_QuietHandler, directory=str(directory))
    server = _ReusableServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    closed = False

    def _cleanup() -> None:
        nonlocal closed
        if closed:
            return
        closed = True
        try:
            if not sys.is_finalizing() and thread.is_alive():
                server.shutdown()
        except Exception:
            pass
        try:
            server.server_close()
        except Exception:
            pass
        if not sys.is_finalizing():
            thread.join(timeout=2)

    atexit.register(_cleanup)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        try:
            atexit.unregister(_cleanup)
        except Exception:
            pass
        _cleanup()


def run_playwright_script(
    url: str,
    script_body: str,
    *,
    viewport: tuple[int, int] = (960, 760),
    install_clock: bool = True,
    seed: int | None = None,
    timeout: int = 45,
) -> dict:
    """Run a Playwright assertion snippet against `url` with optional deterministic clock & PRNG."""
    w, h = viewport
    seed_js = ""
    if seed is not None:
        seed_js = (
            f"await page.addInitScript((s) => {{"
            f"  let a = s >>> 0;"
            f"  Math.random = () => {{ a |= 0; a = (a + 0x6D2B79F5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a);"
            f"  t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }};"
            f"}}, {int(seed)});"
        )
    clock_js = "await page.clock.install();" if install_clock else ""
    wrapper = f"""
const assert = require('node:assert/strict');
const {{ chromium }} = require('playwright');
(async () => {{
  const browser = await chromium.launch({{
    headless: true,
    args: ['--no-sandbox', '--disable-dev-shm-usage']
  }});
  const context = await browser.newContext({{ viewport: {{ width: {w}, height: {h} }} }});
  const page = await context.newPage();
  page.setDefaultTimeout(3000);
  page.setDefaultNavigationTimeout(12000);
  const pageErrors = [];
  page.on('pageerror', (err) => pageErrors.push(String(err && err.stack ? err.stack : err)));
  try {{
    {seed_js}
    {clock_js}
    await page.goto({json.dumps(url)}, {{ waitUntil: 'load' }});
    const result = await (async (page, context, browser, assert) => {{
      {script_body}
    }})(page, context, browser, assert);
    if (pageErrors.length) {{
      throw new Error('Uncaught browser pageerror(s): ' + pageErrors.join(' | '));
    }}
    console.log(JSON.stringify({{ ok: true, result: result ?? null }}));
  }} catch (err) {{
    console.error(err && err.stack ? err.stack : String(err));
    process.exitCode = 1;
  }} finally {{
    await browser.close();
  }}
}})();
"""
    env = {**os.environ}
    done = subprocess.run(["node", "-e", wrapper], capture_output=True, text=True, timeout=timeout, env=env)
    if done.returncode != 0:
        raise AssertionError(f"Playwright check failed (exit {done.returncode}):\\n{done.stderr}\\n{done.stdout}")
    lines = [line for line in done.stdout.splitlines() if line.strip()]
    return json.loads(lines[-1]) if lines else {"ok": True, "result": None}
'''


class PythonPlugin:
    name = "python"

    def install_harness(self, workspace: Path) -> list[str]:
        src = Path(__file__).resolve().parents[1] / "agentic_build" / "tools" / "junit_unittest.py"
        target = workspace / ".agentic" / "tools" / "junit_unittest.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        if src.is_file():
            target.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
            return [".agentic/tools/junit_unittest.py"]
        return []

    def planner_guidance(self) -> str:
        return (
            "Emit ONLY minimal executable Python stub files in `contract_files` (e.g. under `src/`): define every public "
            "module, class, function signature, CLI entrypoint, and type annotation, with method bodies raising "
            "`NotImplementedError`. Keep stubs concise (interface skeletons only, no full implementation logic, and NEVER "
            "include files under `tests/` in `contract_files`). Independent tests will run against these exact stubs first."
        )

    def tester_guidance(self, acceptance_dir: str) -> str:
        return (
            f"Write Python `unittest.TestCase` files under `{acceptance_dir}/` named `test_*.py`. "
            "Import from the public contract stubs in `src/` or invoke the documented CLI entrypoint. "
            "Include each criterion ID (`AC-1`, ...) in the corresponding `test_*` method name or docstring. "
            "Tests must fail cleanly with `NotImplementedError` or `AssertionError` against the stubs (never SyntaxError/NameError)."
        )

    def builder_guidance(self) -> str:
        return (
            "Write concise Python `unittest.TestCase` developer tests under `tests/dev/test_*.py` matching the "
            "configured `dev_tests` command. Do NOT attempt network package installs inside an offline sandbox."
        )

    def validate_contract(self, workspace: Path, plan: PlanAndContract) -> list[str]:
        problems: list[str] = []
        for entry in plan.contract_files:
            if not entry.path.endswith(".py"):
                continue
            try:
                tree = ast.parse(entry.content, filename=entry.path)
                compile(tree, entry.path, "exec")
            except SyntaxError as err:
                problems.append(f"Contract stub {entry.path}:{err.lineno} has invalid syntax: {err.msg}")
        return problems

    def after_implement(self, run: Any, state: WorkflowState) -> None:
        return None

    def final_checks(self, run: Any, state: WorkflowState) -> dict[str, dict[str, Any]]:
        return {}

    def tester_mask_paths(self, workspace: Path) -> list[str]:
        return []


class BrowserAppPlugin(PythonPlugin):
    """Browser / interactive web app plugin with a frozen shared Playwright helper."""
    name = "browser"

    def install_harness(self, workspace: Path) -> list[str]:
        installed = super().install_harness(workspace)
        helper = workspace / ".agentic" / "tools" / "browser_harness.py"
        helper.parent.mkdir(parents=True, exist_ok=True)
        helper.write_text(SHARED_BROWSER_HARNESS, encoding="utf-8")
        installed.append(".agentic/tools/browser_harness.py")
        return installed

    def planner_guidance(self) -> str:
        return (
            "Emit ONLY lightweight HTML/JS interface contract stubs under `web/` in `contract_files` (for example a "
            "`web/index.html` skeleton of ~30-60 lines declaring the required `#id`, `role`, `aria-label`, and button/HUD "
            "containers, plus a 1-line placeholder `web/app.js` comment). NEVER write full game logic, full CSS, or any "
            "files under `tests/` in `contract_files` — the Tester writes `tests/acceptance/` next and the Builder "
            "implements `web/` and `tests/dev/` in Phase 2. "
            "However, make the specification itself (`goal`, `public_interface`, `acceptance_criteria`) THOROUGH and "
            "unambiguous for interactive games: group related requirements cleanly into **10-16 cohesive acceptance criteria** "
            "(never inflate into 25-35 tiny fragmented ACs — e.g. combine initial ship stats into 1 AC, 4-arc directional "
            "shields + shield absorption + regen into 1-2 ACs, weapon arcs + target-lock gating + auto-fire + cooldowns into 1-2 ACs, "
            "working in-combat effects for EVERY requested subsystem into 1-2 ACs, and destruction + visual explosion + victory/defeat + restart "
            "into 1-2 ACs). "
            "PACING & TACTICAL AUTHENTICITY (for real-time tactical/strategy/starship games): "
            "Design deliberate, authentic combat pacing — NOT a 5-second twitch arcade brawl! "
            "Give heavy capital ships stately speed, momentum, and turn inertia (matching their canonical/requested role vs faster, "
            "more agile cruisers/fighters), require **100% directional shield absorption per quadrant until that facing reaches 0** "
            "(only overflow damage after a shield facing collapses should hit hull and subsystems — NEVER invent arbitrary shield bleed-through "
            "while shields are up unless the user explicitly asked for it), require explicit target lock before player auto-fire engages "
            "(never fire automatically at an untargeted enemy on frame 1), and tune weapon DPS, cooldowns, shield pools, and hull integrity "
            "so an active duel lasts roughly **45-120 seconds** with clear time to maneuver, rotate fresh shield arcs, manage subsystems, "
            "and execute tactical orders. "
            "ASSET PIPELINE: Never write 'No 3D model files', 'No <img> elements', 'No image files loaded', or 'pure procedural 2D only' "
            "in non-goals or acceptance criteria for visual games — 'No network calls at runtime' means ZERO external cross-origin internet/CDN "
            "requests, while local same-origin PNG sprite sheets under `web/assets/` MUST always be allowed! "
            "Phase 2 builds a clean runnable Canvas 2D baseline, and Phase 4 upgrades visual subjects declared in `art_subjects` "
            "to pre-rendered 3D isometric sprite sheets/assets rendered offline in Blender and wired via `game-art.json`. "
            "NEVER write brittle canvas pixel-bounding-box, ship hull color-scanning (e.g. 'scan canvas for red/blue hull pixels'), "
            "or aspect-ratio assertions (e.g. `width/height > 4:1`) in acceptance criteria — ALWAYS expose a clean public "
            "`worldToScreen(x, y)` (or entity screen `{x, y}`) helper on the game state object so click tests target exact screen "
            "coordinates without guessing pixel colors! Visual craft, silhouettes, and styling are verified by multimodal screenshot "
            "review in Phase 4, whereas acceptance criteria verify mechanics, inputs, state invariants, HUD/DOM contracts, "
            "non-blank rendering, combat, subsystems, and win/loss/destruction. Keep ACs cleanly deterministic under Playwright's "
            "virtual clock (avoid flaky multi-click sub-pixel replay determinism or wall-clock-frequency DOM probes)."
        )

    def tester_guidance(self, acceptance_dir: str) -> str:
        return (
            f"Write Python `unittest.TestCase` files under `{acceptance_dir}/` named `test_*.py`. "
            "The sandbox is offline with Python 3, Node, Chromium, and Playwright pre-installed (`NODE_PATH=/opt/browser/node_modules`). "
            "Import `static_server` and `run_playwright_script` from `.agentic/tools/browser_harness.py` "
            "(add `.agentic/tools` to `sys.path`). Always use `with static_server('web') as url:` inside each test "
            "(never hold a module-global server open across exit). "
            "`run_playwright_script(url, js_body, viewport=(1280, 720), install_clock=True, seed=42)` ALREADY wraps `js_body` "
            "inside `async (page, context, browser, assert) => { ... }` and navigates to `url` with `page.clock.install()` active — "
            "pass PLAIN async JS statements as `js_body` (NEVER wrap `js_body` in `async (page) => { ... }`, or the function will "
            "never execute!). `js_body` executes in **Node.js**, NOT inside the page: NEVER touch `document` or `window` directly "
            "outside `await page.evaluate(() => { ... })`! Advance ticks with `await page.clock.runFor(150)`. "
            "`run_playwright_script(...)` returns a Python dict `{\"ok\": True, \"result\": <js return value>}` — ALWAYS read "
            "returned JS data from `resp[\"result\"]` (NEVER `resp[\"field\"]` directly!), or better yet put assertions inside `js_body` using `assert.ok(...)` / `assert.strictEqual(...)`. "
            "Use raw triple-quoted Python strings (`r'''...'''`) for JS (avoid nested Python f-strings inside JS blocks "
            "that cause quote/brace syntax errors — pass dynamic values via `page.evaluate((args) => ..., args)` or plain "
            "`.replace(...)`), keep each test file compact and readable, always parenthesize `(await fn()).length`, "
            "use `{ name: '...', exact: true }` for button roles, and ALWAYS run `python3 -m py_compile tests/acceptance/*.py` "
            "and a quick `junit_unittest.py` check before calling `finish`. "
            "Target ONLY the `#id`, `role`, `data-*`, and public state contracts declared in `SPEC.md` and the contract stubs. "
            "NEVER forbid local same-origin image/sprite loads (`<img>`, `new Image()`, `web/assets/*.png`) — if checking offline "
            "isolation, assert only zero EXTERNAL cross-origin requests (`!req.url().startsWith(url)`), because Phase 4 legitimately "
            "adds local Blender 3D PNG sprite sheets under `web/assets/`. "
            "NEVER write brittle full-canvas pixel-bounding-box, ship aspect-ratio, or canvas red/blue pixel-color scanning heuristics "
            "(to click a ship or entity, use the public `worldToScreen(x, y)` / screen coordinates declared in `SPEC.md` — starfields, "
            "nebulae, planets, or upgraded canonical 3D ship sprites will legitimately change canvas pixel colors!); test mechanics, "
            "inputs, combat, subsystems, HUD updates, non-blank rendering, and ship destruction/game-over cleanly."
        )

    def builder_guidance(self) -> str:
        return (
            "The sandbox runs OFFLINE (`--network=none`) with Python 3, Node, Chromium, and Playwright already installed "
            "(`NODE_PATH=/opt/browser/node_modules`) — NEVER run `npm install`, `pip install`, or `npx playwright install`. "
            "Write concise Python `unittest.TestCase` developer tests under `tests/dev/test_*.py` importing "
            "`static_server` and `run_playwright_script` from `.agentic/tools/browser_harness.py` (add `.agentic/tools` to `sys.path`; "
            "pass `seed=42` for deterministic tests), "
            "and verify them with the configured `build` and `dev_tests` commands before calling `finish`."
        )

    def after_implement(self, run: Any, state: WorkflowState) -> None:
        # Record actual implemented HTML entry points post-implementation (never guessed during planning).
        html_files = sorted(
            p.relative_to(run.workspace.path).as_posix()
            for p in run.workspace.path.rglob("*.html")
            if ".agentic" not in p.parts and ".git" not in p.parts
        )
        state.plugin_state["discovered_html_entries"] = html_files
        run.event("plugin_after_implement", {"plugin": self.name, "html_entries": html_files})

    def tester_mask_paths(self, workspace: Path) -> list[str]:
        return ["web"] if (workspace / "web").is_dir() else []


def get_plugin(name: str) -> DomainPlugin:
    if name == "python":
        return PythonPlugin()
    if name == "browser":
        return BrowserAppPlugin()
    raise ValueError(f"Unknown domain plugin: {name!r}")
