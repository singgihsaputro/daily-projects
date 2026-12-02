---
name: har-performance-analyzer
description: Finds why a web page or web app loads slowly from a HAR file saved in the browser's Network tab, and fixes it. Reports slow server responses (TTFB) for the page and its API calls, failed requests, redirect chains, text sent without gzip/Brotli, static files with no or short caching, oversized images and JavaScript bundles, duplicate API calls, requests stuck in the HTTP/1.1 queue, slow DNS/TLS setup and third-party weight, ranked with the fix for each. Never prints cookies, headers or query-string values. Use when the user shares a .har file or asks why their site, checkout or dashboard is slow.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# HAR Performance Analyzer

A HAR file is the browser's record of every request a page made: when it started,
how long it waited, how big it was, and the headers. It holds the evidence for most
"the site is slow" problems. This skill turns it into a ranked list of causes, each
with the change that fixes it.

## What you need

A HAR of the slow page, recorded like this:

1. Open the page in Chrome or Edge (Firefox and Safari work too), open DevTools,
   then the **Network** tab.
2. Tick **Disable cache** for a first-visit view (leave it off to see a returning
   visitor), and pick a throttling profile if the problem is on mobile.
3. Reload the page and wait until it's fully loaded.
4. Right-click the request list → **Save all as HAR** (Chrome: the download icon,
   "Export HAR (sanitized)").

A HAR can contain cookies and tokens. Use the sanitized export where offered; this
skill never prints header or cookie values and hides query-string values.

## Steps

1. Run the analyzer (Python 3.8+, standard library only; it only reads the file):

   ```bash
   python3 scripts/har_perf.py page.har
   ```

   `--json` for machine-readable output, `--top 20` to list more items per finding,
   `--show-query` to print full URLs. Exit code 1 means it found problems.

2. Read the findings top-down: high severity first (failed requests, a slow page
   response, uncompressed text, very large images), then the rest. Each one lists
   the requests involved and the fix. `references/fixes.md` has the concrete
   configuration for each (nginx, Apache, Cloudflare, Vercel/Netlify headers,
   Next.js, Vite).

3. Find where the fix goes in the user's project: the server or CDN config for
   compression, caching and HTTP/2; the build config for bundle size; the
   components for images and duplicate API calls; the backend for slow endpoints.
   Make the change there, in their stack's way.

4. Verify: record a new HAR the same way and run the analyzer again; compare the
   totals and the findings.

## Output

The page's totals (requests, transferred, load time), then the top findings in
order, each with the requests involved, why it slows the page, and the exact change.
Say which findings are third-party and outside the user's control.

## Limits

- One HAR is one load on one network. Throttling, cache state and location change
  the numbers; compare HARs recorded the same way.
- It sees the network, not the main thread: slow JavaScript execution, layout and
  rendering need a Performance profile or Lighthouse.
- Requests served by a service worker or the memory cache can show little detail.
