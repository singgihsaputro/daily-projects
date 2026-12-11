---
name: haproxy-log-analyzer
description: Explains HAProxy 502, 503 and 504 errors from its logs. Decodes every termination state (SC, sC, sH, SH, sQ, PH, PR, cR, CD), groups the errors by backend, server and cause with their time span, timers and top requests, and ties them to health-check DOWN/UP events, "no server available", reloads and the show stat snapshot. Spots queueing at server maxconn, timeouts that match `timeout server` or `timeout queue`, SYN retransmissions hidden in the connect time, the keep-alive race behind scattered 502s, retries without `option redispatch`, servers without health checks, connection limits and TLS handshake failures. Reads syslog, journalctl, docker and kubectl output, httplog and tcplog, plain or .gz, plus haproxy.cfg and the `show stat` CSV when given. Use when HAProxy returns 502/503/504, a backend shows "no server available", requests queue or time out, servers flap DOWN and UP, or someone pastes HAProxy log lines and asks what went wrong.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# HAProxy Log Analyzer

`scripts/haproxy_logs.py` reads HAProxy logs and says which backend and server failed, how, when, and what to
change. It needs Python 3.8+ and nothing else, and makes no network calls.

## What to collect

Ask for whichever of these the user can get; the log alone is enough to start.

1. **The log** around the incident. HAProxy logs through syslog, so it is usually one of:
   - `/var/log/haproxy.log` (and the rotated `.1`, `.2.gz` files)
   - `journalctl -u haproxy --since "2026-12-11 10:00" --until "2026-12-11 11:00" > haproxy.log`
   - `docker logs haproxy > haproxy.log 2>&1` or `kubectl logs deploy/haproxy --timestamps > haproxy.log`
   The frontend must use `option httplog` (HTTP) or `option tcplog` (TCP); the default one-line format has no
   timers or termination state, and the script says so if that is all it finds.
2. **haproxy.cfg** (optional): adds the configured timeouts, `maxconn`, health-check `inter`/`fall`, retries
   and `option redispatch` to the evidence, and finds servers with no `check`.
3. **The stats snapshot** (optional), from the stats socket:
   `echo "show stat" | socat stdio /run/haproxy/admin.sock > show_stat.csv`

## Run it

```bash
python3 scripts/haproxy_logs.py haproxy.log haproxy.log.1.gz haproxy.cfg show_stat.csv
python3 scripts/haproxy_logs.py haproxy.log --json      # for further processing
python3 scripts/haproxy_logs.py haproxy.log --top 10    # more requests and clients per finding
```

Files can be given in any order: each is recognised as a log, a config or a stats CSV by its content.
Exit codes: `0` no HAProxy-side problem, `1` problems found, `2` nothing recognisable was given (the message
on stderr says what was expected).

## What the report contains

- **Verdict**: the worst finding, plus the next two.
- **Findings**, ordered error > warning > info and by count. Each has a title naming the backend or server,
  what the termination code means, evidence (count, time span, status codes, timer medians against the
  configured timeout, top requests or clients, health-check timing, related DOWN events) and the fix.
- **Termination states** seen, with their meaning.
- **Backends**: requests, 5xx, Tr p50/p95, max queue and retries per backend.
- **Minutes with the most 5xx**, to line up with deploys and alerts.

The findings it can produce:

| Finding | Log signature | Typical cause |
|---|---|---|
| 503 no server available | `<NOSRV>`, `SC`, "has no server available" | every server DOWN or full |
| 503 queue timeout | `<NOSRV>` `sQ`, Tw = `timeout queue` | all servers at `maxconn` |
| 504 server timeout | `sH`, Ta = `timeout server` | slow endpoint |
| 503 connect refused | `SC` with a server name | service down or restarting |
| 503 connect timeout | `sC` | firewall, dead host, overload |
| 502 closed before headers | `SH` | keep-alive race (Tr ~ 0) or a crash |
| 502 bad response | `PH` | headers too big, invalid response |
| Application 5xx | status 5xx with `--` | the application's own error |
| Queueing | Tw > 0, sq/bq > 0 | server `maxconn` reached |
| Lost SYNs | Tc near 1000/3000/7000 ms | listen backlog or conntrack full |
| Health checks DOWN | "Server x/y is DOWN" | with the check's reason |
| No health checks | config server lines without `check` | dead servers keep getting traffic |
| Retries | `+` before the retry count | flaky first connect, no redispatch |
| Also | `PR`, `cR`, `CH`/`CQ`, `CD`, `R`, `I`, TLS handshake errors, connection limits, reloads | |

## How to use the result

1. Lead with the verdict and the evidence lines in the user's own terms: "58 requests to
   `GET /api/laporan/export` on api2 hit the 30 s `timeout server` between 10:14 and 10:30".
2. Give the fixes from the findings, not general advice. When the config was given, the script already
   checked it (for example "haproxy.cfg has no `option redispatch` for be_api").
3. Separate cause from symptom: a 503 burst right after health checks marked every server DOWN is a
   server problem, not an HAProxy one; follow the health-check reason (Layer4 refused, Layer7 wrong status).
4. If the log has only a few lines, say the counts are small and ask for the full window.

`references/haproxy.md` explains the log fields, the timers, every termination code and the config knobs
that matter, for questions the report does not answer.

## Limits

- It reads the standard `httplog`/`tcplog` field order. A custom `log-format` is only read if it keeps that
  order; otherwise ask for a sample line and compare it with the reference.
- `show stat` counters are cumulative since the last restart; they show which servers to look at, not when.
- It sees only what HAProxy saw. Application errors need the application's own logs at the same times.
