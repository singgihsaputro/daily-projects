#!/usr/bin/env python3
"""Find why a page is slow from a HAR file (Chrome/Firefox/Safari DevTools "Save all as HAR").

Reports slow server responses (TTFB), requests stuck in the browser queue, redirect
chains, failed requests, uncompressed text, missing or short caching on static
files, oversized images and scripts, duplicate requests, slow connection setup
and third-party weight, each with the fix.

Usage:
    python3 har_perf.py PAGE.har [--json] [--top 10] [--show-query]

Standard library only; reads the file and writes a report to stdout. Header and
cookie values are never printed, and query-string values are hidden unless you
pass --show-query. Exit code 1 when it finds problems.
"""
import argparse
import json
import re
import sys
from collections import OrderedDict
from urllib.parse import urlsplit

TEXT_TYPES = re.compile(r"^(text/|application/(javascript|x-javascript|json|ld\+json|xml|manifest\+json)|image/svg\+xml)")
HASHED = re.compile(r"[.\-_][0-9a-f]{8,}[.\-_]|[.\-_][A-Za-z0-9_-]{8,}\.(js|css|woff2?)$")
SECOND_LEVEL = {"co", "com", "net", "org", "ac", "go", "or", "web", "my", "sch", "gov", "edu", "biz", "ponpes", "mil"}

# Thresholds in milliseconds and bytes.
TTFB_DOC, TTFB_API, BLOCKED, SETUP = 600, 1000, 300, 300
COMPRESS_MIN, IMAGE_BIG, SCRIPT_BIG = 1400, 200 * 1024, 250 * 1024
DAY = 86400


def site_of(host):
    """Registrable domain, approximately: example.co.id -> example.co.id, cdn.example.com -> example.com."""
    labels = host.lower().split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in SECOND_LEVEL:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def headers(h):
    return {x.get("name", "").lower(): x.get("value", "") for x in h or []}


def short_url(url, show_query=False, width=90, scheme=False):
    parts = urlsplit(url)
    text = (parts.scheme + "://" if scheme and parts.scheme else "") + parts.netloc + (parts.path or "/")
    if parts.query:
        if show_query:
            text += "?" + parts.query
        else:
            keys = [kv.split("=", 1)[0] for kv in parts.query.split("&") if kv]
            text += "?" + "&".join(k + "=…" for k in keys)
    return text if len(text) <= width else text[:width - 1] + "…"


def ms(v):
    return v if isinstance(v, (int, float)) and v > 0 else 0


def kind_of(e, h):
    rt = (e.get("_resourceType") or "").lower()
    mime = (e["response"].get("content", {}).get("mimeType") or h.get("content-type", "")).lower()
    url = e["request"]["url"].split("?")[0].lower()
    if rt in ("document",) or mime.startswith("text/html"):
        return "document"
    if rt in ("xhr", "fetch") or "json" in mime:
        return "api"
    if rt == "script" or "javascript" in mime or url.endswith((".js", ".mjs")):
        return "script"
    if rt == "stylesheet" or "text/css" in mime or url.endswith(".css"):
        return "stylesheet"
    if rt == "font" or "font" in mime or url.endswith((".woff", ".woff2", ".ttf", ".otf")):
        return "font"
    if rt == "image" or mime.startswith("image/"):
        return "image"
    return rt or "other"


def max_age(cc, expires):
    """Seconds the response may be cached, or None when nothing says so."""
    cc = cc.lower()
    if "no-store" in cc or "no-cache" in cc:
        return 0
    m = re.search(r"(?:s-maxage|max-age)\s*=\s*(\d+)", cc)
    if m:
        return int(m.group(1))
    return None if not expires else -1  # Expires only: can't compare without the response date


def plural(n, word, many=None):
    return "%d %s" % (n, word if n == 1 else (many or word + "s"))


def human_bytes(n):
    for unit in ("B", "KB", "MB"):
        if n < 1024 or unit == "MB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0


def load(path):
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    log = data.get("log", data)
    if not isinstance(log, dict) or "entries" not in log:
        raise ValueError("not a HAR file: no log.entries")
    return log


def analyze(log, top=10, show_query=False):
    entries = sorted(log["entries"], key=lambda e: e.get("startedDateTime", ""))
    rows = []
    for e in entries:
        req, res = e.get("request", {}), e.get("response", {})
        h = headers(res.get("headers"))
        t = e.get("timings", {})
        content = res.get("content", {}) or {}
        transfer = res.get("_transferSize")
        if not isinstance(transfer, (int, float)) or transfer < 0:
            transfer = max(res.get("headersSize", 0) or 0, 0) + max(res.get("bodySize", 0) or 0, 0)
        url = req.get("url", "")
        rows.append({
            "url": url, "short": short_url(url, show_query), "method": req.get("method", "GET"),
            "host": urlsplit(url).hostname or "", "status": res.get("status", 0) or 0,
            "kind": kind_of(e, h), "time": ms(e.get("time")), "wait": ms(t.get("wait")),
            "blocked": ms(t.get("blocked")) or ms(t.get("_blocked_queueing")),
            "setup": ms(t.get("dns")) + ms(t.get("connect")),  # connect includes ssl in HAR 1.2
            "receive": ms(t.get("receive")), "transfer": int(transfer), "size": int(max(content.get("size", 0) or 0, 0)),
            "mime": (content.get("mimeType") or h.get("content-type", "")).split(";")[0].lower(),
            "encoding": h.get("content-encoding", ""), "cache": max_age(h.get("cache-control", ""), h.get("expires")),
            "location": res.get("redirectURL") or h.get("location", ""),
            "http": (res.get("httpVersion") or req.get("httpVersion") or "").lower(),
            "from_cache": bool(e.get("_fromCache")) or (res.get("status") == 200 and transfer == 0 and content.get("size", 0) > 0),
        })
    report = {"summary": {}, "findings": [], "slowest": [], "domains": [], "warnings": []}
    if not rows:
        report["warnings"].append("The HAR has no requests. Record it with DevTools open and the page reloaded.")
        return report

    # The page itself: the first HTML response that isn't a redirect.
    doc = next((r for r in rows if r["kind"] == "document" and r["status"] == 200),
               next((r for r in rows if r["kind"] == "document"), rows[0]))
    first_site = site_of(doc["host"])
    for r in rows:
        r["third_party"] = site_of(r["host"]) != first_site
    pages = log.get("pages") or []
    timings = (pages[0].get("pageTimings") if pages else {}) or {}
    report["summary"] = {
        "page": doc["short"], "requests": len(rows), "transferred": sum(r["transfer"] for r in rows),
        "uncompressed": sum(r["size"] for r in rows), "dom_content_loaded_ms": ms(timings.get("onContentLoad")) or None,
        "load_ms": ms(timings.get("onLoad")) or None, "domains": len({r["host"] for r in rows}),
        "third_party_requests": sum(1 for r in rows if r["third_party"]),
    }
    F = report["findings"]

    def add(severity, title, fix, items, impact=""):
        F.append({"severity": severity, "title": title, "fix": fix, "impact": impact, "items": items[:top]})

    failed = [r for r in rows if r["status"] >= 400 or r["status"] == 0]
    if failed:
        add("high", plural(len(failed), "failed request"),
            "Fix or remove them: each one still costs a round trip, and a failed script or API call usually breaks part of the page. Status 0 means blocked or cancelled (ad blocker, CORS, mixed content, navigation away).",
            ["%s → %s" % (r["short"], r["status"] or "failed/blocked") for r in failed])

    if doc["wait"] > TTFB_DOC:
        add("high" if doc["wait"] > 1500 else "medium", "Slow server response for the page: %d ms to first byte" % doc["wait"],
            "The server took this long before sending the HTML. Cache the rendered page (CDN or full-page cache), look for slow database queries or API calls in that request, and keep the server close to the users.",
            [doc["short"]])
    slow_api = [r for r in rows if r["kind"] == "api" and r["wait"] > TTFB_API]
    if slow_api:
        add("medium", "%s (over %d ms to first byte)" % (plural(len(slow_api), "slow API response"), TTFB_API),
            "Profile these endpoints on the server; add caching or pagination, and start independent calls in parallel instead of one after another.",
            ["%s: %d ms" % (r["short"], r["wait"]) for r in sorted(slow_api, key=lambda r: -r["wait"])])

    redirects = [r for r in rows if 300 <= r["status"] < 400 and r["status"] != 304]
    if redirects:
        add("medium", plural(len(redirects), "redirect"),
            "Link to the final URL directly (https, www or not, trailing slash), and use HSTS so the browser skips the http→https hop.",
            ["%s → %s (%d ms)" % (short_url(r["url"], show_query, scheme=True),
                                   short_url(r["location"], show_query, scheme=True) if r["location"] else "?", r["time"])
             for r in redirects],
            "%d ms lost before the page starts loading" % sum(r["time"] for r in redirects))

    uncompressed = [r for r in rows if TEXT_TYPES.match(r["mime"]) and not r["encoding"] and r["size"] >= COMPRESS_MIN
                    and r["status"] == 200 and not r["from_cache"]]
    if uncompressed:
        own = [r for r in uncompressed if not r["third_party"]]
        add("high" if sum(r["size"] for r in uncompressed) > 100 * 1024 else "medium",
            "%s sent without compression" % plural(len(uncompressed), "text response"),
            "Turn on Brotli or gzip on the server or CDN for HTML, CSS, JS, JSON and SVG (nginx: `gzip on; gzip_types ...`, or `brotli on`). Text usually shrinks 70-80%%.%s"
            % ("" if own else " These are all third-party: ask the provider or self-host."),
            ["%s: %s" % (r["short"], human_bytes(r["size"])) for r in sorted(uncompressed, key=lambda r: -r["size"])],
            "about %s less to download" % human_bytes(int(sum(r["size"] for r in uncompressed) * 0.7)))

    static = [r for r in rows if r["kind"] in ("script", "stylesheet", "font", "image") and r["status"] == 200
              and not r["third_party"]]
    no_cache = [r for r in static if r["cache"] is None or r["cache"] == 0]
    short_cache = [r for r in static if r["cache"] is not None and 0 < r["cache"] < DAY]
    if no_cache or short_cache:
        items = ["%s: %s" % (r["short"], "no caching headers" if r["cache"] is None else "no-store/no-cache/max-age=0")
                 for r in no_cache]
        items += ["%s: max-age=%d" % (r["short"], r["cache"]) for r in short_cache]
        hashed = any(HASHED.search(r["url"].split("?")[0]) for r in no_cache + short_cache)
        add("medium", "%s not cached, or only briefly" % plural(len(no_cache) + len(short_cache), "static file is", "static files are"),
            "Send `Cache-Control: public, max-age=31536000, immutable` for files whose name changes when their content changes (hashed build output)%s, and a shorter max-age with an ETag for the rest. Returning visitors then load them from disk."
            % (" — several of these already have hashes in their names" if hashed else ""), items)

    big_images = [r for r in rows if r["kind"] == "image" and r["size"] > IMAGE_BIG]
    if big_images:
        add("high" if any(r["size"] > 1024 * 1024 for r in big_images) else "medium",
            plural(len(big_images), "large image"),
            "Resize to the size they're shown at, serve AVIF or WebP (`<picture>` or the CDN's auto-format), and add `loading=\"lazy\"` below the fold.",
            ["%s: %s (%s)" % (r["short"], human_bytes(r["size"]), r["mime"] or "image") for r in sorted(big_images, key=lambda r: -r["size"])],
            "%s of images" % human_bytes(sum(r["size"] for r in big_images)))
    big_js = [r for r in rows if r["kind"] == "script" and r["size"] > SCRIPT_BIG]
    if big_js:
        add("medium", plural(len(big_js), "large script"),
            "Split the bundle by route, lazy-load what the first screen doesn't need, and check the bundle for duplicated or unused libraries (source-map-explorer, webpack-bundle-analyzer, `vite build --report`).",
            ["%s: %s" % (r["short"], human_bytes(r["size"])) for r in sorted(big_js, key=lambda r: -r["size"])])

    counts = OrderedDict()
    for r in rows:
        if r["status"] in (200, 204) and not r["from_cache"]:
            counts.setdefault((r["method"], r["url"].split("#")[0]), []).append(r)
    dups = [(k, v) for k, v in counts.items() if len(v) > 1]
    if dups:
        add("medium", "%s more than once" % plural(len(dups), "URL fetched", "URLs fetched"),
            "The same URL was fetched again in one page load. Deduplicate the calls in the app (shared request, cache in the data layer such as TanStack Query or SWR), or make the response cacheable.",
            ["%s × %d" % (v[0]["short"], len(v)) for k, v in dups])

    queued = [r for r in rows if r["blocked"] > BLOCKED]
    if queued:
        h1 = [r for r in queued if r["http"].startswith("http/1")]
        add("medium", "%s over %d ms in the browser queue" % (plural(len(queued), "request waited", "requests waited"), BLOCKED),
            ("Most of them use HTTP/1.1, which allows about 6 connections per host: enable HTTP/2 or HTTP/3 on the server or CDN. " if len(h1) * 2 >= len(queued) else "")
            + "Load fewer files up front (bundle, lazy-load, drop unused tags).",
            ["%s: %d ms queued (%s)" % (r["short"], r["blocked"], r["http"] or "?") for r in sorted(queued, key=lambda r: -r["blocked"])])

    setup = OrderedDict()
    for r in rows:
        if r["setup"] > SETUP:
            setup.setdefault(r["host"], r["setup"])
    if setup:
        add("medium", "Slow connection setup to %s" % plural(len(setup), "host"),
            "Add `<link rel=\"preconnect\" href=\"https://host\" crossorigin>` for the one or two hosts the first screen needs, and serve the rest from your own domain where you can.",
            ["%s: %d ms for DNS + connect + TLS" % (h, v) for h, v in setup.items()])

    third = [r for r in rows if r["third_party"]]
    if third:
        t_bytes = sum(r["transfer"] for r in third)
        share = 100.0 * t_bytes / max(report["summary"]["transferred"], 1)
        if share >= 30 or len(third) >= 15:
            add("medium", "Third-party code is %d%% of the bytes (%d requests)" % (round(share), len(third)),
                "Remove tags nobody uses, load the rest with `async`/`defer` or after the page is interactive, and self-host fonts and small libraries.",
                [])

    domains = OrderedDict()
    for r in rows:
        d = domains.setdefault(r["host"], {"host": r["host"], "requests": 0, "bytes": 0, "time": 0, "third_party": r["third_party"]})
        d["requests"] += 1
        d["bytes"] += r["transfer"]
        d["time"] += r["time"]
    report["domains"] = sorted(domains.values(), key=lambda d: -d["bytes"])
    report["slowest"] = [{k: r[k] for k in ("short", "kind", "status", "transfer", "time", "wait", "blocked")}
                         for r in sorted(rows, key=lambda r: -r["time"])[:top]]
    order = {"high": 0, "medium": 1}
    report["findings"].sort(key=lambda f: order[f["severity"]])
    if not pages:
        report["warnings"].append("No page timings in the HAR (exported without pages); load times are not shown.")
    return report


def to_markdown(r):
    s = r["summary"]
    out = ["# Page performance from HAR", ""]
    if s:
        out += ["**Page:** `%s`" % s["page"], "",
                "| Requests | Transferred | Uncompressed | DOMContentLoaded | Load | Domains | Third-party requests |",
                "|---|---|---|---|---|---|---|",
                "| %d | %s | %s | %s | %s | %d | %d |" % (
                    s["requests"], human_bytes(s["transferred"]), human_bytes(s["uncompressed"]),
                    "%d ms" % s["dom_content_loaded_ms"] if s["dom_content_loaded_ms"] else "?",
                    "%d ms" % s["load_ms"] if s["load_ms"] else "?", s["domains"], s["third_party_requests"]), ""]
    if r["findings"]:
        out += ["## Findings (%d)" % len(r["findings"]), ""]
        for i, f in enumerate(r["findings"], 1):
            out.append("### %d. %s%s" % (i, f["title"], " (%s)" % f["impact"] if f["impact"] else ""))
            out += ["", "Severity: %s. %s" % (f["severity"], f["fix"]), ""]
            out += ["- `%s`" % item for item in f["items"]]
            if f["items"]:
                out.append("")
    elif s:
        out += ["No problems found by these checks.", ""]
    if r["slowest"]:
        out += ["## Slowest requests", "", "| Request | Type | Status | Size | Total | TTFB | Queued |", "|---|---|---|---|---|---|---|"]
        out += ["| `%s` | %s | %s | %s | %d ms | %d ms | %d ms |" % (
            x["short"], x["kind"], x["status"] or "failed", human_bytes(x["transfer"]), x["time"], x["wait"], x["blocked"])
            for x in r["slowest"]]
        out.append("")
    if r["domains"]:
        out += ["## Domains", "", "| Host | Requests | Transferred | Third-party |", "|---|---|---|---|"]
        out += ["| %s | %d | %s | %s |" % (d["host"], d["requests"], human_bytes(d["bytes"]), "yes" if d["third_party"] else "")
                for d in r["domains"][:15]]
        out.append("")
    for w in r["warnings"]:
        out.append("> Note: %s" % w)
    return "\n".join(out).rstrip() + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Find why a page is slow from a HAR file.")
    ap.add_argument("har", help="a .har file saved from the browser's Network tab")
    ap.add_argument("--json", action="store_true", help="print JSON")
    ap.add_argument("--top", type=int, default=10, help="items to list per finding (default 10)")
    ap.add_argument("--show-query", action="store_true", help="print query-string values (they may hold tokens)")
    args = ap.parse_args(argv)
    try:
        report = analyze(load(args.har), args.top, args.show_query)
    except (ValueError, KeyError, TypeError) as e:
        sys.stderr.write("Can't read %s as a HAR file: %s\n" % (args.har, e))
        return 2
    sys.stdout.write(json.dumps(report, indent=2) + "\n" if args.json else to_markdown(report))
    return 1 if report["findings"] else 0


if __name__ == "__main__":
    sys.exit(main())
