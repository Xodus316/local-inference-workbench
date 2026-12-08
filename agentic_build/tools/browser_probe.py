"""Public, application-independent fixture for model-authored browser assertions."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
from threading import Thread


def check_browser(body):
    script = """
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
(async () => {
  const browser = await chromium.launch({headless: true, args: ['--no-sandbox']});
  try {
    const page = await browser.newPage({viewport: {width: 1280, height: 900}});
    await page.clock.install({time: new Date('2025-01-01T00:00:00Z')});
    await page.clock.pauseAt(new Date('2025-01-01T00:00:01Z'));
    await page.goto(process.argv[1]);
    page.setDefaultTimeout(2000);
""" + body + """
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    handler = partial(SimpleHTTPRequestHandler, directory=str(Path.cwd() / "web"))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = subprocess.run(["node", "-e", script, f"http://127.0.0.1:{server.server_port}/"],
                                    text=True, capture_output=True, timeout=180)
            if result.returncode:
                raise AssertionError(result.stderr[-2500:])
        finally:
            server.shutdown()
            thread.join()
