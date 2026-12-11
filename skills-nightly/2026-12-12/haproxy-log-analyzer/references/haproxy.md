# HAProxy logs: fields, timers and termination states

## The httplog line

```
10.0.0.9:51234 [11/Dec/2026:10:14:18.120] fe_https~ be_api/api2 0/0/1/-1/30002 504 194 - - sH-- 61/58/12/9/0 0/0 "GET /api/laporan/export HTTP/1.1"
```

| Field | Example | Meaning |
|---|---|---|
| client:port | `10.0.0.9:51234` | the client, or the proxy in front of HAProxy |
| accept date | `[11/Dec/2026:10:14:18.120]` | when the connection was accepted |
| frontend | `fe_https~` | `~` means the connection used TLS |
| backend/server | `be_api/api2` | `<NOSRV>` when no server was picked (503 from HAProxy, deny, 408) |
| TR/Tw/Tc/Tr/Ta | `0/0/1/-1/30002` | timers in ms, below |
| status | `504` | the status sent to the client |
| bytes | `194` | bytes sent to the client |
| cookies | `- -` | captured request and response cookies |
| termination state | `sH--` | two letters that matter, below |
| ac/fc/bc/sc/rc | `61/58/12/9/0` | active connections on the process, frontend, backend, server; retries (`+3` means a redispatch happened) |
| sq/bq | `0/0` | server queue and backend queue length when the request was queued |
| request | `"GET ... HTTP/1.1"` | method, path and version |

### Timers (ms; -1 means the phase never completed)

| Timer | Phase | Read it as |
|---|---|---|
| TR | waiting for the full request from the client | high: slow client or slowloris |
| Tw | waiting in a queue for a server slot | > 0: server `maxconn` reached |
| Tc | TCP connect to the server | ~1000, 3000, 7000: SYNs were lost and retransmitted |
| Tr | server time to send response headers | the application's response time |
| Ta | total active time of the request | equals `timeout server` on an sH |

tcplog lines have `Tw/Tc/Tt`, bytes and a two-letter termination state, and no status or request.

## Termination state

The first letter says who or what ended the session, the second at which phase.

| First | Meaning |
|---|---|
| `C` | the client aborted |
| `S` | the server aborted or refused |
| `P` | HAProxy blocked it (deny rule, invalid request or response) |
| `L` | HAProxy answered locally (stats, redirect, return) |
| `R` | a resource ran out (memory, sockets, source ports) |
| `I` | internal error |
| `D` | the server was marked DOWN and the session killed |
| `U` | a backup server came UP and the session was killed |
| `K` | killed by an administrator |
| `c` | client-side timeout |
| `s` | server-side timeout |
| `-` | normal end |

| Second | Phase |
|---|---|
| `R` | waiting for the request |
| `Q` | queued for a server |
| `C` | connecting to the server |
| `H` | waiting for the response headers |
| `D` | data transfer |
| `L` | sending the last data |
| `T` | tarpitted |
| `-` | normal end |

Common combinations:

| Code | Status | What happened | Look at |
|---|---|---|---|
| `SC` + `<NOSRV>` | 503 | no server available | health-check events before it |
| `sQ` | 503 | queued longer than `timeout queue` | `maxconn`, slow requests holding slots |
| `SC` + server | 503 | connection refused | is the service listening, restarting? |
| `sC` | 503 | connect timed out | firewall, dead host, backlog |
| `sH` | 504 | no response headers within `timeout server` | the slow endpoint |
| `SH` | 502 | server closed before headers | Tr ~ 0: keep-alive race; Tr large: crash, OOM, worker timeout |
| `PH` | 502 | HAProxy rejected the response | `show errors`, `tune.bufsize` |
| `SD` / `sD` | 200 truncated | server closed or stalled mid-body | application crash, Content-Length |
| `PR` | 403/400 | denied by a rule or invalid request | client addresses, `show errors` |
| `cR` | 408 | client sent no request in `timeout http-request` | pre-connections; `option http-ignore-probes` |
| `CH` / `CQ` | - | client gave up waiting | the slow server or the queue |
| `CD` | 200 | client closed during the body | normal in small numbers |
| `--` + 5xx | 500-504 | the application answered 5xx itself | the application log |

## Event lines

- `Server be_api/api3 is DOWN, reason: Layer4 connection problem, info: "Connection refused", check duration: 0ms. 2 active and 0 backup servers left.`
- `Server be_web/web1 is DOWN, reason: Layer7 wrong status, code: 500, info: "Internal Server Error" ...`
- `Server be_api/api3 is UP, reason: Layer7 check passed, code: 200 ...`
- `backend be_web has no server available!`
- `Proxy fe_https started.` / `Stopping frontend fe_https in 0 ms.` (reload or restart)
- `Proxy fe_https reached the configured maximum connection limit` / `reached process FD limit`
- `fe_https/1: SSL handshake failure` (one per failed TLS handshake)

Health-check reasons: `Layer4 timeout` (no answer), `Layer4 connection problem` (refused or reset),
`Layer6 invalid response` (TLS), `Layer7 wrong status` (the health URL returned an error code),
`Layer7 timeout`, `Layer7 invalid response`.

Time to mark a dead server DOWN is about `inter` x `fall` (default 2s x 3 = 6s); back UP after
`inter` x `rise` (default 2s x 2).

## Config knobs that decide these errors

| Setting | Where | Effect |
|---|---|---|
| `timeout connect` | defaults/backend | connect limit; 3-5s is plenty on a LAN |
| `timeout server` | defaults/backend | server inactivity limit; sH and sD |
| `timeout queue` | defaults/backend | max wait for a server slot; sQ; defaults to `timeout connect` |
| `timeout http-request` | defaults/frontend | full request limit; cR (408) |
| `timeout http-keep-alive` | defaults | idle client keep-alive |
| `maxconn` (server line) | server | concurrent requests per server; beyond it requests queue |
| `maxconn` (global/frontend) | global/frontend | connection limit; "reached the configured maximum" |
| `check inter 2s fall 3 rise 2` | server | health checks |
| `option httpchk GET /health` | backend | HTTP health check instead of TCP connect |
| `retries 3` | defaults/backend | connect retries |
| `option redispatch` | defaults/backend | the last retry goes to another server |
| `retry-on conn-failure empty-response` | backend (2.0+) | retry the keep-alive race safely |
| `on-marked-down shutdown-sessions` | server | kill sessions when the server goes DOWN (D codes) |
| `option http-ignore-probes` | frontend | do not log empty pre-connections as 408 |
| `tune.bufsize` | global | max header size; too-big responses give PH |

## Useful commands

```bash
echo "show stat" | socat stdio /run/haproxy/admin.sock > show_stat.csv
echo "show servers state" | socat stdio /run/haproxy/admin.sock
echo "show errors" | socat stdio /run/haproxy/admin.sock     # the last invalid request/response per proxy
echo "show info" | socat stdio /run/haproxy/admin.sock | grep -E "Maxconn|CurrConns|Ulimit"
haproxy -c -f /etc/haproxy/haproxy.cfg                         # check the config before a reload
journalctl -u haproxy --since "1 hour ago" > haproxy.log
```

`show stat` columns worth reading: `status`, `check_status`, `qcur`/`qmax` (queue), `scur`/`smax`/`slim`
(sessions and their limit), `econ` (connection errors), `eresp` (response errors), `wretr`/`wredis`
(retries and redispatches), `chkdown` (times marked DOWN), `lastchg` (seconds since the last change).
