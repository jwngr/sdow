# Frontend transfer measurements

After `npm ci`, `npx playwright install chromium`, and `npm run build`, run
`node scripts/measure-transfer.mjs` from `website/`. It outputs a JSON array:
initial JS, additional first-search JS, and initial page transfer, in bytes.
CI records these as RunBeacon metrics alongside the existing build metrics.

These are encoded response body sizes, excluding HTTP headers, from a fresh
Chromium page at 1440×900 and device pixel ratio 1. A local server gzips text
assets individually and serves other files unchanged. Initial loading ends at
network idle; the search ends after results render and network idle. The search
uses fixed titles and a stubbed API response. External requests (including
analytics), search API responses and production CDN behavior are excluded. The
measurement is a repeatable build comparison, not actual user transfer or a
measurement of production compression. It includes local images and fonts used
by the initial page. The existing aggregate gzip metrics remain separate.
