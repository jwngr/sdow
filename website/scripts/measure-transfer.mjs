// Run from website/ after npm ci, npx playwright install chromium, and npm run build:
//   node scripts/measure-transfer.mjs
// Outputs [initial JS, additional first-search JS, initial page] in bytes.
// These are encoded response body sizes, excluding HTTP headers, on a fresh
// Chromium page at 1440x900 and device pixel ratio 1. The local server gzips
// text assets individually and serves other files unchanged. Initial loading
// ends at network idle; the search ends after results render and network idle.
// The fixed search uses a stubbed API response. External requests (including
// analytics), search API responses and production CDN behavior are excluded.
// Initial page bytes include the local images and fonts the browser loads.
// This is a repeatable build comparison, not observed production transfer.
import {readFile} from 'node:fs/promises';
import {createServer} from 'node:http';
import {extname, resolve, sep} from 'node:path';
import {gzipSync} from 'node:zlib';

import {chromium} from 'playwright';

const root = resolve('dist');
const types = {
  '.html': 'text/html',
  '.js': 'text/javascript',
  '.css': 'text/css',
  '.json': 'application/json',
  '.webp': 'image/webp',
  '.png': 'image/png',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon',
};
const server = createServer(async (request, response) => {
  try {
    const pathname = new URL(request.url, 'http://localhost').pathname;
    const file = resolve(root, '.' + (pathname === '/' ? '/index.html' : pathname));
    if (!file.startsWith(root + sep)) throw new Error('Invalid path');
    const type = types[extname(file)] || 'application/octet-stream';
    let body = await readFile(file);
    const compress = /^(text\/|application\/json|image\/svg\+xml)/.test(type);
    if (compress) body = gzipSync(body);
    response.writeHead(200, {
      'Content-Type': type,
      'Content-Length': body.length,
      'Cache-Control': 'no-store',
      ...(compress ? {'Content-Encoding': 'gzip'} : {}),
    });
    response.end(body);
  } catch {
    response.writeHead(404).end();
  }
});
await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
let browser;
try {
  const origin = `http://127.0.0.1:${server.address().port}`;
  browser = await chromium.launch({headless: true});
  const page = await browser.newPage({
    viewport: {width: 1440, height: 900},
    deviceScaleFactor: 1,
    serviceWorkers: 'block',
  });
  const requests = [];
  const failures = [];
  page.on('response', (response) => {
    if (response.url().startsWith(origin + '/')) requests.push(response);
  });
  page.on('requestfailed', (request) => {
    if (request.url().startsWith(origin + '/')) failures.push(request.url());
  });
  await page.route('**/paths', (route) =>
    route.fulfill({
      json: {
        paths: [[1, 2]],
        pages: {
          1: {title: 'Earth', url: 'https://example.org/1'},
          2: {title: 'Moon', url: 'https://example.org/2'},
        },
        sourcePageTitle: 'Earth',
        targetPageTitle: 'Moon',
        isSourceRedirected: false,
        isTargetRedirected: false,
      },
    })
  );
  await page.route('**/details', (route) => route.fulfill({json: {pages: {}}}));
  await page.route('**/*', (route) =>
    new URL(route.request().url()).origin === origin ||
    ['/paths', '/details'].includes(new URL(route.request().url()).pathname)
      ? route.fallback()
      : route.abort()
  );
  await page.goto(origin, {waitUntil: 'networkidle'});
  await page.getByRole('button', {name: 'Go!'}).waitFor();
  const initial = requests.length;
  const fields = page.getByRole('combobox');
  await fields.first().fill('Earth');
  await fields.last().fill('Moon');
  await page.getByRole('button', {name: 'Go!'}).click();
  await page.getByText('Individual paths', {exact: true}).waitFor();
  await page.waitForLoadState('networkidle');
  if (failures.length) throw new Error(`Local requests failed: ${failures.join(', ')}`);
  async function sizes(responses) {
    let total = 0,
      js = 0;
    for (const response of responses) {
      if (!response.ok())
        throw new Error(`Unexpected response ${response.status()}: ${response.url()}`);
      const size = (await response.request().sizes()).responseBodySize;
      total += size;
      if (response.request().resourceType() === 'script') js += size;
    }
    return {total, js};
  }
  const first = await sizes(requests.slice(0, initial));
  const search = await sizes(requests.slice(initial));
  if (!first.js || !first.total) throw new Error('Initial resources were not measured');
  console.log(JSON.stringify([first.js, search.js, first.total]));
} finally {
  await browser?.close();
  await new Promise((resolve) => server.close(resolve));
}
