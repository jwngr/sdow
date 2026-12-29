// Run after npm run build and installing Playwright Chromium.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {createServer} from 'node:http';
import {extname, resolve, sep} from 'node:path';
import {chromium} from 'playwright';

const root = resolve('dist');
const types = {'.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css'};
const server = createServer(async (req, res) => {
  try {
    const path = new URL(req.url, 'http://localhost').pathname;
    const file = resolve(root, '.' + (path === '/' ? '/index.html' : path));
    if (!file.startsWith(root + sep)) throw new Error('Invalid path');
    res.writeHead(200, {'Content-Type': types[extname(file)] || 'application/octet-stream'});
    res.end(await readFile(file));
  } catch {
    res.writeHead(404).end();
  }
});
await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const origin = `http://127.0.0.1:${server.address().port}`;
const browser = await chromium.launch({headless: true});
const success = {
  paths: [[1, 2, 3]],
  pages: {
    1: {title: 'Earth', url: 'https://example.org/1'},
    2: {title: 'Moon', url: 'https://example.org/2'},
    3: {title: 'Sun', url: 'https://example.org/3'},
  },
  sourcePageTitle: 'Earth', targetPageTitle: 'Sun',
  isSourceRedirected: false, isTargetRedirected: false, datasetDate: '2026-12-01',
};

async function runCase(response, expected) {
  const page = await browser.newPage({serviceWorkers: 'block'});
  let receive;
  let count = 0;
  const received = new Promise((resolve) => { receive = resolve; });
  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    if (url.origin === 'https://www.sixdegreesofwikipedia.com') {
      const response = await route.fetch({url: origin + url.pathname + url.search});
      return route.fulfill({response});
    }
    if (url.origin === 'https://runbeacon.dev' && url.pathname === '/api/v1/events') {
      count++;
      const selector = expected?.outcome === 'error' ? 'p[class*="errorMessage"]' : expected?.outcome === 'no_path' ? 'text=No path' : 'text=Individual paths';
      assert.equal(await page.locator(selector).first().isVisible(), true, 'Result must render before reporting');
      receive(route.request().postDataJSON());
      return route.fulfill({json: {results: [{status: 'accepted'}]}, headers: {'Access-Control-Allow-Origin': '*'}});
    }
    if (url.origin === 'https://runbeacon.dev') return route.fulfill({contentType: 'text/javascript', body: 'window.beacon = {track() { throw new Error("Unexpected SDK event") }};'});
    if (url.pathname === '/paths') {
      if (route.request().method() === 'OPTIONS') return route.fulfill({status: 204, headers: {'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Methods': 'POST, OPTIONS', 'Access-Control-Allow-Headers': 'content-type'}});
      if (response === 'network') return route.abort('failed');
      if (response === 'cancel') {
        await new Promise((resolve) => setTimeout(resolve, 500));
        return route.fulfill({json: success, headers: {'Access-Control-Allow-Origin': '*'}}).catch(() => undefined);
      }
      return route.fulfill({status: response.status ?? 200, json: response.body, headers: {'Access-Control-Allow-Origin': '*'}});
    }
    if (url.pathname === '/details') return route.fulfill({json: {pages: {}}, headers: {'Access-Control-Allow-Origin': '*'}});
    return route.abort();
  });
  await page.goto('https://www.sixdegreesofwikipedia.com/');
  const fields = page.getByRole('combobox');
  await fields.first().fill('Earth');
  await fields.last().fill('Sun');
  await Promise.all([page.waitForRequest((request) => request.url().endsWith('/paths') && request.method() === 'POST'), page.getByRole('button', {name: 'Go!'}).click()]);
  if (response === 'cancel') {
    await page.getByAltText('Six Degrees of Wikipedia Logo').click();
    await page.waitForTimeout(800);
    assert.equal(count, 0, 'Canceled search must not report an error');
    await page.close();
    return;
  }
  const {events, site} = await Promise.race([received, new Promise((_, reject) => setTimeout(() => reject(new Error('Missing search event')), 5000))]);
  assert.equal(site, 'da9db9ca-6987-4c94-a2e8-045e2c92dd04');
  assert.equal(events[0].name, 'search');
  assert.deepEqual({...events[0].attrs, durationMs: 0}, {...expected, durationMs: 0});
  await page.close();
}

try {
  await runCase({body: success}, {outcome: 'results_shown', datasetDate: '2026-12-01', degrees: 2, pathsReturned: 1});
  await runCase({body: {...success, paths: [], pages: []}}, {outcome: 'no_path', datasetDate: '2026-12-01', pathsReturned: 0});
  await runCase({status: 429, body: {error: 'busy'}}, {outcome: 'error', failureReason: 'rate_limited'});
  await runCase({status: 413, body: {error: 'too large'}}, {outcome: 'error', failureReason: 'invalid_input'});
  await runCase({status: 503, body: {error: 'unavailable'}}, {outcome: 'error', failureReason: 'service_unavailable'});
  await runCase({status: 502, body: {error: 'gateway'}}, {outcome: 'error', failureReason: 'service_unavailable'});
  await runCase({status: 504, body: {error: 'timeout'}}, {outcome: 'error', failureReason: 'timeout'});
  await runCase({body: {paths: 'invalid'}}, {outcome: 'error', failureReason: 'unexpected_response'});
  await runCase({body: {...success, pages: {}}}, {outcome: 'error', failureReason: 'unexpected_response'});
  await runCase({body: {...success, pages: {...success.pages, 2: {title: 'Moon'}}}}, {outcome: 'error', failureReason: 'unexpected_response'});
  await runCase('network', {outcome: 'error', failureReason: 'network_error'});
  await runCase('cancel');
  console.log('Search analytics browser cases passed');
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
