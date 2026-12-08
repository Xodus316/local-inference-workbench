// Replays public inputs in a fixed Chromium viewport and clock. No game code runs in Node.
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

async function main() {
  const request = JSON.parse(fs.readFileSync('.agentic/in/replay.json', 'utf8'));
  const browser = await chromium.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 },
      deviceScaleFactor: 1, serviceWorkers: 'block' });
    page.setDefaultTimeout(5000);
    if (request.mockup) {
      await page.route(/^https?:/, route => route.abort());
      await page.setContent('<style>*{margin:0}img{width:100vw;height:100vh;object-fit:contain}</style><img>');
      await page.locator('img').evaluate(async (img, svg) => {
        img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
        await img.decode();
      }, request.mockup);
      await page.screenshot({ path: '.agentic/out/plan.png' });
      return;
    }
    if (!fs.existsSync(request.entry)) throw Error('Replay input failed: missing entry ' + request.entry);
    const entry = fs.realpathSync(request.entry);
    const project = fs.realpathSync('.');
    if (!entry.startsWith(project + path.sep)) throw Error('Entry outside project');
    const root = path.dirname(entry);
    const origin = 'http://game.test';
    // Serve static assets from the actual entry directory, including ES modules, without an external server.
    const types = {'.html':'text/html', '.htm':'text/html', '.js':'text/javascript', '.mjs':'text/javascript',
      '.css':'text/css', '.svg':'image/svg+xml', '.json':'application/json', '.wasm':'application/wasm'};
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin) return route.abort();
      let file;
      try {
        file = fs.realpathSync(path.join(root, decodeURIComponent(url.pathname)));
        if (!file.startsWith(root + path.sep) || !fs.statSync(file).isFile() ||
            path.relative(root, file).split(path.sep).some(s => s.startsWith('.'))) return route.abort();
      } catch { return route.fulfill({ status: 404, body: '' }); }
      return route.fulfill({ path: file, contentType: types[path.extname(file).toLowerCase()] });
    });
    await page.addInitScript(() => {
      let seed = 1729;
      Math.random = () => ((seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 4294967296);
    });
    // Install the clock in the final document's realm before any application script runs.
    // Installing it across a navigation can admit an extra animation frame during startup.
    const startUrl = origin + '/' + encodeURIComponent(path.basename(entry));
    if (request.measure) {
      await page.goto(startUrl);
      // Measure delivered browser frames in real time. The deterministic screenshot clock cannot measure FPS.
      const pacing = page.evaluate(() => new Promise(resolve => {
        const intervals = [];
        let first, last;
        function frame(now) {
          if (first === undefined) first = now;
          if (last !== undefined) intervals.push(now - last);
          last = now;
          if (now - first < 4000 || !window.__captureInputsFinished) return requestAnimationFrame(frame);
          intervals.sort((a,b) => a - b);
          resolve({fps: intervals.length * 1000 / (now - first), frames: intervals.length,
            elapsed_ms: now - first, p95_frame_ms: intervals[Math.floor(intervals.length * 0.95)]});
        }
        requestAnimationFrame(frame);
      }));
      await performInputs(page, request.shots, ms => page.waitForTimeout(ms));
      await page.evaluate(() => { window.__captureInputsFinished = true; });
      fs.writeFileSync('.agentic/out/pacing.json', JSON.stringify(await pacing));
      return;
    }
    await page.route(startUrl, route => route.fulfill({contentType: 'text/html', body: '<!doctype html>'}), {times: 1});
    await page.goto(startUrl);
    await page.clock.install({ time: new Date('2025-01-01T00:00:00Z') });
    await page.clock.pauseAt(new Date('2025-01-01T00:00:01Z'));
    await page.setContent(fs.readFileSync(entry, 'utf8'), {waitUntil: 'load'});
    let index = 0;
    await performInputs(page, request.shots, ms => page.clock.runFor(ms), async () => {
      await page.screenshot({ path: '.agentic/out/frame-' + (++index) + '.png' });
    });
    for (let n = 1; n <= 6; n++) {
      await page.clock.runFor(150);
      await page.screenshot({ path: '.agentic/out/motion-' + n + '.png' });
    }
  } finally { await browser.close(); }
}

async function performInputs(page, shots, wait, afterShot) {
    for (const shot of shots) {
      for (const a of shot.actions) {
        if (a.kind === 'wait') await wait(a.ms);
        else if (a.kind === 'key' || a.kind === 'click') {
          try {
            if (a.kind === 'key') await page.keyboard.press(a.value);
            else await page.locator(a.value).click({ force: true });
          } catch (error) {
            throw Error('Replay input failed: ' + shot.label + ' / ' + a.value + ': ' + error.message.slice(0, 400));
          }
        }
        else await page.mouse.click(a.x, a.y, {button: a.kind});
      }
      if (afterShot) await afterShot();
    }
}
main().catch(error => { console.error(error.message); process.exitCode = 1; });
