---
name: nginx-error-log-doctor
description: Explains nginx 502, 504, 499, 413, 403 and 500 errors from the error log, grouped by cause and upstream, with when they happened and the directive or backend fix. Tells a slow backend (proxy/fastcgi_read_timeout, with the 60 s default confirmed from the access log) from a backend that is down, restarting during a deploy, crashing mid-request, resetting reused keep-alive connections, or listening on IPv4 while nginx tries [::1]. Also catches PHP-FPM socket errors (missing, permissions, pm.max_children backlog), too-big response headers, no live upstreams, SELinux blocking connections, uploads over client_max_body_size, limit_req rejections, worker_connections and open-file limits, try_files loops, startup DNS failures and nginx -t typos. Reads plain, gzipped or docker-prefixed logs, combined or JSON access logs with timing fields, and nginx -T output. Use when a site behind nginx returns 502 Bad Gateway or 504 Gateway Timeout, or nginx will not start.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# nginx Error Log Doctor

`scripts/nginx_doctor.py` reads nginx logs and explains why requests fail. It needs Python 3.8+ and
nothing else, and makes no network calls.

## What to ask the user for

1. **The error log** covering the time of the errors (required):
   `sudo tail -n 20000 /var/log/nginx/error.log > error.log`, older rotated files such as `error.log.1.gz`
   as they are, or `docker compose logs nginx > nginx.log` for containers.
2. **The access log** for the same period (optional, recommended). It shows which paths fail and, if the
   log format has `$request_time` and `$upstream_response_time`, how long they took.
3. **The full config** (optional, recommended): `sudo nginx -T > nginx-T.txt`. Then each finding shows the
   current timeout, buffer or body-size value and the file:line it is set in.

If nginx will not start, `sudo nginx -t 2>&1 > nginx-test.txt` is enough.

## Steps

1. Run:

   ```bash
   python3 scripts/nginx_doctor.py error.log access.log --config nginx-T.txt
   python3 scripts/nginx_doctor.py nginx.log            # docker compose output with both logs mixed
   ```

   Files are recognised by content, in any order. `--json` gives machine-readable output and `--top N`
   shows more request paths per finding. Exit code: 0 = nothing that breaks requests, 1 = findings that
   cause errors for users, 2 = input not recognised.
2. Read the **Verdict** and the findings table. Errors (502/504/500) come first, then warnings
   (413/403/503 and config problems), then info (404s, 499s, scanner noise).
3. For each error finding, read **When**:
   - a short burst that stops means a restart or deploy;
   - errors spread over hours mean an ongoing problem;
   - a peak in one minute means load or a slow dependency at that time.

   Then apply the **Fix**. Fix the cause first: `no live upstreams` and `upstream server temporarily
   disabled` follow from the connect and timeout errors before them.
4. Some fixes change the backend rather than nginx (slow query, worker timeout, PHP-FPM pool). For those,
   ask for the backend's log at the same timestamps.
5. Verify. After a config change, run `sudo nginx -t && sudo systemctl reload nginx`. Then run the script
   again on new log lines (`sudo tail -n 0 -f /var/log/nginx/error.log > after.log` for a while). The
   finding should be gone.

## What to tell the user

- The verdict in one or two sentences, in plain words: which backend, which paths, how many requests,
  and when.
- The fix for each error finding, with the exact directive or command, and where it goes (which
  location or upstream block).
- Whether the timeouts are nginx's own or the backend's. Do not suggest raising every timeout to make
  504s disappear: say which endpoint is slow.

## Limits

- It explains what nginx saw. A 502 that the backend itself returned (status 502 from the app, or from
  another proxy behind nginx) leaves no error log entry. The script says so when the access log has 5xx
  that the error log does not explain.
- Timing statistics need `$request_time` / `$upstream_response_time` in the access log
  (`rt=`, `urt=` key=value fields, two trailing numbers, or JSON).
- The config reader understands ordinary nginx syntax. It does not evaluate `if`, `map` or variables, and
  it does not follow `include` on its own, so pass `nginx -T` output rather than a single file.
- Paths are grouped by replacing numbers, UUIDs and tokens. Unusual URL schemes may group less neatly.

More detail on each error message, the default values and safe settings is in `references/nginx.md`.
