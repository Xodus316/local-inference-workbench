// Replays public inputs in a fixed Chromium viewport and clock. No game code runs in Node.
const fs = require('node:fs');
const path = require('node:path');
const {createHash} = require('node:crypto');
const { chromium } = require('playwright');

async function main() {
  const request = JSON.parse(fs.readFileSync('.agentic/in/replay.json', 'utf8'));
  const browser = await chromium.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 },
      deviceScaleFactor: 1, serviceWorkers: 'block' });
    let scriptError;
    page.on('pageerror', error => { scriptError ??= error; });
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
    const resources = new Map();
    function content(file) {
      const name = path.relative(project, file).split(path.sep).join('/');
      const digest = request.artOverrides?.[name];
      if (digest && !/^[a-f0-9]{64}$/.test(digest)) throw Error('Invalid comparison digest');
      const body = fs.readFileSync(digest ? path.join('.agentic/in/art-override', digest) : file);
      if (!request.measure) {
        const sha = createHash('sha256').update(body).digest('hex');
        if (digest && digest !== sha) throw Error('Comparison asset changed');
        resources.set(name, {sha256:sha, drawn:false});
      }
      return body;
    }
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
      const body = content(file);
      return route.fulfill({ body, contentType: types[path.extname(file).toLowerCase()] ||
        ({'.png':'image/png','.jpg':'image/jpeg','.jpeg':'image/jpeg','.webp':'image/webp','.gif':'image/gif','.avif':'image/avif'})[path.extname(file).toLowerCase()] || 'application/octet-stream' });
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
      const sample = await pacing;
      if (scriptError) throw scriptError;
      fs.writeFileSync('.agentic/out/pacing.json', JSON.stringify(sample));
      return;
    }
    await page.route(startUrl, route => route.fulfill({contentType: 'text/html', body: '<!doctype html>'}), {times: 1});
    // A visibility probe repeats the same inputs while suppressing one asset's drawing.
    // Keep the original load and dimensions so layout and game state do not change.
    const omitted = request.omitImage ? origin + '/' + path.relative(root, path.resolve(request.omitImage))
      .split(path.sep).map(encodeURIComponent).join('/') : null;
    await page.addInitScript(omitted => {
      const used = new Set();
      window.__gameReviewDrawn = used;
      const draw = CanvasRenderingContext2D.prototype.drawImage;
      CanvasRenderingContext2D.prototype.drawImage = function(source,...args) {
        if (source instanceof HTMLImageElement) {
          const url = source.currentSrc || source.src;
          if (omitted && url && new URL(url).pathname === new URL(omitted).pathname) return;
          used.add(url);
        }
        return draw.call(this,source,...args);
      };
    }, omitted);
    await page.goto(startUrl);
    await page.clock.install({ time: new Date('2025-01-01T00:00:00Z') });
    await page.clock.pauseAt(new Date('2025-01-01T00:00:01Z'));
    await page.setContent(content(entry).toString('utf8'), {waitUntil: 'load'});
    let index = 0;
    const drawn = new Set();
    const regions = {};
    async function snapshot(name) {
      if (omitted) {
        await page.evaluate(url => {
          for (const image of document.images) {
            if (image.currentSrc && new URL(image.currentSrc).pathname === new URL(url).pathname) {
              image.style.setProperty('opacity', '0', 'important');
            }
          }
        }, omitted);
        await page.screenshot({path: '.agentic/out/probe-' + name});
        return;
      }
      if (request.sceneRegions) {
        regions[name] = await page.evaluate(() => {
          const ui = 'aside,nav,header,footer,[role=complementary],[role=navigation],[data-scene-ui]';
          function rect(el) {
            const r = el.getBoundingClientRect();
            return [Math.max(0, Math.ceil(r.left)), Math.max(0, Math.ceil(r.top)),
              Math.min(innerWidth, Math.floor(r.right)), Math.min(innerHeight, Math.floor(r.bottom))];
          }
          const area = ([x,y,r,b]) => Math.max(0,r-x) * Math.max(0,b-y);
          const visible = el => el.checkVisibility({opacityProperty:true, visibilityProperty:true});
          // Prefer the playfield, never the page or a separate canvas used as a minimap.
          const candidates = selector => Array.from(document.querySelectorAll(selector))
            .filter(el => visible(el) && !el.closest(ui) && area(rect(el)))
            .sort((a,b) => area(rect(b)) - area(rect(a)));
          const root = candidates('[data-scene-root]')[0] || candidates('canvas')[0];
          if (!root) return null;
          const exclude = Array.from(document.querySelectorAll(ui + ',img'))
            .filter(el => visible(el) && (!el.matches('img') || !root.contains(el)))
            .map(rect).filter(box => area(box));
          return {box:rect(root), exclude};
        });
      }
      await page.screenshot({path: '.agentic/out/' + name});
      const images = await page.evaluate(() => [...window.__gameReviewDrawn,
        ...Array.from(document.images).filter(img => img.naturalWidth && img.checkVisibility() &&
          img.getBoundingClientRect().width > 0).map(img => img.currentSrc)]);
      for (const url of images) drawn.add(url);
    }
    await performInputs(page, request.shots, ms => page.clock.runFor(ms), async () => {
      await snapshot('frame-' + (++index) + '.png');
    });
    for (let n = 1; n <= 6; n++) {
      await page.clock.runFor(150);
      await snapshot('motion-' + n + '.png');
    }
    if (scriptError) throw scriptError;
    if (omitted) return;
    if (request.sceneRegions) fs.writeFileSync('.agentic/out/scene-regions.json', JSON.stringify(regions));
    for (const value of drawn) {
      if (!value || !value.startsWith(origin + '/')) continue;
      const file = path.join(root, decodeURIComponent(new URL(value).pathname));
      const item = resources.get(path.relative(project,file).split(path.sep).join('/'));
      if (item) item.drawn = true;
    }
    fs.writeFileSync('.agentic/out/art-usage.json',JSON.stringify(Object.fromEntries(resources)));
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
