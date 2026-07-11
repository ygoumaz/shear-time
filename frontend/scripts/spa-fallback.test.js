/**
 * Integration test for SPA fallback routing.
 *
 * The Fly_Frontend_Deployment serves the CRA production build with
 * `serve -s build` (see frontend/Dockerfile). The `-s` flag puts `serve`
 * into single-page-application mode, which rewrites any unmatched path to
 * `/index.html` with a 200. That rewrite is what lets react-router-dom
 * client-side routes (e.g. `/appointments`) render without a routing error.
 *
 * This test stands up `serve -s <dir>` against a fixture build directory
 * (a stand-in for the CRA `build/` output) and confirms that `/`, a
 * client-side route, and a nonexistent path all return the built
 * index.html with HTTP 200 — the SPA fallback contract the Dockerfile
 * relies on.
 *
 * Run directly with Jest (bypassing react-scripts test's src-only default
 * testMatch/roots) via:
 *   npx jest --config scripts/jest.config.js spa-fallback
 * or the npm script:
 *   npm run test:scripts
 *
 * Feature: fly-io-migration, Requirement 4.3: SPA fallback routing returns
 * index.html for client-side routes
 */

const { spawn } = require('child_process');
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');

// Absolute path to serve's CLI entry, spawned with `node` directly so the
// test does not depend on shell resolution of the .bin/.cmd wrapper (which
// differs across platforms).
const SERVE_BIN = require.resolve('serve/build/main.js');

const PORT = 5055;
const BASE_URL = `http://localhost:${PORT}`;

// Recognizable fixture index.html standing in for the CRA build output.
const INDEX_HTML = [
  '<!DOCTYPE html>',
  '<html>',
  '<head><title>Coiffeuse</title></head>',
  '<body><div id="root"></div><script>window.__APP__=true</script></body>',
  '</html>',
  '',
].join('\n');

// A real static asset to confirm existing files are served directly and
// are NOT rewritten to index.html.
const STATIC_JS = 'console.log("real static asset");\n';

let tmpDir;
let serveProc;

/**
 * Minimal GET helper using Node's built-in `http` module instead of the
 * global `fetch`, since Jest's node test environment does not expose
 * `fetch` as a global even on Node versions that ship it built in.
 */
function get(url) {
  return new Promise((resolve, reject) => {
    const req = http.get(url, (res) => {
      const chunks = [];
      res.on('data', (chunk) => chunks.push(chunk));
      res.on('end', () => {
        resolve({
          status: res.statusCode,
          text: async () => Buffer.concat(chunks).toString('utf8'),
        });
      });
    });
    req.on('error', reject);
  });
}

/** Poll the server until it answers or the timeout elapses. */
async function waitForServer(url, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const res = await get(url);
      if (res.status < 500) {
        return;
      }
    } catch (err) {
      // Not up yet; keep polling.
    }
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  throw new Error(`serve did not become ready within ${timeoutMs}ms`);
}

beforeAll(async () => {
  tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'spa-fallback-'));
  fs.writeFileSync(path.join(tmpDir, 'index.html'), INDEX_HTML);
  fs.mkdirSync(path.join(tmpDir, 'static'));
  fs.writeFileSync(path.join(tmpDir, 'static', 'app.js'), STATIC_JS);

  serveProc = spawn(
    process.execPath,
    [SERVE_BIN, '-s', tmpDir, '-l', String(PORT)],
    { stdio: 'ignore' },
  );

  await waitForServer(BASE_URL, 20000);
}, 30000);

afterAll(() => {
  if (serveProc && !serveProc.killed) {
    serveProc.kill();
  }
  if (tmpDir) {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

// Feature: fly-io-migration, Requirement 4.3: SPA fallback routing returns index.html for client-side routes
describe('SPA fallback routing (serve -s)', () => {
  test('the root path `/` returns the built index.html with 200', async () => {
    const res = await get(`${BASE_URL}/`);
    expect(res.status).toBe(200);
    expect(await res.text()).toBe(INDEX_HTML);
  });

  test('a client-side route `/appointments` returns index.html with 200', async () => {
    const res = await get(`${BASE_URL}/appointments`);
    expect(res.status).toBe(200);
    expect(await res.text()).toBe(INDEX_HTML);
  });

  test('a nonexistent deep path returns index.html with 200 (SPA fallback)', async () => {
    const res = await get(`${BASE_URL}/this/does/not/exist`);
    expect(res.status).toBe(200);
    expect(await res.text()).toBe(INDEX_HTML);
  });

  test('a real static asset is served directly and NOT rewritten to index.html', async () => {
    const res = await get(`${BASE_URL}/static/app.js`);
    expect(res.status).toBe(200);
    const body = await res.text();
    expect(body).toBe(STATIC_JS);
    expect(body).not.toBe(INDEX_HTML);
  });
});
