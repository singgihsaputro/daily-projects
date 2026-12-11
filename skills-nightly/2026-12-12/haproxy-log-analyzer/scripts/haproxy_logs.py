#!/usr/bin/env python3
"""Explain HAProxy 502, 503 and 504 errors, queues and flapping servers from its logs.

Reads HAProxy logs (option httplog or tcplog; syslog, journalctl, docker or kubectl output; plain or .gz) and,
when given, the `show stat` CSV and haproxy.cfg. It decodes every termination state (SC, sC, sH, SH, sQ, PH,
PR, cR, CD...), groups the errors by backend, server, status and cause with their time span and timers, ties
them to health-check DOWN/UP events, reloads and "no server available", and spots queueing at server
maxconn, SYN retransmissions in the connect time, the keep-alive race behind scattered 502s, retries without
redispatch, servers without health checks, connection limits and TLS handshake failures.

Usage:
  haproxy_logs.py haproxy.log [haproxy.cfg] [show_stat.csv] [--json] [--top 5]
Exit codes: 0 nothing to fix, 1 problems found, 2 no HAProxy log, stats or config recognised.
"""
import argparse
import csv
import datetime
import gzip
import io
import json
import re
import sys
from collections import Counter, OrderedDict, defaultdict

HTTP_RE = re.compile(
    r"(?P<client>\S+):(?P<cport>\d+) \[(?P<date>\d{1,2}/\w{3}/\d{4}:\d{2}:\d{2}:\d{2})(?:\.\d+)?\] "
    r"(?P<fe>\S+) (?P<be>[^\s/]+)/(?P<srv>\S+) "
    r"(?P<TR>-?\d+)/(?P<Tw>-?\d+)/(?P<Tc>-?\d+)/(?P<Tr>-?\d+)/\+?(?P<Ta>-?\d+) "
    r"(?P<status>-?\d+) \+?(?P<bytes>\d+) \S+ \S+ (?P<ts>[A-Za-z-]{4}) "
    r"(?P<ac>\d+)/(?P<fc>\d+)/(?P<bc>\d+)/(?P<sc>\d+)/(?P<rplus>\+?)(?P<rc>\d+) (?P<sq>\d+)/(?P<bq>\d+)(?P<rest>.*)$")
TCP_RE = re.compile(
    r"(?P<client>\S+):(?P<cport>\d+) \[(?P<date>\d{1,2}/\w{3}/\d{4}:\d{2}:\d{2}:\d{2})(?:\.\d+)?\] "
    r"(?P<fe>\S+) (?P<be>[^\s/]+)/(?P<srv>\S+) (?P<Tw>-?\d+)/(?P<Tc>-?\d+)/\+?(?P<Tt>-?\d+) "
    r"\+?(?P<bytes>\d+) (?P<ts>[A-Za-z-]{2}) "
    r"(?P<ac>\d+)/(?P<fc>\d+)/(?P<bc>\d+)/(?P<sc>\d+)/(?P<rplus>\+?)(?P<rc>\d+) (?P<sq>\d+)/(?P<bq>\d+)\s*$")
CONN_ERR_RE = re.compile(r"(?P<client>\S+):\d+ \[(?P<date>[^\]]+)\] (?P<fe>[^\s/]+)/(?P<bind>\S+): (?P<msg>.+)$")
SRV_STATE_RE = re.compile(r"Server (?P<be>[^\s/]+)/(?P<srv>\S+) is (?P<state>DOWN|UP)\b(?P<rest>.*)")
MAINT_RE = re.compile(r"Server (?P<be>[^\s/]+)/(?P<srv>\S+) (?:is going DOWN for maintenance|was \w+ and now enters "
                      r"maintenance|enters maintenance)(?P<rest>.*)")
CHECK_FAIL_RE = re.compile(r"Health check for (?:backup )?server (?P<be>[^\s/]+)/(?P<srv>\S+) failed, reason: "
                           r"(?P<reason>[^,]+(?:, code: \d+)?)")
NOSRV_RE = re.compile(r"backend '?(?P<be>[^\s']+)'? has no server available")
PROXY_RE = re.compile(r"(?:Proxy (?P<p1>\S+) (?P<a1>stopped|started)|Stopping (?:frontend|backend|proxy) "
                      r"(?P<p2>\S+)|Pausing (?:frontend|proxy) (?P<p3>\S+))")
LIMIT_RE = re.compile(r"(?:Proxy (?P<p>\S+) )?reached (?:the configured maximum connection limit|process FD limit|"
                      r"system memory limit)")
DEFAULT_FMT_RE = re.compile(r"Connect from \S+:\d+ to \S+:\d+ \(")
CONNFAIL_RE = re.compile(r"Connect\(\) failed for backend (?P<be>\S+): (?P<why>.+)")
REASON_RE = re.compile(r"reason: (?P<reason>[^,]+(?:, code: \d+)?)(?:, info: \"(?P<info>[^\"]*)\")?")
ISO_RE = re.compile(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})")
SYSLOG_RE = re.compile(r"^(?:<\d+>)?(\w{3}) +(\d{1,2}) (\d{2}:\d{2}:\d{2}) ")
MONTHS = {m: i for i, m in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov",
                                      "Dec"), 1)}

STATE = {
    "C": "the client aborted", "S": "the server aborted or refused", "P": "HAProxy blocked it (deny, invalid data)",
    "L": "HAProxy answered locally", "R": "a resource ran out (memory, sockets, ports)",
    "I": "HAProxy internal error", "D": "killed because the server was marked DOWN",
    "U": "killed because a backup server came UP", "K": "killed by an administrator",
    "c": "client timeout", "s": "server timeout", "-": "normal end"}
PHASE = {
    "R": "while waiting for the request", "Q": "while queued for a server", "C": "while connecting to the server",
    "H": "while waiting for the response headers", "D": "during the data transfer",
    "L": "while sending the last data", "T": "while tarpitted", "-": ""}
CAUSES = OrderedDict([
    ("no_server", ("503: no server was available",
                   "Every server in the backend was DOWN, in maintenance or full, so HAProxy answered 503 itself "
                   "(<NOSRV>).",
                   ["Fix the servers first: see the health-check events below for why they went DOWN.",
                    "Add a `backup` server or an `errorfile 503` page so users see something useful.",
                    "If servers flap, raise `fall` and `rise` on the server lines and check the health endpoint."])),
    ("queue_timeout", ("503: requests waited in the queue longer than `timeout queue`",
                       "All servers had reached their `maxconn`, requests queued (Tw) and gave up after `timeout "
                       "queue`.",
                       ["Raise `maxconn` on the server lines if the application can take more concurrent requests.",
                        "Add servers, or make the slow requests faster (they hold the slots).",
                        "Raise `timeout queue` only if users can wait that long."])),
    ("server_timeout", ("504: the server did not send response headers within `timeout server`",
                        "HAProxy connected, sent the request and waited; the application did not answer in time "
                        "(sH).",
                        ["Find the slow endpoint (top paths below) in the application logs and APM.",
                         "Long reports or exports belong in a background job; otherwise give that path its own "
                         "backend with a longer `timeout server`.",
                         "Raising `timeout server` everywhere only hides the slowness."])),
    ("connect_refused", ("503: the server refused the connection",
                         "The connect got a RST (SC): nothing listening on that port, the service was restarting, or "
                         "its listen backlog was full.",
                         ["Check that the service listens on the server line's address and port.",
                          "Lower `inter` and `fall` so health checks mark a dead server DOWN sooner.",
                          "Add `option redispatch` with `retries 2` so a failed connect is retried on another "
                          "server."])),
    ("connect_timeout", ("503: connecting to the server timed out",
                         "The SYN got no answer within `timeout connect` (sC): the host is down, a firewall drops "
                         "the packets, or the server is overloaded.",
                         ["Test from the HAProxy host: `nc -vz <server> <port>`.",
                          "Check security groups and firewalls between HAProxy and the server.",
                          "Keep `timeout connect` short (3-5s) and use `option redispatch` with `retries`."])),
    ("server_closed_headers", ("502: the server closed the connection before sending headers",
                               "The server accepted the request and then closed or reset the connection (SH).",
                               ["If Tr is near 0 and the errors are scattered, it is the keep-alive race: the server "
                                "closed an idle connection just as HAProxy reused it. Make the server's keep-alive "
                                "timeout longer than HAProxy's idle reuse and add `retry-on conn-failure "
                                "empty-response` with `retries 2` (HAProxy 2.0+).",
                                "If Tr is large, the application crashed or was killed mid-request: check its logs "
                                "for OOM kills, worker timeouts (gunicorn, php-fpm, puma) and restarts."])),
    ("server_closed_data", ("Server closed the connection during the response body",
                            "Headers were sent, then the server aborted (SD): crash, killed worker or a wrong "
                            "Content-Length.",
                            ["Check the application logs at those times for crashes and worker restarts.",
                             "Compare the bytes sent with the expected size of those responses."])),
    ("server_timeout_data", ("Server timed out during the response body",
                             "The server stopped sending data for longer than `timeout server` (sD).",
                             ["Stream large responses steadily or raise `timeout server` for that backend."])),
    ("proxy_bad_response", ("502: HAProxy rejected the server's response",
                            "The response was invalid or too big for HAProxy (PH): headers larger than "
                            "`tune.bufsize`, invalid characters, or an `http-response deny` rule.",
                            ["Run `echo 'show errors' | socat stdio /run/haproxy/admin.sock` to see the exact bad "
                             "response.",
                             "For big cookies or headers raise `tune.bufsize` (and `tune.maxrewrite`).",
                             "Fix the application instead of using `option accept-invalid-http-response`."])),
    ("proxy_denied", ("Requests blocked by HAProxy",
                      "HAProxy refused these requests itself (PR): an `http-request deny`, a rate limit, or a "
                      "request it could not parse.",
                      ["Check the top client addresses: scanners and bots are expected; your own users are not.",
                       "400 with <BADREQ>: `show errors` on the stats socket shows the invalid request."])),
    ("client_timeout_request", ("408: clients opened a connection and sent no request",
                                "Usually browser pre-connections that were never used (cR), sometimes slow or idle "
                                "clients.",
                                ["Add `option http-ignore-probes` so empty pre-connections are not logged as 408.",
                                 "Many from a few addresses point to a slowloris attempt: keep `timeout "
                                 "http-request` short (5-10s)."])),
    ("client_gave_up_waiting", ("Clients gave up while waiting for the response",
                                "The client closed the connection before the server answered (CH) or while queued "
                                "(CQ): users or upstream proxies timed out first.",
                                ["Usually caused by the same slow responses or queueing shown above; fix those.",
                                 "Check the client side timeout (CDN, mobile app, upstream proxy)."])),
    ("client_aborted_data", ("Clients aborted during the response body",
                             "Users closed the page or the download (CD/cD). Normal in small numbers.",
                             ["Only worth a look when it grows suddenly or hits one large download."])),
    ("killed_server_down", ("Sessions killed because their server was marked DOWN",
                            "With `on-marked-down shutdown-sessions` HAProxy cut active sessions (D) when the health "
                            "check failed.",
                            ["Expected after a DOWN event; fix why the server went DOWN."])),
    ("resource", ("HAProxy ran out of a resource",
                  "R codes: no free source ports, memory or sockets.",
                  ["Check `ulimit -n`, `maxconn`, and for \"no free ports\" widen `net.ipv4.ip_local_port_range` or "
                   "enable `http-reuse`."])),
    ("internal", ("HAProxy internal error",
                  "I codes are rare: a bug or an exhausted internal resource.",
                  ["Upgrade to the latest release of your branch and check `haproxy -vv`."])),
])


PER_SERVER = ("server_timeout", "connect_refused", "connect_timeout", "server_closed_data", "server_timeout_data",
              "killed_server_down", "app_5xx")


def code_cause(ts, status, srv):
    a, b = ts[0], ts[1] if len(ts) > 1 else "-"
    if srv == "<NOSRV>" and a == "s" and b == "Q":
        return "queue_timeout"
    if srv == "<NOSRV>" and status in (503, -1) and a in ("S", "s", "-") and b in ("C", "Q", "-"):
        return "no_server"
    if a == "s" and b == "Q":
        return "queue_timeout"
    if a == "s" and b == "H":
        return "server_timeout"
    if a == "S" and b == "C":
        return "connect_refused"
    if a == "s" and b == "C":
        return "connect_timeout"
    if a == "S" and b == "H":
        return "server_closed_headers"
    if a == "S" and b in ("D", "L"):
        return "server_closed_data"
    if a == "s" and b in ("D", "L"):
        return "server_timeout_data"
    if a == "P" and b == "H":
        return "proxy_bad_response"
    if a == "P":
        return "proxy_denied"
    if a == "c" and b == "R":
        return "client_timeout_request"
    if a == "C" and b == "R":
        return "client_timeout_request"
    if a in ("C", "c") and b in ("H", "Q", "C"):
        return "client_gave_up_waiting"
    if a in ("C", "c") and b in ("D", "L"):
        return "client_aborted_data"
    if a == "D":
        return "killed_server_down"
    if a == "R":
        return "resource"
    if a == "I":
        return "internal"
    if a == "-" and status >= 500 and srv not in ("<NOSRV>", "<STATS>"):
        return "app_5xx"
    return None


class InputError(Exception):
    pass


def open_text(path):
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except (IOError, OSError) as e:
        raise InputError("Cannot read %s: %s" % (path, e))
    if raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except (OSError, EOFError) as e:
            raise InputError("%s looks gzipped but cannot be decompressed: %s" % (path, e))
    return raw.decode("utf-8", "replace")


def parse_accept(s):
    try:
        return datetime.datetime.strptime(s, "%d/%b/%Y:%H:%M:%S")
    except ValueError:
        return None


def line_time(line, year):
    m = ISO_RE.search(line[:40])
    if m:
        try:
            return datetime.datetime.strptime(m.group(1) + " " + m.group(2), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    m = SYSLOG_RE.match(line)
    if m and m.group(1) in MONTHS and year:
        try:
            return datetime.datetime(year, MONTHS[m.group(1)], int(m.group(2)),
                                     *[int(x) for x in m.group(3).split(":")])
        except ValueError:
            return None
    return None


def pctl(values, q):
    if not values:
        return None
    v = sorted(values)
    return v[min(len(v) - 1, int(round(q * (len(v) - 1))))]


def fmt_t(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else "-"


def ms(v):
    if v is None:
        return "-"
    return "%d ms" % v if v < 10000 else "%.1f s" % (v / 1000.0)


def parse_duration(v):
    m = re.match(r"^(\d+)(us|ms|s|m|h|d)?$", v.strip())
    if not m:
        return None
    mult = {"us": 0.001, "ms": 1, None: 1, "s": 1000, "m": 60000, "h": 3600000, "d": 86400000}[m.group(2)]
    return int(int(m.group(1)) * mult)


def parse_config(text):
    cfg = {"global_maxconn": None, "sections": OrderedDict()}
    cur = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        words = line.split()
        if not raw[:1].isspace() and words[0] in ("global", "defaults", "frontend", "backend", "listen"):
            name = words[1] if len(words) > 1 else ""
            cur = {"kind": words[0], "name": name, "timeouts": {}, "options": [], "retries": None,
                   "servers": OrderedDict(), "maxconn": None, "lines": []}
            cfg["sections"]["%s %s" % (words[0], name)] = cur
            continue
        if cur is None:
            continue
        cur["lines"].append(line.strip())
        if words[0] == "timeout" and len(words) >= 3:
            cur["timeouts"][words[1]] = parse_duration(words[2])
        elif words[0] == "option" and len(words) >= 2:
            cur["options"].append(" ".join(words[1:]))
        elif words[0] == "retries" and len(words) >= 2 and words[1].isdigit():
            cur["retries"] = int(words[1])
        elif words[0] == "maxconn" and len(words) >= 2 and words[1].isdigit():
            if cur["kind"] == "global":
                cfg["global_maxconn"] = int(words[1])
            else:
                cur["maxconn"] = int(words[1])
        elif words[0] in ("server", "default-server") and len(words) >= 2:
            opts = words[2:] if words[0] == "server" else words[1:]
            srv = {"check": "check" in opts, "maxconn": None, "inter": None, "fall": None}
            for i, w in enumerate(opts[:-1]):
                if w in ("maxconn", "inter", "fall"):
                    srv[w] = parse_duration(opts[i + 1]) if w == "inter" else (
                        int(opts[i + 1]) if opts[i + 1].isdigit() else None)
            cur["servers"]["default-server" if words[0] == "default-server" else words[1]] = srv
    return cfg


def backend_settings(cfg, be):
    """Effective timeouts, retries and options for a backend: the last defaults section, then the backend."""
    out = {"timeouts": {}, "options": [], "retries": None, "servers": OrderedDict(), "found": False}
    if not cfg:
        return out
    defaults = [s for s in cfg["sections"].values() if s["kind"] == "defaults"]
    sec = cfg["sections"].get("backend %s" % be) or cfg["sections"].get("listen %s" % be)
    for s in defaults[-1:] + ([sec] if sec else []):
        out["timeouts"].update({k: v for k, v in s["timeouts"].items() if v is not None})
        out["options"] += s["options"]
        if s["retries"] is not None:
            out["retries"] = s["retries"]
    if sec:
        out["found"] = True
        dflt = sec["servers"].get("default-server") or (defaults[-1]["servers"].get("default-server")
                                                       if defaults else None)
        for name, srv in sec["servers"].items():
            if name == "default-server":
                continue
            merged = dict(srv)
            if dflt:
                for k in ("maxconn", "inter", "fall"):
                    if merged[k] is None:
                        merged[k] = dflt[k]
                merged["check"] = merged["check"] or dflt["check"]
            out["servers"][name] = merged
    return out


def parse_stats(text):
    lines = [l for l in text.splitlines() if l.strip()]
    lines[0] = lines[0].lstrip("# ")
    rows = []
    for r in csv.DictReader(lines):
        if r.get("svname") in ("FRONTEND", "BACKEND") or not r.get("pxname"):
            continue
        rows.append(r)
    return rows


def detect(text):
    head = text[:4000]
    if head.lstrip().startswith("# pxname,svname") or head.lstrip().startswith("pxname,svname"):
        return "stats"
    if re.search(r"^\s*(backend|frontend|listen|defaults)\b", head, re.M) and re.search(r"^\s+server\s|^\s+bind\s",
                                                                                         text, re.M):
        return "config"
    return "log"


class Analysis(object):
    def __init__(self):
        self.reqs = []
        self.events = []
        self.conn_errors = []
        self.lines = 0
        self.other_alerts = Counter()
        self.cfg = None
        self.stats = []
        self.files = []
        self.default_format = 0

    def feed_log(self, text, name):
        year = None
        pending = []
        n_before = len(self.reqs) + len(self.events) + len(self.conn_errors)
        for line in text.splitlines():
            if not line.strip():
                continue
            self.lines += 1
            m = HTTP_RE.search(line)
            mode = "http"
            if not m:
                m = TCP_RE.search(line)
                mode = "tcp"
            if m:
                d = m.groupdict()
                t = parse_accept(d["date"])
                year = year or (t.year if t else None)
                r = {"mode": mode, "t": t, "client": d["client"], "fe": d["fe"].rstrip("~"), "be": d["be"],
                     "srv": d["srv"], "ts": d["ts"], "Tw": int(d["Tw"]), "Tc": int(d["Tc"]),
                     "ac": int(d["ac"]), "fc": int(d["fc"]), "bc": int(d["bc"]), "sc": int(d["sc"]),
                     "rc": int(d["rc"]), "redispatch": bool(d["rplus"]), "sq": int(d["sq"]), "bq": int(d["bq"])}
                if mode == "http":
                    r.update(status=int(d["status"]), Tr=int(d["Tr"]), Ta=int(d["Ta"]), TR=int(d["TR"]))
                    q = re.findall(r'"([^"]*)"?', d["rest"])
                    req = q[-1] if q else ""
                    parts = req.split()
                    r["req"] = (parts[0] + " " + parts[1].split("?")[0]) if len(parts) >= 2 else (req or "-")
                else:
                    r.update(status=-1, Tr=-1, Ta=int(d["Tt"]), TR=-1, req="-")
                self.reqs.append(r)
                continue
            ev = self.event(line)
            if ev:
                pending.append((ev, line))
                continue
            m = CONN_ERR_RE.search(line)
            if m and re.search(r"SSL|handshake|Connection|Timeout", m.group("msg")):
                self.conn_errors.append({"client": m.group("client"), "fe": m.group("fe"), "msg": m.group("msg")})
                continue
            if DEFAULT_FMT_RE.search(line):
                self.default_format += 1
                continue
            if "[ALERT]" in line or "[WARNING]" in line:
                self.other_alerts[re.sub(r".*\[(ALERT|WARNING)\][^:]*:\s*", r"[\1] ", line).strip()[:160]] += 1
        for ev, line in pending:
            ev["t"] = line_time(line, year)
            self.events.append(ev)
        found = len(self.reqs) + len(self.events) + len(self.conn_errors) - n_before
        self.files.append({"file": name, "type": "log", "records": found})
        return found

    def event(self, line):
        m = SRV_STATE_RE.search(line)
        if m:
            r = REASON_RE.search(m.group("rest"))
            left = re.search(r"(\d+) active and (\d+) backup servers? (?:left|online)", m.group("rest"))
            return {"kind": m.group("state").lower(), "be": m.group("be"), "srv": m.group("srv"),
                    "reason": r.group("reason") if r else "", "info": (r.group("info") or "") if r else "",
                    "active_left": int(left.group(1)) if left else None}
        m = MAINT_RE.search(line)
        if m:
            return {"kind": "maint", "be": m.group("be"), "srv": m.group("srv"), "reason": "maintenance", "info": ""}
        m = CHECK_FAIL_RE.search(line)
        if m:
            return {"kind": "check_failed", "be": m.group("be"), "srv": m.group("srv"), "reason": m.group("reason"),
                    "info": ""}
        m = NOSRV_RE.search(line)
        if m:
            return {"kind": "no_server", "be": m.group("be"), "srv": "", "reason": "", "info": ""}
        m = CONNFAIL_RE.search(line)
        if m:
            return {"kind": "connect_failed", "be": m.group("be"), "srv": "", "reason": m.group("why").strip(),
                    "info": ""}
        m = LIMIT_RE.search(line)
        if m:
            return {"kind": "limit", "be": m.group("p") or "", "srv": "", "reason": line[line.find("reached"):].strip(),
                    "info": ""}
        m = PROXY_RE.search(line)
        if m:
            return {"kind": "reload", "be": m.group("p1") or m.group("p2") or m.group("p3"), "srv": "",
                    "reason": (m.group("a1") or "stopping"), "info": ""}
        if "cannot bind socket" in line:
            return {"kind": "bind_failed", "be": "", "srv": "", "reason": line[line.find("cannot bind"):].strip(),
                    "info": ""}
        return None


def explain_ts(ts):
    a, b = ts[0], ts[1]
    if ts[:2] == "--":
        return "normal end"
    return (STATE.get(a, "?") + (" " + PHASE.get(b, "") if PHASE.get(b) else "")).strip()


def analyse(paths, top=5):
    an = Analysis()
    for p in paths:
        text = open_text(p)
        kind = detect(text)
        if kind == "stats":
            an.stats += parse_stats(text)
            an.files.append({"file": p, "type": "show stat", "records": len(an.stats)})
        elif kind == "config":
            an.cfg = parse_config(text)
            an.files.append({"file": p, "type": "haproxy.cfg",
                             "records": len([s for s in an.cfg["sections"].values() if s["kind"] != "global"])})
        else:
            an.feed_log(text, p)
    if not an.reqs and not an.events and not an.stats and not an.cfg and not an.conn_errors:
        if an.default_format:
            raise InputError("Found %d HAProxy lines in the default format ('Connect from ... to ...'), which have no "
                             "status, timers or termination state. Add `option httplog` (HTTP) or `option tcplog` "
                             "(TCP) to the frontend or defaults section, reload HAProxy and collect the log again."
                             % an.default_format)
        raise InputError("No HAProxy log lines, `show stat` CSV or haproxy.cfg found in: %s. Expected lines like "
                         "'10.0.0.1:51234 [11/Dec/2026:10:00:00.123] fe_main be_app/app1 0/0/1/45/46 200 ...' "
                         "(option httplog) or 'Server be_app/app1 is DOWN, reason: ...'." % ", ".join(paths))
    return build(an, top)


def build(an, top):
    reqs = an.reqs
    findings = []
    times = [r["t"] for r in reqs if r["t"]]
    status = Counter(r["status"] for r in reqs if r["mode"] == "http")
    http = [r for r in reqs if r["mode"] == "http"]
    n5 = sum(v for k, v in status.items() if 500 <= k < 600)
    ts_count = Counter(r["ts"][:2] for r in reqs)

    groups = OrderedDict()
    for r in reqs:
        cause = code_cause(r["ts"], r["status"], r["srv"])
        if not cause:
            continue
        key = (cause, r["be"], r["srv"] if cause in PER_SERVER else "*")
        g = groups.setdefault(key, {"cause": cause, "be": r["be"], "srv": key[2], "n": 0, "status": Counter(),
                                    "ts": Counter(), "first": None, "last": None, "Ta": [], "Tr": [], "Tc": [],
                                    "Tw": [], "paths": Counter(), "clients": Counter(), "fe": Counter(),
                                    "servers": Counter()})
        g["n"] += 1
        g["servers"][r["srv"]] += 1
        g["status"][r["status"]] += 1
        g["ts"][r["ts"][:2]] += 1
        g["fe"][r["fe"]] += 1
        if r["t"]:
            g["first"] = min(g["first"] or r["t"], r["t"])
            g["last"] = max(g["last"] or r["t"], r["t"])
        for k in ("Ta", "Tr", "Tc", "Tw"):
            if r[k] >= 0:
                g[k].append(r[k])
        g["paths"][r["req"]] += 1
        g["clients"][r["client"]] += 1

    # events per server
    downs = defaultdict(list)
    for e in an.events:
        if e["kind"] in ("down", "up", "maint"):
            downs[(e["be"], e["srv"])].append(e)
    nosrv_events = Counter(e["be"] for e in an.events if e["kind"] == "no_server")
    reloads = [e for e in an.events if e["kind"] == "reload"]

    sev_rank = {"error": 0, "warning": 1, "info": 2}
    total = max(len(reqs), 1)

    def add(sev, code, title, text, fix, evidence=None, count=0, be=None, srv=None):
        findings.append(OrderedDict([("severity", sev), ("code", code), ("title", title), ("explanation", text),
                                     ("evidence", evidence or []), ("fix", fix), ("count", count),
                                     ("backend", be), ("server", srv)]))

    for (cause, be, srv), g in sorted(groups.items(), key=lambda kv: -kv[1]["n"]):
        if cause == "app_5xx":
            continue
        title, text, fix = CAUSES[cause]
        st = ", ".join("%s x%d" % (k if k >= 0 else "-", v) for k, v in g["status"].most_common(3))
        codes = ", ".join("%s x%d" % (k, v) for k, v in g["ts"].most_common(3))
        where = be + ("/" + srv if srv not in ("*", "<NOSRV>") else "")
        ev = ["%d requests, %s to %s; status %s; termination %s" % (g["n"], fmt_t(g["first"]), fmt_t(g["last"]),
                                                                   st, codes)]
        named = [(k, v) for k, v in g["servers"].most_common() if not k.startswith("<")]
        if srv == "*" and len(named) > 1:
            ev.append("By server: " + ", ".join("%s (%d)" % kv for kv in named))
        bset = backend_settings(an.cfg, be)
        to = bset["timeouts"]
        fixes = list(fix)
        if cause == "server_timeout":
            ta = pctl(g["Ta"], 0.5)
            ev.append("Total time (Ta) median %s, max %s%s" % (ms(ta), ms(max(g["Ta"]) if g["Ta"] else None),
                                                              ("; timeout server is %s" % ms(to["server"]))
                                                              if to.get("server") else ""))
        if cause in ("server_closed_headers",):
            tr = pctl(g["Tr"], 0.5)
            ev.append("Server time before the close (Tr) median %s" % ms(tr))
            fixes = [fix[0]] if tr is not None and tr < 50 else [fix[1]]
        if cause == "queue_timeout":
            ev.append("Queue wait (Tw) median %s, max %s%s" % (
                ms(pctl(g["Tw"], 0.5)), ms(max(g["Tw"]) if g["Tw"] else None),
                ("; timeout queue is %s" % ms(to["queue"])) if to.get("queue") else
                ("; no timeout queue, so timeout connect (%s) applies" % ms(to["connect"]) if to.get("connect")
                 else "")))
        if cause in ("connect_timeout", "connect_refused"):
            if g["Tc"]:
                ev.append("Connect time (Tc) median %s" % ms(pctl(g["Tc"], 0.5)))
            sv = bset["servers"].get(srv)
            if sv and sv.get("check") and sv.get("inter"):
                ev.append("Health check: inter %s, fall %s, so a dead server is marked DOWN after up to %s" % (
                    ms(sv["inter"]), sv.get("fall") or 3, ms(sv["inter"] * (sv.get("fall") or 3))))
        if cause in ("proxy_denied", "client_timeout_request"):
            ev.append("Top clients: " + ", ".join("%s (%d)" % kv for kv in g["clients"].most_common(3)))
        if cause not in ("client_timeout_request",):
            paths = [p for p in g["paths"].most_common(top) if p[0] != "-"]
            if paths:
                ev.append("Top requests: " + "; ".join("%s (%d)" % kv for kv in paths))
        if cause == "no_server":
            downs_here = [e for (b, s), es in downs.items() if b == be for e in es if e["kind"] in ("down", "maint")]
            if downs_here:
                ev.append("Health checks marked %s DOWN in this log" % ", ".join(sorted(set(
                    "%s/%s" % (be, e["srv"]) for e in downs_here))))
            if nosrv_events.get(be):
                ev.append("HAProxy logged \"backend %s has no server available!\" %d time(s)" % (be, nosrv_events[be]))
        if cause == "connect_refused":
            down_t = [e["t"] for e in downs.get((be, srv), []) if e["kind"] == "down" and e["t"]]
            if down_t and g["first"]:
                lag = [(d - g["first"]).total_seconds() for d in down_t if d >= g["first"]]
                if lag:
                    ev.append("The first refused connection came %d s before the health check marked %s DOWN" % (
                        min(lag), srv))
            if an.cfg and "redispatch" not in " ".join(bset["options"]):
                fixes.append("haproxy.cfg has no `option redispatch` for %s: retries go back to the same dead "
                             "server." % be)
        benign = cause in ("client_aborted_data", "client_timeout_request")
        if benign:
            sev = "warning" if g["n"] >= max(50, total * 0.05) else "info"
        elif cause in ("proxy_denied", "killed_server_down", "client_gave_up_waiting"):
            sev = "warning" if g["n"] >= 10 else "info"
        else:
            sev = "error" if g["n"] >= 10 or g["n"] >= total * 0.01 else "warning"
        if all(k == -1 for k in g["status"]):
            title = re.sub(r"^\d{3}: ", "", title)
            title = title[:1].upper() + title[1:]
        add(sev, cause, "%s (%s)" % (title, where), text, fixes, ev, g["n"], be, srv)

    app = [(k, g) for k, g in groups.items() if k[0] == "app_5xx"]
    for (cause, be, srv), g in sorted(app, key=lambda kv: -kv[1]["n"]):
        st = ", ".join("%d x%d" % kv for kv in g["status"].most_common(3))
        paths = [p for p in g["paths"].most_common(top) if p[0] != "-"]
        add("error" if g["n"] >= 10 else "warning", "app_5xx", "The application itself answered 5xx (%s/%s)" % (be, srv),
            "HAProxy passed these responses through unchanged (termination --): the error is in the application, "
            "not in HAProxy.",
            ["Look up these requests in the application's own error log at the same times."],
            ["%d responses %s, %s to %s" % (g["n"], st, fmt_t(g["first"]), fmt_t(g["last"]))] +
            (["Top requests: " + "; ".join("%s (%d)" % kv for kv in paths)] if paths else []), g["n"], be, srv)

    # queueing that did not time out
    queued = [r for r in reqs if r["Tw"] >= 10 or r["sq"] > 0 or r["bq"] > 0]
    if queued:
        byb = Counter(r["be"] for r in queued)
        for be, n in byb.most_common():
            qs = [r for r in queued if r["be"] == be]
            mx = max(max(r["sq"], r["bq"]) for r in qs)
            tw = [r["Tw"] for r in qs if r["Tw"] >= 0]
            bset = backend_settings(an.cfg, be)
            caps = sorted(set("%s maxconn %s" % (s, v["maxconn"]) for s, v in bset["servers"].items() if v["maxconn"]))
            add("warning" if n >= 20 else "info", "queueing", "Requests queued for a free server slot (%s)" % be,
                "Servers reached their maxconn and requests waited in HAProxy's queue before being sent.",
                ["Raise `maxconn` on the server lines if the application can handle more concurrent requests, "
                 "or add servers.", "Queueing in HAProxy is cheaper than overloading the application: raise "
                 "it step by step and watch response times."],
                ["%d requests queued, max queue %d, queue wait (Tw) median %s, max %s" % (
                    n, mx, ms(pctl(tw, 0.5)), ms(max(tw) if tw else None))] + (["Config: " + ", ".join(caps)]
                                                                            if caps else []), n, be)

    # SYN retransmission signature in connect time
    syn = [r for r in reqs if r["Tc"] >= 900 and any(abs(r["Tc"] - x) <= 150 for x in (1000, 3000, 7000))]
    if len(syn) >= 3:
        bys = Counter("%s/%s" % (r["be"], r["srv"]) for r in syn)
        add("warning", "syn_retransmit", "Connect times of about 1 s or 3 s: lost SYN packets",
            "Linux retransmits an unanswered SYN after 1 s, then 3 s; connect times clustered there mean the "
            "first SYN was dropped (full listen backlog on the server, conntrack table full, or packet loss).",
            ["On the server: check `ss -lnt` Recv-Q against the backlog and raise `net.core.somaxconn` and the "
             "application's listen backlog.", "On the HAProxy host: `dmesg | grep conntrack` for 'table full'."],
            ["%d connections with Tc near 1 s/3 s: %s" % (len(syn), ", ".join("%s (%d)" % kv for kv in
                                                                               bys.most_common(4)))], len(syn))

    # retries
    retried = [r for r in reqs if r["rc"] > 0]
    if retried:
        redis = sum(1 for r in retried if r["redispatch"])
        bys = Counter(r["be"] for r in retried)
        fix = ["Retries hide flaky servers: find out why the first connect failed (see the server findings)."]
        for be in bys:
            bset = backend_settings(an.cfg, be)
            if an.cfg and "redispatch" not in " ".join(bset["options"]):
                fix.append("Add `option redispatch` to %s so the last retry goes to another server." % be)
        add("info" if len(retried) < 20 else "warning", "retries", "Connections retried",
            "HAProxy had to retry the connection to the server%s." % (
                "; %d were redispatched to another server" % redis if redis else ""), fix,
            ["%d requests retried: %s" % (len(retried), ", ".join("%s (%d)" % kv for kv in bys.most_common()))],
            len(retried))

    # health checks and flapping, one finding per backend
    by_be = OrderedDict()
    for (be, srv), es in sorted(downs.items()):
        d = [e for e in es if e["kind"] == "down"]
        if d:
            by_be.setdefault(be, []).append((srv, d))
    for be, items in by_be.items():
        d = [e for _, es in items for e in es]
        srvs = [srv for srv, _ in items]
        reasons = Counter((e["reason"] + (" (%s)" % e["info"] if e["info"] else "")).strip() for e in d)
        flap = any(len(es) >= 3 for _, es in items)
        hint = []
        rs = " ".join(reasons)
        if "Layer4 connection problem" in rs:
            hint.append("Layer4 connection problem: nothing accepted the TCP connection (service stopped, "
                        "crashed or restarting).")
        if "Layer4 timeout" in rs:
            hint.append("Layer4 timeout: the server did not answer the TCP connect (host down, firewall, overload).")
        if "Layer7 wrong status" in rs:
            hint.append("Layer7 wrong status: the health URL answered an error code; check that `option httpchk` "
                        "points at a path that exists and does not need login.")
        if "Layer7 timeout" in rs:
            hint.append("Layer7 timeout: the health URL is slower than `timeout check`; make it cheap (no "
                        "database joins).")
        if "Layer6" in rs:
            hint.append("Layer6 invalid response: TLS mismatch; add `check-ssl verify none` or check the port.")
        if flap:
            hint.append("A server went DOWN 3 times or more (flapping): fix the cause first, then raise "
                        "`fall`/`rise` if checks are too strict.")
        last_left = [e.get("active_left") for e in d if e.get("active_left") is not None]
        evid = []
        for srv, es in items:
            ups = [e for e in downs[(be, srv)] if e["kind"] == "up" and e["t"] and es[0]["t"] and e["t"] > es[0]["t"]]
            evid.append("%s: DOWN %d time(s), first %s%s" % (srv, len(es), fmt_t(es[0]["t"]),
                                                             ", back UP %s" % fmt_t(ups[-1]["t"]) if ups else
                                                             ", not seen UP again in this log"))
        evid.append("Reasons: " + "; ".join("%s x%d" % kv for kv in reasons.most_common(3)))
        if last_left and min(last_left) == 0:
            evid.append("At one point 0 active servers were left in %s" % be)
        add("error" if (last_left and min(last_left) == 0) or flap else "warning", "server_down",
            "Health checks marked %s DOWN in %s" % (", ".join(srvs), be), "HAProxy stopped sending traffic to "
            "these servers while their health checks failed.", hint or ["Check the server at the times shown."],
            evid, len(d), be, ", ".join(srvs))

    for e in an.events:
        if e["kind"] == "connect_failed":
            add("error", "connect_failed", "Connect() failed for backend %s" % e["be"],
                "HAProxy could not open a connection to the servers: %s." % e["reason"],
                ["'no free ports': source port exhaustion; widen `net.ipv4.ip_local_port_range`, enable "
                 "`http-reuse safe`, or add `source` addresses."], [fmt_t(e["t"])], 1, e["be"])
            break
    limits = [e for e in an.events if e["kind"] == "limit"]
    if limits:
        add("error", "connection_limit", "HAProxy reached a connection limit",
            "New connections waited in the kernel or were refused while HAProxy was at its limit.",
            ["Raise the global and frontend `maxconn` (and `ulimit -n`) to what the host can handle; HAProxy "
             "needs about 2 file descriptors per connection."],
            ["%s (%d time(s), first %s)" % (limits[0]["reason"], len(limits), fmt_t(limits[0]["t"]))], len(limits))
    if an.cfg and an.cfg.get("global_maxconn") and reqs:
        peak = max(r["ac"] for r in reqs)
        if peak >= 0.9 * an.cfg["global_maxconn"]:
            add("error", "connection_limit", "Active connections reached the global maxconn",
                "actconn peaked at %d with global maxconn %d." % (peak, an.cfg["global_maxconn"]),
                ["Raise global `maxconn` (and `ulimit -n`)."], [], peak)
    for e in an.events:
        if e["kind"] == "bind_failed":
            add("error", "bind_failed", "HAProxy could not bind a listening socket", e["reason"],
                ["Another process holds the port (`ss -ltnp`), or the address is not on this host."], [], 1)
            break
    if reloads:
        stops = [e for e in reloads if e["reason"] in ("stopped", "stopping")]
        if stops:
            add("info", "reload", "HAProxy was reloaded or restarted",
                "Proxies were stopped and started %d time(s); errors right after a reload often come from a "
                "restart instead of a seamless reload." % len(stops),
                ["Reload with `systemctl reload haproxy` (master-worker) rather than restart, so old processes "
                 "finish their connections."], ["First at %s" % fmt_t(stops[0]["t"])], len(stops))
    if an.conn_errors:
        byf = Counter(e["fe"] for e in an.conn_errors)
        msgs = Counter(e["msg"] for e in an.conn_errors)
        ips = len(set(e["client"] for e in an.conn_errors))
        add("warning" if len(an.conn_errors) >= 50 else "info", "tls_handshake", "TLS handshake failures",
            "Clients connected and failed the TLS handshake: old clients without a common protocol or cipher, "
            "scanners, or a certificate the client rejects.",
            ["Many addresses and 'no shared cipher' or 'unsupported protocol': check `ssl-default-bind-options` "
             "and ciphers against the clients you must support.", "A few addresses: scanners, ignore."],
            ["%d failures from %d addresses: %s" % (len(an.conn_errors), ips, "; ".join(
                "%s x%d" % kv for kv in msgs.most_common(3)))] + ["By frontend: " + ", ".join(
                    "%s (%d)" % kv for kv in byf.most_common(3))], len(an.conn_errors))

    # config checks that matter for what the log shows
    if an.cfg:
        for sec in an.cfg["sections"].values():
            if sec["kind"] not in ("backend", "listen"):
                continue
            bset = backend_settings(an.cfg, sec["name"])
            nocheck = [s for s, v in bset["servers"].items() if not v["check"]]
            if nocheck and len(bset["servers"]) > 1:
                failed = sum(g["n"] for (c, b, sv), g in groups.items() if b == sec["name"] and sv in nocheck and
                             c in ("connect_refused", "connect_timeout"))
                add("error" if failed else "warning", "no_health_check",
                    "Servers without health checks in %s" % sec["name"],
                    "Without `check`, HAProxy keeps sending users to a dead server until the connect fails.",
                    ["Add `check` (and `option httpchk GET /health` for HTTP) to: " + ", ".join(nocheck)],
                    ["%d requests in this log failed to connect to these servers" % failed] if failed else [],
                    len(nocheck), sec["name"])

    # stats CSV, one finding for the snapshot
    stat_lines, stat_down = [], False
    for r in an.stats:
        name = "%s/%s" % (r.get("pxname"), r.get("svname"))
        st = (r.get("status") or "").upper()
        evid = []
        if st.startswith("DOWN") or st.startswith("MAINT"):
            evid.append("status %s, last check %s %s" % (st, r.get("check_status", ""), r.get("last_chk", "")))
        try:
            smax, slim = int(r.get("smax") or 0), int(r.get("slim") or 0)
            qmax = int(r.get("qmax") or 0)
            chkdown = int(r.get("chkdown") or 0)
            econ, eresp = int(r.get("econ") or 0), int(r.get("eresp") or 0)
        except ValueError:
            continue
        if slim and smax >= slim:
            evid.append("sessions reached maxconn (smax %d = slim %d), queue max %d" % (smax, slim, qmax))
        if chkdown >= 3:
            evid.append("went DOWN %d times since start (chkdown)" % chkdown)
        if econ or eresp:
            evid.append("connection errors %d, response errors %d" % (econ, eresp))
        if evid:
            stat_down = stat_down or st.startswith("DOWN")
            stat_lines.append("%s: %s" % (name, "; ".join(evid)))
    if stat_lines:
        add("error" if stat_down else "warning", "stats", "Servers needing attention in the `show stat` snapshot",
            "Counters since the last restart, from the stats socket.",
            ["Match each server with the log findings above; `chkdown` and `econ` that keep growing mean the "
             "problem is still there."], stat_lines, len(stat_lines))

    findings.sort(key=lambda f: (sev_rank[f["severity"]], -f["count"]))

    backends = []
    fronts = set(r["fe"] for r in reqs)
    for be in sorted(set(r["be"] for r in reqs)):
        rs = [r for r in reqs if r["be"] == be]
        ok = [r["Tr"] for r in rs if r["Tr"] >= 0]
        b5 = sum(1 for r in rs if 500 <= r["status"] < 600)
        backends.append(OrderedDict([("backend", be + (" (answered by the frontend)" if be in fronts else "")),
                                     ("requests", len(rs)), ("5xx", b5),
                                     ("5xx_pct", round(100.0 * b5 / len(rs), 2) if rs else 0),
                                     ("Tr_p50", pctl(ok, 0.5)), ("Tr_p95", pctl(ok, 0.95)),
                                     ("max_queue", max(max(r["sq"], r["bq"]) for r in rs)),
                                     ("retries", sum(1 for r in rs if r["rc"] > 0))]))
    minute = Counter()
    for r in http:
        if r["t"] and 500 <= r["status"] < 600:
            minute[r["t"].strftime("%Y-%m-%d %H:%M")] += 1
    bursts = [OrderedDict([("minute", k), ("5xx", v)]) for k, v in sorted(minute.items(), key=lambda kv: -kv[1])[:8]]
    bursts.sort(key=lambda b: b["minute"])
    term = [OrderedDict([("code", k), ("count", v), ("meaning", explain_ts(k))]) for k, v in ts_count.most_common()]
    verdict = make_verdict(findings, len(reqs), n5)
    return OrderedDict([
        ("files", an.files), ("lines", an.lines), ("requests", len(reqs)),
        ("period", [fmt_t(min(times)), fmt_t(max(times))] if times else None),
        ("status", OrderedDict((str(k), v) for k, v in sorted(status.items()))), ("5xx", n5),
        ("5xx_pct", round(100.0 * n5 / len(http), 2) if http else 0),
        ("verdict", verdict), ("findings", findings), ("termination_states", term), ("backends", backends),
        ("bursts_5xx", bursts), ("other_alerts", [OrderedDict([("line", k), ("count", v)])
                                                  for k, v in an.other_alerts.most_common(5)])])


def make_verdict(findings, n, n5):
    main = [f for f in findings if f["severity"] in ("error", "warning")]
    if not main:
        if n:
            return "No HAProxy-side problems: %d requests, %d 5xx." % (n, n5)
        return "No problems found in what was given."
    f = main[0]
    s = f["title"]
    if f["count"]:
        s += " - %d occurrence(s)" % f["count"]
    others = [x["title"] for x in main[1:3]]
    return s + "." + (" Also: " + "; ".join(others) + "." if others else "")


def to_markdown(res, top):
    out = ["# HAProxy log analysis", "", "**Verdict:** " + res["verdict"], ""]
    files = ", ".join("%s (%s, %d)" % (f["file"].split("/")[-1], f["type"], f["records"]) for f in res["files"])
    if res["requests"]:
        out.append("Read %s. %d requests or connections from %s to %s%s." % (
            files, res["requests"], res["period"][0] if res["period"] else "-", res["period"][1] if res["period"]
            else "-", ("; 5xx: %d (%s%%)" % (res["5xx"], res["5xx_pct"])) if res["status"] else
            " (TCP mode, no HTTP status)"))
    else:
        out.append("Read %s. No request lines (only events, stats or config)." % files)
    if res["findings"]:
        out += ["", "## Findings", ""]
        for i, f in enumerate(res["findings"], 1):
            out.append("### %d. [%s] %s" % (i, f["severity"], f["title"]))
            out.append("")
            out.append(f["explanation"])
            out.append("")
            for e in f["evidence"]:
                out.append("- " + e)
            if f["evidence"]:
                out.append("")
            out.append("Fix:")
            out.append("")
            for x in f["fix"]:
                out.append("- " + x)
            out.append("")
    if res["termination_states"]:
        out += ["## Termination states", "", "| Code | Count | Meaning |", "|---|---:|---|"]
        for t in res["termination_states"]:
            out.append("| `%s` | %d | %s |" % (t["code"], t["count"], t["meaning"]))
        out.append("")
    if res["backends"]:
        out += ["## Backends", "", "| Backend | Requests | 5xx | 5xx % | Tr p50 | Tr p95 | Max queue | Retried |",
                "|---|---:|---:|---:|---:|---:|---:|---:|"]
        for b in res["backends"]:
            out.append("| %s | %d | %d | %s | %s | %s | %d | %d |" % (b["backend"], b["requests"], b["5xx"],
                                                                     b["5xx_pct"], ms(b["Tr_p50"]), ms(b["Tr_p95"]),
                                                                     b["max_queue"], b["retries"]))
        out.append("")
    if res["bursts_5xx"]:
        out += ["## Minutes with the most 5xx", "", "| Minute | 5xx |", "|---|---:|"]
        for b in res["bursts_5xx"]:
            out.append("| %s | %d |" % (b["minute"], b["5xx"]))
        out.append("")
    if res["other_alerts"]:
        out += ["## Other HAProxy alerts and warnings", ""]
        for a in res["other_alerts"]:
            out.append("- %s (x%d)" % (a["line"], a["count"]))
        out.append("")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Explain HAProxy 502/503/504 errors from its logs.")
    ap.add_argument("files", nargs="+", help="HAProxy log files (.gz ok), optionally haproxy.cfg and show stat CSV")
    ap.add_argument("--top", type=int, default=5, help="top requests/clients to list per finding")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        res = analyse(args.files, args.top)
    except InputError as e:
        print(str(e), file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2, default=str) if args.json else to_markdown(res, args.top))
    return 1 if any(f["severity"] in ("error", "warning") for f in res["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
