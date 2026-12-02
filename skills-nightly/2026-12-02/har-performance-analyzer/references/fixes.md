# Fixes by finding

## Compression (gzip / Brotli)

nginx:

```nginx
gzip on;
gzip_comp_level 5;
gzip_min_length 1024;
gzip_types text/css application/javascript application/json image/svg+xml text/plain application/xml;
# with the brotli module: brotli on; brotli_types <same list>;
```

Apache: `AddOutputFilterByType DEFLATE text/html text/css application/javascript application/json image/svg+xml`.
Cloudflare, Vercel and Netlify compress automatically; if a response isn't compressed
there, the origin sent `Cache-Control: no-transform` or an unusual content type.
Node/Express: the `compression` middleware, or let the reverse proxy do it.

## Caching static files

Hashed build output (`app.3f9c2a1b.js`, `index-8f3a91c2.css`):

```
Cache-Control: public, max-age=31536000, immutable
```

HTML and un-hashed files: `Cache-Control: no-cache` with an `ETag` (the browser
revalidates, and gets a quick 304).

nginx:

```nginx
location /assets/ { add_header Cache-Control "public, max-age=31536000, immutable"; }
```

Netlify `_headers` / Vercel `vercel.json` `headers` / Cloudflare Cache Rules do the same.
If file names aren't hashed, turn on content hashing in the bundler first (Vite and
Next.js do by default; webpack: `[contenthash]` in `output.filename`).

## Slow server response (TTFB)

The time before the first byte is server work: rendering, database queries, calls to
other services. Cache whole pages at the CDN where the content allows, cache
expensive queries, add the missing index, and call independent services in parallel.
Measure on the server (APM, slow-query log) before changing code.

## Redirects

Link straight to the final URL. Send HSTS
(`Strict-Transport-Security: max-age=31536000; includeSubDomains`) so browsers stop
hitting `http://` first. Pick one host (www or not) and use it everywhere.

## Images

Serve the size the image is shown at (`srcset`/`sizes`), in AVIF or WebP
(`<picture>` fallbacks, or the CDN's automatic format), `loading="lazy"` below the
fold, and `fetchpriority="high"` on the main above-the-fold image. Next.js
`<Image>` and most image CDNs do resizing and format for you.

## Large JavaScript

Split by route (`import()` / `React.lazy`), lazy-load heavy widgets (charts, editors,
maps, chat), and look at the bundle: `npx source-map-explorer dist/*.js`,
`webpack-bundle-analyzer`, or `rollup-plugin-visualizer` for Vite. Replace large
libraries with smaller ones where only a little is used (moment → date-fns or
dayjs, lodash → lodash-es imports).

## Duplicate requests

Usually two components fetch the same data on mount, or React StrictMode runs an
effect twice in development (check a production build first). Share the request
through the data layer (TanStack Query, SWR, RTK Query) or lift it to a parent.

## HTTP/1.1 queueing

Browsers open about 6 connections per host over HTTP/1.1, so the rest queue.
Enable HTTP/2 (nginx: `listen 443 ssl http2;` or `http2 on;`) or put the site behind a
CDN; fewer, larger files also help.

## Connection setup and third parties

`<link rel="preconnect" href="https://api.example.com" crossorigin>` for the one or
two origins the first screen needs. Self-host fonts. Load tags and widgets with
`async`/`defer`, after interaction, or through a tag manager with triggers, and
remove the ones nobody uses.
