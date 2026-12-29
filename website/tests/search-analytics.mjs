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
  await page.addInitScript(() => { window.recordedSearches = []; });
  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    if (url.origin === 'https://www.sixdegreesofwikipedia.com') {
      const response = await route.fetch({url: origin + url.pathname + url.search});
      return route.fulfill({response});
    }
    if (url.origin === 'https://runbeacon.dev') {
      return route.fulfill({contentType: 'text/javascript', body: `window.beacon={init(x){window.beaconOptions=x},track(name,attrs){window.recordedSearches.push({name,attrs});return Promise.resolve(true)}}`});
    }
    if (url.pathname === '/paths') {
      if (route.request().method() === 'OPTIONS') return route.fulfill({status: 204, headers: {'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Methods': 'POST, OPTIONS', 'Access-Control-Allow-Headers': 'content-type'}});
      if (response === 'network') return route.abort('failed');
      return route.fulfill({status: response.status ?? 200, json: response.body, headers: {'Access-Control-Allow-Origin': '*'}});
    }
    if (url.pathname === '/details') return route.fulfill({json: {pages: {}}, headers: {'Access-Control-Allow-Origin': '*'}});
    return route.abort();
  });
  await page.goto('https://www.sixdegreesofwikipedia.com/');
  const fields = page.getByRole('combobox');
  await fields.first().fill('Earth');
  await fields.last().fill('Sun');
  await page.getByRole('button', {name: 'Go!'}).click();
  await page.waitForFunction(() => window.recordedSearches.length === 1);
  const {events, options} = await page.evaluate(() => ({events: window.recordedSearches, options: window.beaconOptions}));
  assert.equal(events[0].name, 'search');
  assert.deepEqual({...events[0].attrs, durationMs: 0}, {...expected, durationMs: 0});
  assert.equal(options.capture, false);
  assert.equal(options.context, false);
  await page.close();
}

try {
  await runCase({body: success}, {outcome: 'results_shown', datasetDate: '2026-12-01', degrees: 2, pathsReturned: 1});
  await runCase({body: {...success, paths: [], pages: []}}, {outcome: 'no_path', datasetDate: '2026-12-01', pathsReturned: 0});
  await runCase({status: 429, body: {error: 'busy'}}, {outcome: 'error', failureReason: 'rate_limited'});
  await runCase({status: 503, body: {error: 'unavailable'}}, {outcome: 'error', failureReason: 'service_unavailable'});
  await runCase({body: {paths: 'invalid'}}, {outcome: 'error', failureReason: 'unexpected_response'});
  await runCase('network', {outcome: 'error', failureReason: 'network_error'});
  console.log('Search analytics browser cases passed');
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
