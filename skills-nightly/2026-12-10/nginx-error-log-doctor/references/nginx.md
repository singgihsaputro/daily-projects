# nginx error messages: what they mean and what to change

## Reading an error log line

```
2026/12/09 10:15:32 [error] 2411#2411: *5678 upstream timed out (110: Connection timed out) while reading
response header from upstream, client: 203.0.113.5, server: shop.example, request: "GET /api/x HTTP/1.1",
upstream: "http://127.0.0.1:3000/api/x", host: "shop.example"
```

- `2411#2411` is the worker pid and thread. `*5678` is the connection number, so the same `*N` on
  several lines is one request.
- `while connecting to` / `while sending request to` / `while reading response header from` / `while
  reading` upstream tells you how far the request got before it failed.
- `upstream:` is the backend address actually tried. For `fastcgi://unix:/run/php/...sock:` the
  directives are `fastcgi_*`, not `proxy_*`.

## Which status each message causes

| Message | Status | Means |
|---|---|---|
| `upstream timed out (110) while reading response header from upstream` | 504 | backend slower than `*_read_timeout` (default 60s) |
| `upstream timed out (110) while connecting to upstream` | 504 | connect not completed in `*_connect_timeout`: backend queue full or packets dropped |
| `connect() failed (111: Connection refused)` | 502 | nothing listening: backend down, restarting, wrong port, or IPv4/IPv6 mismatch |
| `connect() to unix:... failed (2: No such file or directory)` | 502 | socket missing: PHP-FPM stopped, or socket path or version changed |
| `connect() to unix:... failed (11: Resource temporarily unavailable)` | 502 | socket backlog full: all PHP-FPM children busy |
| `connect() to unix:... failed (13: Permission denied)` | 502 | socket owner or mode, or SELinux |
| `connect() to <ip> failed (13: Permission denied)` | 502 | SELinux `httpd_can_network_connect` off |
| `upstream prematurely closed connection` | 502 | backend closed before a full response: crash, OOM kill, its own timeout, keep-alive race |
| `recv() failed (104: Connection reset by peer)` | 502 | backend reset: crash, PHP-FPM `request_terminate_timeout`, keep-alive race |
| `upstream sent too big header` | 502 | response headers over `*_buffer_size` (4k/8k default) |
| `no live upstreams` | 502 | every server in the upstream marked down by `max_fails`; a consequence |
| `upstream sent invalid header` / `no valid HTTP/1.0 header` | 502 | wrong protocol: http to https port, http to FastCGI or uWSGI |
| `client intended to send too large body` | 413 | body over `client_max_body_size` (default 1m) |
| `limiting requests, excess ... by zone` | 503 (or `limit_req_status`) | rate limit hit |
| `directory index of ... is forbidden` | 403 | directory without index file and autoindex off |
| `... is forbidden (13: Permission denied)` | 403 | file permissions, parent directory without execute bit, SELinux context |
| `rewrite or internal redirection cycle` | 500 | `try_files` fallback missing or rewrite loop |
| `worker_connections are not enough` | 500 | raise `worker_connections` and `worker_rlimit_nofile` |
| `client prematurely closed connection` | 499 (access log) | client gave up, usually because the backend was slow |

## Defaults worth knowing

| Directive | Default | Note |
|---|---|---|
| `proxy_read_timeout`, `fastcgi_read_timeout` | 60s | time between two reads, not the whole response |
| `proxy_connect_timeout` | 60s | usually lower it (5s) so a dead backend fails fast |
| `client_max_body_size` | 1m | set per upload location |
| `proxy_buffer_size`, `fastcgi_buffer_size` | 4k or 8k | one memory page; 16k-32k for apps with big cookies |
| `max_fails` / `fail_timeout` | 1 / 10s | one failure takes a server out for 10 s |
| `proxy_http_version` | 1.0 | needs 1.1 plus `Connection ""` for upstream keepalive |
| `worker_connections` | 512 (often 768 in distro configs) | each proxied request uses two |

## Keep-alive to the backend

```nginx
upstream api_backend {
    server 127.0.0.1:3000;
    keepalive 32;
    keepalive_timeout 4s;      # shorter than the backend's idle timeout (Node.js: 5 s)
}
location /api/ {
    proxy_pass http://api_backend;
    proxy_http_version 1.1;
    proxy_set_header Connection "";
}
```

Without `proxy_http_version 1.1` and the empty `Connection` header, `keepalive` does nothing. If nginx
keeps idle connections longer than the backend does, it sometimes sends a request on a connection the
backend has just closed. That produces occasional `104: Connection reset by peer` or `prematurely
closed` errors spread evenly through the day.

## Deploys without 502s

A burst of `Connection refused` and then `no live upstreams` that stops after a minute or two is a
backend restart. Options:

- two backend processes or containers in the upstream, restarted one at a time;
- start the new version on another port, switch the upstream, reload nginx, then stop the old one;
- for a single server: `server 127.0.0.1:3000 max_fails=0;` so nginx keeps trying instead of marking it
  down for 10 s.

## PHP-FPM

- `pm.max_children` limits concurrent PHP requests. When all are busy, new connections queue in the
  socket backlog. When the backlog is full, nginx logs `(11: Resource temporarily unavailable)`.
- `request_terminate_timeout` (pool) and `max_execution_time` (php.ini) shorter than
  `fastcgi_read_timeout` make PHP kill the request first. nginx then logs a 502 (reset or prematurely
  closed) rather than a 504.
- `Primary script unknown` means `SCRIPT_FILENAME` points to a file PHP-FPM cannot see. Use
  `$document_root$fastcgi_script_name` with `root` set in the server block.

## Access log format with timings

```nginx
log_format timed '$remote_addr - $remote_user [$time_local] "$request" $status $body_bytes_sent '
                 '"$http_referer" "$http_user_agent" rt=$request_time uct="$upstream_connect_time" '
                 'urt="$upstream_response_time"';
access_log /var/log/nginx/access.log timed;
```

`urt` near the read timeout (60.0) on 504s confirms nginx gave up. 499s with `rt` around 30 s mean
the clients have a 30 s timeout: a load balancer, a mobile app's HTTP client, or a browser fetch abort.
