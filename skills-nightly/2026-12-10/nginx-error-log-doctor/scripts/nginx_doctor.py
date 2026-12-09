#!/usr/bin/env python3
"""Explain nginx 502, 504, 499, 413 and 403 errors from error.log, with the access log and config as backup.

Reads nginx error.log lines (plain, gzipped, or with a docker/journald prefix), `nginx -t` output, an
optional access log (combined format, extra timing fields, or JSON) and an optional `nginx -T` dump.
Groups errors by cause and upstream, shows when they happened, and gives the directive or backend fix.

Usage:
  nginx_doctor.py error.log [access.log] [--config nginx-T.txt] [--json] [--top 10]
Exit codes: 0 nothing that breaks requests, 1 findings that cause errors for users, 2 unreadable input.
"""
import argparse
import datetime
import difflib
import gzip
import json
import os
import re
import sys
from collections import Counter, OrderedDict, defaultdict

SEV = {"error": 0, "warning": 1, "info": 2}
MONTHS = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov",
                                       "Dec"], 1)}

ERR_RX = re.compile(r"(\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}) \[(debug|info|notice|warn|error|crit|alert|emerg)\] "
                    r"(\d+)#(\d+): (?:\*(\d+) )?(.*)$")
TEST_RX = re.compile(r"nginx: \[(warn|error|crit|alert|emerg)\] (.*)$")
CTX_RX = re.compile(r'(client|server|request|upstream|host|referrer|subrequest): ("(?:[^"\\]|\\.)*"|[^,]*)')
ACCESS_RX = re.compile(r'^(\S+) \S+ (\S+) \[([^\]]+)\] "((?:[^"\\]|\\.)*)" (\d{3}) (\d+|-)'
                       r'(?: "((?:[^"\\]|\\.)*)" "((?:[^"\\]|\\.)*)")?(.*)$')
KV_RX = re.compile(r'(\w+)[=:]"?([\d.,\s:-]+|-)"?')

TO = r"\(110: (?:Connection|Operation) timed out\)"
CONNECT_ERRNO = {"111": "Connection refused", "2": "No such file or directory", "13": "Permission denied",
                 "11": "Resource temporarily unavailable", "113": "No route to host", "101": "Network is unreachable",
                 "99": "Cannot assign requested address"}

# id, regex, severity, status, title
RULES = [
    ("read_timeout", TO + r" while reading response header from upstream", "error", "504",
     "Backend too slow: no response headers before {p}_read_timeout"),
    ("read_body_timeout", TO + r" while reading upstream", "error", "504",
     "Backend stalled in the middle of a response ({p}_read_timeout between two reads)"),
    ("connect_timeout", TO + r" while connecting to upstream", "error", "504",
     "Backend did not accept the connection in time ({p}_connect_timeout)"),
    ("send_timeout", TO + r" while sending request to upstream", "error", "504",
     "Backend did not read the request body in time ({p}_send_timeout)"),
    ("socket_missing", r"connect\(\) to unix:\S+ failed \(2: No such file or directory\)", "error", "502",
     "Unix socket does not exist: backend not running or wrong socket path"),
    ("socket_permission", r"connect\(\) to unix:\S+ failed \(13: Permission denied\)", "error", "502",
     "nginx may not open the backend's unix socket"),
    ("socket_backlog", r"connect\(\) to unix:\S+ failed \(11: Resource temporarily unavailable\)", "error", "502",
     "Backend socket queue full: every worker is busy"),
    ("refused", r"\(111: Connection refused\) while connecting to upstream", "error", "502",
     "Backend refused the connection: nothing listening on that address"),
    ("selinux_connect", r"connect\(\) to (?!unix:)\S+ failed \(13: Permission denied\) while connecting to upstream",
     "error", "502", "Outgoing connection blocked (SELinux or a firewall), not the backend"),
    ("no_route", r"\((?:113: No route to host|101: Network is unreachable)\) while connecting to upstream", "error",
     "502", "No network path to the backend"),
    ("addr_unavailable", r"\(99: Cannot assign requested address\) while connecting to upstream", "error", "502",
     "Out of local ports: a new TCP connection for every request"),
    ("premature_close", r"upstream prematurely closed connection while reading (?:response header from )?upstream",
     "error", "502", "Backend closed the connection without a full response"),
    ("reset", r"(?:recv|readv|read|writev|send)\(\) failed \((?:104: Connection reset by peer|32: Broken pipe)\) "
              r"while (?:reading (?:response header from )?upstream|sending request to upstream)", "error", "502",
     "Backend reset the connection"),
    ("too_big_header", r"upstream sent too big header while reading response header from upstream", "error", "502",
     "Backend response headers bigger than {p}_buffer_size"),
    ("no_live_upstreams", r"no live upstreams while connecting to upstream", "error", "502",
     "Every server in the upstream block is marked down"),
    ("invalid_header", r"upstream sent (?:invalid header|no valid HTTP/1\.0 header|invalid status|invalid chunked)",
     "error", "502", "Backend does not answer in the protocol nginx expects"),
    ("duplicate_header", r'upstream sent duplicate header line|upstream sent "Content-Length" and '
                         r'"Transfer-Encoding"', "error", "502", "Backend sent conflicting length headers"),
    ("upstream_ssl", r"(?:SSL_do_handshake\(\) failed|peer closed connection in SSL handshake).* while SSL "
                     r"handshaking to upstream", "error", "502", "TLS handshake to the HTTPS backend failed"),
    ("upstream_cert", r"upstream SSL certificate (?:verify error|does not match)", "error", "502",
     "Backend certificate not trusted by proxy_ssl_verify"),
    ("rewrite_cycle", r"rewrite or internal redirection cycle", "error", "500",
     "try_files or rewrite loops back to itself"),
    ("worker_connections", r"worker_connections are not enough", "error", "500",
     "nginx ran out of worker_connections"),
    ("too_many_files", r"\(24: Too many open files\)", "error", "500", "nginx hit its open file limit"),
    ("disk_full", r"\(28: No space left on device\)", "error", "500", "Disk full: nginx cannot write temp files or logs"),
    ("php_fatal", r'FastCGI sent in stderr: "PHP message: PHP (?:Fatal error|Parse error)', "error", "500",
     "PHP fatal error in the application"),
    ("primary_script", r"Primary script unknown", "warning", "404",
     "PHP-FPM cannot find the script nginx asked for (SCRIPT_FILENAME)"),
    ("body_too_large", r"client intended to send too large body: \d+ bytes", "warning", "413",
     "Upload bigger than client_max_body_size"),
    ("limit_req", r'limiting requests, excess: [\d.]+ by zone "[^"]+"', "warning", "503",
     "Rejected by limit_req rate limiting"),
    ("limit_conn", r'limiting connections by zone "[^"]+"', "warning", "503", "Rejected by limit_conn"),
    ("dir_forbidden", r'directory index of "[^"]+" is forbidden', "warning", "403",
     "Directory without an index file"),
    ("file_forbidden", r'(?:"[^"]+" is forbidden|open\(\) "[^"]+" failed) \(13: Permission denied\)', "warning",
     "403", "nginx may not read the file (permissions or SELinux)"),
    ("upstream_disabled", r"upstream server temporarily disabled", "warning", "-",
     "Backend server marked down after max_fails"),
    ("temp_file_upstream", r"an upstream response is buffered to a temporary file", "info", "-",
     "Large responses written to disk ({p}_buffers too small)"),
    ("temp_file_body", r"a client request body is buffered to a temporary file", "info", "-",
     "Request bodies written to disk (client_body_buffer_size)"),
    ("static_404", r'open\(\) "[^"]+" failed \(2: No such file or directory\)', "info", "404",
     "Static file not found"),
    ("client_closed", r"client (?:prematurely )?closed connection|epoll_wait\(\) reported that client prematurely "
                      r"closed connection|client timed out \(110", "info", "499", "Client gave up or went away"),
    ("send_to_client", r"\((?:32: Broken pipe|104: Connection reset by peer)\) while sending (?:to client|response "
                       r"to client)", "info", "-", "Client disconnected while nginx was sending the response"),
    ("tls_noise", r"SSL_do_handshake\(\) failed|SSL_read\(\) failed|client sent plain HTTP request to HTTPS port|"
                  r"peer closed connection in SSL handshake|client sent invalid", "info", "400",
     "Bad TLS or HTTP from clients (usually scanners and bots)"),
    ("host_not_found", r'host not found in upstream "[^"]+"', "error", "-",
     "Upstream host name does not resolve when nginx starts"),
    ("no_resolver", r"no resolver defined to resolve", "error", "502", "proxy_pass with a variable but no resolver"),
    ("bind_failed", r"bind\(\) to \S+ failed \(98: Address already in use\)", "error", "-",
     "Another process already listens on nginx's port"),
    ("cert_load", r'cannot load certificate(?: key)? "[^"]+"', "error", "-", "Certificate or key file unreadable"),
    ("server_names_hash", r"could not build server_names_hash", "error", "-",
     "server_names_hash_bucket_size too small for a long server_name"),
    ("unknown_directive", r'unknown directive "[^"]+"', "error", "-", "Typo or module not loaded in the config"),
]
COMPILED = [(i, re.compile(rx), sev, st, title) for i, rx, sev, st, title in RULES]
CONFIG_KINDS = {"host_not_found", "no_resolver", "bind_failed", "cert_load", "server_names_hash", "unknown_directive"}
PREFIX = {"http": "proxy", "https": "proxy", "fastcgi": "fastcgi", "uwsgi": "uwsgi", "grpc": "grpc",
          "grpcs": "grpc", "scgi": "scgi"}
CRITICAL = {"error", "crit", "alert", "emerg"}
KNOWN = ["listen", "server_name", "root", "alias", "index", "location", "try_files", "return", "rewrite", "include",
         "add_header", "proxy_pass", "proxy_set_header", "proxy_read_timeout", "proxy_connect_timeout",
         "proxy_send_timeout", "proxy_buffering", "proxy_buffer_size", "proxy_buffers", "proxy_http_version",
         "proxy_redirect", "proxy_next_upstream", "proxy_ssl_server_name", "fastcgi_pass", "fastcgi_param",
         "fastcgi_read_timeout", "fastcgi_buffer_size", "fastcgi_buffers", "fastcgi_index", "uwsgi_pass", "grpc_pass",
         "client_max_body_size", "client_body_buffer_size", "keepalive", "keepalive_timeout", "upstream", "server",
         "ssl_certificate", "ssl_certificate_key", "ssl_protocols", "ssl_ciphers", "limit_req", "limit_req_zone",
         "limit_conn", "limit_conn_zone", "access_log", "error_log", "log_format", "gzip", "gzip_types", "expires",
         "resolver", "set", "if", "map", "geo", "allow", "deny", "auth_basic", "auth_basic_user_file", "sendfile",
         "tcp_nopush", "worker_processes", "worker_connections", "worker_rlimit_nofile", "events", "http", "user",
         "default_type", "types", "charset", "autoindex", "internal", "error_page", "real_ip_header",
         "set_real_ip_from", "server_tokens", "http2", "load_module"]
DOCKER_PREFIX = re.compile(r"^[\w.-]+\s+\|\s?")


class InputError(Exception):
    pass


# ------------------------------------------------------------------ reading

def read_lines(path):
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
    return raw.decode("utf-8", "replace").splitlines()


def sniff(lines):
    """Return 'error', 'access', 'config' or None."""
    sample = [l for l in lines[:400] if l.strip()]
    if not sample:
        return None
    if sum(1 for l in sample if ERR_RX.search(l) or TEST_RX.search(l)) >= max(1, len(sample) // 10):
        return "error"
    if any(l.startswith("# configuration file ") for l in sample) or \
            sum(1 for l in sample if re.match(r"\s*(server|location|upstream|http|events)\b[^;]*\{", l)) >= 1:
        return "config"
    acc = 0
    for l in sample:
        s = l.strip()
        if ACCESS_RX.match(s):
            acc += 1
        elif s.startswith("{") and '"status"' in s:
            acc += 1
    if acc >= max(1, len(sample) // 3):
        return "access"
    return None


def parse_ctx(rest):
    i = rest.find(", client: ")
    if i < 0:
        i = rest.find(", server: ")
    if i < 0:
        return rest, {}
    msg, tail = rest[:i], rest[i + 2:]
    ctx = {}
    for m in CTX_RX.finditer(tail):
        v = m.group(2).strip()
        if v.startswith('"') and v.endswith('"'):
            v = v[1:-1]
        ctx.setdefault(m.group(1), v)
    return msg, ctx


def parse_error_log(lines):
    events, other, access = [], 0, []
    for line in lines:
        m = ERR_RX.search(line)
        if m:
            ts = datetime.datetime.strptime(m.group(1), "%Y/%m/%d %H:%M:%S")
            msg, ctx = parse_ctx(m.group(6))
            events.append({"time": ts, "level": m.group(2), "msg": msg, "ctx": ctx, "line": line.strip()})
            continue
        m = TEST_RX.search(line)
        if m:
            events.append({"time": None, "level": m.group(1), "msg": m.group(2), "ctx": {}, "line": line.strip()})
            continue
        stripped = DOCKER_PREFIX.sub("", line.strip())
        if ACCESS_RX.match(stripped):
            access.append(stripped)
        elif line.strip():
            other += 1
    return events, other, access


def parse_access_time(s):
    m = re.match(r"(\d{2})/(\w{3})/(\d{4}):(\d{2}):(\d{2}):(\d{2})", s or "")
    if m and m.group(2) in MONTHS:
        return datetime.datetime(int(m.group(3)), MONTHS[m.group(2)], int(m.group(1)), int(m.group(4)),
                                 int(m.group(5)), int(m.group(6)))
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})", s or "")
    if m:
        return datetime.datetime(*[int(x) for x in m.groups()])
    return None


def num(v):
    """Sum of the numbers in an nginx timing field such as '0.004, 0.120 : 1.0' or '-'."""
    if v is None:
        return None
    vals = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", str(v))]
    return round(sum(vals), 3) if vals else None


def parse_access_log(lines):
    reqs = []
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if s.startswith("{"):
            try:
                d = json.loads(s)
            except ValueError:
                continue
            req = d.get("request") or "%s %s" % (d.get("request_method", "GET"), d.get("request_uri") or d.get("uri", ""))
            try:
                status = int(d.get("status"))
            except (TypeError, ValueError):
                continue
            reqs.append({"time": parse_access_time(d.get("time_iso8601") or d.get("time_local") or d.get("time")),
                         "request": req, "status": status, "rt": num(d.get("request_time")),
                         "urt": num(d.get("upstream_response_time")), "upstream": d.get("upstream_addr")})
            continue
        m = ACCESS_RX.match(s)
        if not m:
            continue
        tail = m.group(9) or ""
        kv = {k.lower(): v for k, v in KV_RX.findall(tail)}
        rt = num(kv.get("rt") or kv.get("request_time"))
        urt = num(kv.get("urt") or kv.get("upstream_response_time"))
        if rt is None and urt is None:
            bare = re.findall(r'(?<![\w=.])"?(\d+\.\d+|-)"?(?=\s|$)', tail)
            if bare:
                rt = num(bare[0])
                urt = num(bare[1]) if len(bare) > 1 else None
        reqs.append({"time": parse_access_time(m.group(3)), "request": m.group(4), "status": int(m.group(5)),
                     "rt": rt, "urt": urt, "upstream": kv.get("ua") or kv.get("upstream_addr")})
    return reqs


DIRECTIVES = ["proxy_read_timeout", "proxy_connect_timeout", "proxy_send_timeout", "fastcgi_read_timeout",
              "fastcgi_connect_timeout", "fastcgi_send_timeout", "uwsgi_read_timeout", "grpc_read_timeout",
              "client_max_body_size", "proxy_buffer_size", "proxy_buffers", "fastcgi_buffer_size", "fastcgi_buffers",
              "uwsgi_buffer_size", "worker_connections", "worker_rlimit_nofile", "keepalive", "keepalive_timeout",
              "proxy_http_version", "proxy_set_header", "resolver", "limit_req", "limit_req_zone", "proxy_pass",
              "fastcgi_pass", "uwsgi_pass", "grpc_pass", "server", "proxy_next_upstream", "proxy_ssl_server_name"]


def parse_config(lines):
    """Very small nginx config reader: directive -> list of (args, file, line, block path)."""
    conf = defaultdict(list)
    fname, lineno, stack = "nginx.conf", 0, []
    for raw in lines:
        m = re.match(r"# configuration file (.+?):\s*$", raw)
        if m:
            fname, lineno = m.group(1), 0
            continue
        lineno += 1
        line = re.sub(r"(^|\s)#.*$", "", raw).strip()
        if not line:
            continue
        for part in re.findall(r"[^;{}]+[;{]|\}", line):
            part = part.strip()
            if part == "}":
                if stack:
                    stack.pop()
                continue
            words = part[:-1].split()
            if not words:
                continue
            if part.endswith("{"):
                stack.append(words[0] + (" " + words[1] if len(words) > 1 else ""))
                continue
            if words[0] in DIRECTIVES:
                conf[words[0]].append({"args": words[1:], "file": fname, "line": lineno, "block": list(stack)})
    return conf


# ------------------------------------------------------------------ helpers

def norm_path(request):
    parts = (request or "").split()
    if len(parts) >= 2:
        method, path = parts[0], parts[1]
    else:
        method, path = "", parts[0] if parts else "-"
    path = path.split("?")[0]
    path = re.sub(r"/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?=/|$)", "/:uuid",
                  path)
    path = re.sub(r"/[0-9a-fA-F]{24,}(?=/|$)", "/:hex", path)
    path = re.sub(r"/\d+(?=/|$)", "/:id", path)
    path = re.sub(r"/\d+-[a-z0-9-]+(?=/|$)", "/:id-slug", path)
    path = re.sub(r"/(?=[A-Za-z0-9_]*\d)(?=[A-Za-z0-9_]*[A-Za-z])[A-Za-z0-9_]{20,}(?=/|$)", "/:token", path)
    return (method + " " + path).strip()


def upstream_of(ctx, msg):
    u = ctx.get("upstream", "")
    m = re.search(r"connect\(\) to (unix:\S+?)(?: failed|$)", msg)
    if m:
        return m.group(1).rstrip(":")
    if not u:
        m = re.search(r"connect\(\) to (\S+) failed", msg)
        return m.group(1) if m else ""
    m = re.match(r"(\w+)://(unix:[^:]+|\[[^\]]+\](?::\d+)?|[^/]+)", u)
    if m:
        return "%s://%s" % (m.group(1), m.group(2))
    return u


def scheme_prefix(upstream):
    m = re.match(r"(\w+)://", upstream or "")
    if m:
        return PREFIX.get(m.group(1), "proxy")
    if (upstream or "").startswith("unix:") and "php" in upstream:
        return "fastcgi"
    return "proxy"


def fmt_time(t):
    return t.strftime("%Y-%m-%d %H:%M:%S") if t else "-"


def span_text(first, last):
    if not first:
        return "-"
    if first.date() == last.date():
        return "%s to %s" % (first.strftime("%Y-%m-%d %H:%M:%S"), last.strftime("%H:%M:%S"))
    return "%s to %s" % (fmt_time(first), fmt_time(last))


def pct(values, p):
    v = sorted(values)
    if not v:
        return None
    k = max(0, min(len(v) - 1, int(round(p / 100.0 * len(v) + 0.5)) - 1))
    return v[k]


def conf_value(conf, name):
    items = conf.get(name) or []
    return items


def conf_text(conf, name, default):
    items = conf_value(conf, name)
    if not items:
        return "not set (default %s)" % default
    vals = sorted(set(" ".join(i["args"]) for i in items))
    where = "%s:%d" % (items[0]["file"], items[0]["line"])
    return "%s (%s%s)" % (", ".join(vals), where, ", and %d more" % (len(items) - 1) if len(items) > 1 else "")


def to_seconds(v):
    m = re.match(r"^(\d+)(ms|s|m|h)?$", v or "")
    if not m:
        return None
    n = int(m.group(1))
    return {"ms": n / 1000.0, "s": n, None: n, "m": n * 60, "h": n * 3600}[m.group(2)]


def to_bytes(v):
    m = re.match(r"^(\d+)([kKmMgG])?$", v or "")
    if not m:
        return None
    return int(m.group(1)) * {"k": 1024, "m": 1024 ** 2, "g": 1024 ** 3, None: 1}[(m.group(2) or "").lower() or None]


def human_bytes(n):
    for unit, size in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if n >= size:
            return "%.1f %s" % (n / float(size), unit)
    return "%d bytes" % n


# ------------------------------------------------------------------ analysis

def classify(ev):
    for rid, rx, sev, status, title in COMPILED:
        if rx.search(ev["msg"]):
            return rid, sev, status, title
    lvl = ev["level"]
    if lvl in CRITICAL:
        return "other", "warning" if lvl == "error" else "error", "-", "Other nginx %s messages" % lvl
    return None


def template(msg):
    t = re.sub(r'"[^"]*"', '"..."', msg)
    t = re.sub(r"\b\d+(\.\d+)*\b", "N", t)
    return t[:160]


def build_groups(events):
    groups = OrderedDict()
    for ev in events:
        c = classify(ev)
        if not c:
            continue
        rid, sev, status, title = c
        ups = upstream_of(ev["ctx"], ev["msg"])
        key_extra = ups
        if rid in ("static_404", "dir_forbidden", "file_forbidden"):
            m = re.search(r'"([^"]+)"', ev["msg"])
            key_extra = os.path.dirname(m.group(1)) if m else ""
        elif rid in ("limit_req", "limit_conn"):
            m = re.search(r'zone "([^"]+)"', ev["msg"])
            key_extra = m.group(1) if m else ""
        elif rid == "other":
            key_extra = template(ev["msg"])
        elif rid in CONFIG_KINDS:
            key_extra = ev["msg"]
        key = (rid, key_extra, ev["ctx"].get("server", "") if rid not in CONFIG_KINDS else "")
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"kind": rid, "severity": sev, "status": status, "title": title, "upstream": ups,
                               "detail_key": key_extra, "server": key[2], "count": 0, "first": None, "last": None,
                               "paths": Counter(), "minutes": Counter(), "clients": Counter(), "examples": [],
                               "messages": []}
        g["count"] += 1
        t = ev["time"]
        if t:
            g["first"] = t if g["first"] is None or t < g["first"] else g["first"]
            g["last"] = t if g["last"] is None or t > g["last"] else g["last"]
            g["minutes"][t.replace(second=0)] += 1
        if ev["ctx"].get("request"):
            g["paths"][norm_path(ev["ctx"]["request"])] += 1
        if ev["ctx"].get("client"):
            g["clients"][ev["ctx"]["client"]] += 1
        if len(g["examples"]) < 2:
            g["examples"].append(ev["line"][:400])
        if len(g["messages"]) < 50:
            g["messages"].append(ev["msg"])
    return list(groups.values())


def pattern_text(g):
    """Burst or ongoing, from the per-minute counts."""
    if not g["first"]:
        return ""
    if g["count"] == 1 or g["first"] == g["last"]:
        return "at %s" % fmt_time(g["first"])
    dur = (g["last"] - g["first"]).total_seconds() / 60.0
    peak_min, peak = max(g["minutes"].items(), key=lambda kv: kv[1])
    if g["count"] >= 5 and dur <= 10:
        mins = max(1, int(round(dur)))
        return "a burst of %d in %d minute%s (%s), then nothing" % (
            g["count"], mins, "" if mins == 1 else "s", span_text(g["first"], g["last"]))
    if g["count"] >= 10 and peak >= max(5, g["count"] * 0.4):
        return "spread over %s, with a peak of %d in the minute starting %s" % (
            span_text(g["first"], g["last"]), peak, peak_min.strftime("%H:%M"))
    return "spread over %s" % span_text(g["first"], g["last"])


def advise(g, conf, acc):
    """Return (why, fix list, extra notes) for one group."""
    k, ups = g["kind"], g["upstream"]
    p = scheme_prefix(ups)
    have_conf = conf is not None
    why, fix = "", []
    msg0 = g["messages"][0] if g["messages"] else ""
    paths = ", ".join("%s (%d)" % kv for kv in g["paths"].most_common(3))
    if k in ("read_timeout", "read_body_timeout"):
        directive = "%s_read_timeout" % p
        cur = conf_text(conf, directive, "60s") if have_conf else None
        why = ("nginx waited %s for %s and gave up%s. The slow part is the backend, not nginx." % (
            "for the first response byte" if k == "read_timeout" else "between two reads of the response body",
            ups or "the backend", " on " + paths if paths else ""))
        if cur:
            why += " %s is %s." % (directive, cur)
        if acc and acc.get("timeout_cut"):
            why += " The access log shows these requests ending at %.1f s, which is that timeout." % acc["timeout_cut"]
        fix = ["Find out why %s is slow: check the backend's own log and slow-query log for the same minutes, and "
               "time the request directly against the backend (curl -w '%%{time_total}' http://<backend>/<path>)."
               % (paths.split(" (")[0] if paths else "the endpoint"),
               "Only for endpoints that are slow on purpose (reports, exports, uploads), raise the timeout in that "
               "location alone: location /api/reports/ { %s 300s; }. Raising it everywhere hides the next slow "
               "query and ties up connections." % directive]
        if k == "read_body_timeout":
            fix.append("For streaming responses (Server-Sent Events, long polling) also set proxy_buffering off; "
                       "and keep the stream alive with a heartbeat shorter than %s." % directive)
        if p == "fastcgi":
            fix.append("For PHP-FPM, request_terminate_timeout and max_execution_time must be at least as long as "
                       "fastcgi_read_timeout, or PHP kills the request first (that shows up as a 502 instead).")
    elif k == "connect_timeout":
        why = ("The TCP connection to %s did not complete within %s_connect_timeout (default 60s, often set to a few "
               "seconds). The backend's accept queue is full, the host is overloaded, or a firewall drops packets "
               "silently." % (ups or "the backend", p))
        fix = ["Check the backend host is up and its listen queue: ss -ltn 'sport = :<port>' (Recv-Q near Send-Q "
               "means the queue is full).",
               "If the backend is saturated, add workers or servers; if it is a firewall drop, open the port from "
               "the nginx host (a refused connection is faster to diagnose than a drop)."]
    elif k == "send_timeout":
        why = "The backend stopped reading the request body (slow upload handling or a stuck worker)."
        fix = ["Check the backend for blocked workers during these minutes; raise %s_send_timeout only for the "
               "upload location." % p]
    elif k == "refused":
        why = "Nothing accepted connections on %s." % (ups or "the backend address")
        notes = []
        if "[::1]" in ups:
            notes.append("The upstream is [::1] (IPv6 localhost): \"localhost\" resolved to IPv6 but the backend "
                         "listens on 127.0.0.1 only. Use proxy_pass http://127.0.0.1:<port> or make the backend "
                         "listen on both.")
        pat = pattern_text(g)
        if notes:
            why += " The address is IPv6 localhost, so the backend is most likely running but listening on IPv4 only."
            fix = notes + ["Check with ss -ltnp | grep <port>: 127.0.0.1:<port> without [::1]:<port> confirms it.",
                           "Inside Docker, 127.0.0.1 and ::1 are the nginx container itself: use the backend "
                           "service name (proxy_pass http://<service>:<port>)."]
        elif pat.startswith("a burst"):
            why += " It was %s: that is what a backend restart or deploy looks like." % pat
            fix = ["Make deploys seamless: run two backend instances in the upstream block and restart them one at "
                   "a time, or start the new process before stopping the old one.",
                   "Keep proxy_next_upstream error timeout; (the default) so nginx retries the other server for "
                   "idempotent requests."]
        else:
            why += " It happened throughout (%s), so the backend is down or crashing repeatedly." % pat
            fix = ["Check the backend service: systemctl status <service> or docker ps -a; look for restarts and "
                   "OOM kills (dmesg -T | grep -i 'killed process').",
                   "Check the port and address it really listens on: ss -ltnp | grep <port>.",
                   "Inside Docker, 127.0.0.1 is the nginx container itself: use the backend service name."]
    elif k == "socket_missing":
        sock = ups.replace("unix:", "")
        why = "%s does not exist when nginx connects." % sock
        fix = ["Check the backend is running (for PHP: systemctl status php*-fpm) and that the socket path in "
               "fastcgi_pass/proxy_pass matches the backend's listen setting exactly, including the PHP version in "
               "the name (php8.1-fpm.sock vs php8.3-fpm.sock after an upgrade)."]
    elif k == "socket_permission":
        why = "The nginx worker user cannot open %s." % ups.replace("unix:", "")
        fix = ["In the PHP-FPM pool set listen.owner and listen.group to the nginx user (www-data or nginx) and "
               "listen.mode = 0660, then restart PHP-FPM.",
               "On SELinux hosts check ausearch -m avc -ts recent for denials on the socket."]
    elif k == "socket_backlog":
        why = ("The backend's listen queue on %s is full: every worker is busy and new requests are refused."
               % ups.replace("unix:", ""))
        fix = ["For PHP-FPM, look for 'server reached pm.max_children setting' in the FPM log; raise pm.max_children "
               "only if memory allows (each child takes its memory_limit worth at worst).",
               "Find the slow requests holding the workers (slowlog = /var/log/php-fpm-slow.log with "
               "request_slowlog_timeout = 5s)."]
    elif k == "selinux_connect":
        why = ("connect() returned Permission denied: the kernel blocked nginx from opening a network connection. "
               "On RHEL, CentOS, Rocky and Fedora that is SELinux.")
        fix = ["setsebool -P httpd_can_network_connect 1",
               "Confirm with: ausearch -m avc -c nginx -ts recent"]
    elif k == "no_route":
        why = "The kernel has no route to %s (host down, wrong IP, or firewall REJECT with host-unreachable)." % ups
        fix = ["ping or ip route get <backend-ip> from the nginx host; check the backend IP did not change (DHCP, "
               "container restart)."]
    elif k == "addr_unavailable":
        why = ("nginx opens a new TCP connection for every request and has used up the local port range; ports in "
               "TIME_WAIT cannot be reused yet.")
        fix = ["Reuse connections to the backend: add keepalive 32; to the upstream block and in the location "
               "proxy_http_version 1.1; proxy_set_header Connection \"\";",
               "Check with ss -s (lots of timewait) and sysctl net.ipv4.ip_local_port_range."]
    elif k == "premature_close":
        why = ("The backend closed the connection before sending a complete response. Usually the backend worker "
               "crashed, was killed (OOM, or its own timeout such as gunicorn --timeout 30 or uWSGI harakiri), or "
               "closed an idle keep-alive connection nginx was about to reuse.")
        fix = ["Look in the backend log at the same seconds for worker timeouts, crashes or restarts, and in "
               "dmesg -T for OOM kills.",
               "If the backend has its own request timeout shorter than %s_read_timeout, the backend kills the "
               "request first; raise the backend's timeout or fix the slow request." % p,
               "With upstream keepalive, make nginx's keepalive_timeout in the upstream block shorter than the "
               "backend's idle timeout (Node.js keepAliveTimeout defaults to 5 s): keepalive_timeout 4s;"]
    elif k == "reset":
        why = ("The backend sent a TCP reset. Common causes: the backend process died mid-request, PHP-FPM "
               "request_terminate_timeout killed it, or nginx reused a keep-alive connection the backend had just "
               "closed.")
        fix = ["Match the timestamps with the backend log (crash, restart, 'terminated' messages).",
               "If you use keepalive in the upstream block, keep nginx's idle time shorter than the backend's: "
               "keepalive_timeout 4s; inside the upstream block when the backend closes idle connections after 5 s.",
               "For PHP-FPM, make request_terminate_timeout >= fastcgi_read_timeout."]
    elif k == "too_big_header":
        directive = "%s_buffer_size" % p
        cur = conf_text(conf, directive, "4k or 8k, one memory page") if have_conf else None
        why = ("The backend's response headers did not fit in %s%s. Usually large Set-Cookie headers (sessions, "
               "JWTs) or long Link/CSP headers." % (directive, ", which is " + cur if cur else ""))
        if p == "fastcgi":
            fix = ["In the PHP location: fastcgi_buffer_size 32k; fastcgi_buffers 16 16k;"]
        else:
            fix = ["In the proxied location: %s 16k; %s 8 16k; %s 32k; (raise to 32k/64k if it "
                   "still fails)." % (directive, directive.replace("_buffer_size", "_buffers"),
                                      directive.replace("_buffer_size", "_busy_buffers_size"))]
        fix.append("Also shrink what the backend sends: oversized or duplicated cookies are a bug on their own.")
    elif k == "no_live_upstreams":
        why = ("nginx marked every server in the upstream as unavailable after max_fails failures (default 1 in "
               "10 s), so it did not even try. This is a consequence: the cause is the connect or timeout errors just "
               "before it.")
        name = re.sub(r"^\w+://", "", ups)
        if conf is not None and name:
            servers = [i for i in conf.get("server", []) if "upstream " + name in i["block"]]
            if servers:
                why += " Upstream %s has %d server%s (%s:%d)." % (name, len(servers), "" if len(servers) == 1 else "s",
                                                                servers[0]["file"], servers[0]["line"])
        fix = ["Fix the errors listed for the same upstream above.",
               "With a single backend server, consider max_fails=0 on it: marking the only server down turns every "
               "short glitch into 10 s of 502s."]
    elif k == "invalid_header":
        why = ("The backend answered, but not with HTTP that nginx can parse. Typical: proxy_pass http:// pointed at "
               "an HTTPS port, at a FastCGI or uWSGI socket, at a gRPC/HTTP2-only port, or the backend printed debug "
               "output before the headers.")
        fix = ["Check the scheme matches the port: https:// for TLS ports, fastcgi_pass for PHP-FPM, uwsgi_pass for "
               "uWSGI sockets, grpc_pass for gRPC.",
               "curl -v http://<backend>/<path> from the nginx host shows what the backend really sends."]
    elif k == "duplicate_header":
        why = "The backend sent two Content-Length headers, or Content-Length with Transfer-Encoding; nginx rejects it."
        fix = ["Fix the backend or the middleware that adds the second header (often a proxy layer or a framework "
               "plus a manual header)."]
    elif k == "upstream_ssl":
        why = "nginx could not complete TLS with the HTTPS backend."
        fix = ["Add proxy_ssl_server_name on; (backends behind SNI, such as cloud load balancers and CDNs, need it) "
               "and proxy_ssl_name <backend host name>; if proxy_pass uses an IP.",
               "If the backend only accepts newer protocols: proxy_ssl_protocols TLSv1.2 TLSv1.3;"]
    elif k == "upstream_cert":
        why = "proxy_ssl_verify is on and the backend certificate is not trusted or does not match the name."
        fix = ["Point proxy_ssl_trusted_certificate at the CA that signed the backend certificate and set "
               "proxy_ssl_name to the name in the certificate."]
    elif k == "rewrite_cycle":
        why = ("A try_files fallback or rewrite redirects to a URI that is handled by the same rule again. Typical: "
               "try_files $uri $uri/ /index.html; when index.html is not in root.")
        fix = ["Check that the fallback file exists under root (ls -l <root>/index.html), and that root is set in "
               "the server block, not only inside another location."]
    elif k == "worker_connections":
        cur = conf_text(conf, "worker_connections", "512") if have_conf else None
        why = "Each worker hit worker_connections%s; proxied requests use two connections each." % (
            " (" + cur + ")" if cur else "")
        fix = ["events { worker_connections 4096; } and worker_rlimit_nofile 8192; in the main context (at least "
               "twice worker_connections), and LimitNOFILE=65535 in the nginx systemd unit."]
    elif k == "too_many_files":
        why = "nginx reached its open-file limit (sockets count as files)."
        fix = ["worker_rlimit_nofile 65535; in nginx.conf and LimitNOFILE=65535 in a systemd override "
               "(systemctl edit nginx), then restart nginx (reload is not enough for the systemd limit)."]
    elif k == "disk_full":
        why = "The disk holding nginx temp files or logs is full."
        fix = ["df -h /var/lib/nginx /var/log/nginx; rotate or delete old logs and set up logrotate."]
    elif k == "php_fatal":
        m = re.search(r"PHP message: (PHP (?:Fatal|Parse) error:\s*[^\"]{0,240})", msg0)
        why = "The application failed with a PHP error%s." % (": " + m.group(1) if m else "")
        fix = ["Fix the PHP error shown; nginx only relays it. Check the PHP-FPM log for the full stack trace."]
    elif k == "primary_script":
        why = ("PHP-FPM got a SCRIPT_FILENAME that does not exist on its side: wrong root, root set only in another "
               "location, or PHP-FPM running in a container where the files live at a different path.")
        fix = ["Use fastcgi_param SCRIPT_FILENAME $document_root$fastcgi_script_name; with root set in the server "
               "block, and make sure the PHP-FPM container sees the same path."]
    elif k == "body_too_large":
        sizes = [int(x) for x in (re.findall(r"too large body: (\d+) bytes", " ".join(g["messages"])) or [])]
        cur = conf_text(conf, "client_max_body_size", "1m") if have_conf else "default 1m unless you set it"
        biggest = max(sizes) if sizes else 0
        why = "Uploads up to %s were rejected with 413; client_max_body_size is %s." % (
            human_bytes(biggest) if biggest else "an unknown size", cur)
        target = "%dm" % max(2, int(biggest / 1048576.0 * 1.5 + 1)) if biggest else "20m"
        fix = ["Set client_max_body_size %s; in the location that receives uploads (not globally), and raise the "
               "backend's own limit too (PHP upload_max_filesize and post_max_size)." % target]
    elif k == "limit_req":
        zone = g["detail_key"]
        clients = ", ".join("%s (%d)" % kv for kv in g["clients"].most_common(3))
        why = "limit_req zone \"%s\" rejected requests (503 unless limit_req_status is set)%s." % (
            zone, "; top clients " + clients if clients else "")
        fix = ["If the top clients are your own (an office NAT, a mobile app after a release, a monitoring probe), "
               "raise burst or whitelist them with a geo/map that sets an empty key.",
               "If they are scrapers, the limit is doing its job; return 429 with limit_req_status 429;."]
    elif k == "limit_conn":
        why = "limit_conn rejected connections from clients over the per-key connection limit."
        fix = ["Check whether the clients are legitimate (NAT, proxies) and adjust the limit or key."]
    elif k == "dir_forbidden":
        why = "A request for a directory found no index file and autoindex is off: 403."
        fix = ["For single-page apps use try_files $uri $uri/ /index.html; and check the build output really "
               "contains index.html in %s." % (g["detail_key"] or "root")]
    elif k == "file_forbidden":
        why = "The nginx worker user cannot read files under %s." % (g["detail_key"] or "root")
        fix = ["Every parent directory needs execute permission for the nginx user (namei -l <file> shows where it "
               "breaks); files need read permission.",
               "On SELinux hosts: chcon -R -t httpd_sys_content_t <root> (or semanage fcontext + restorecon)."]
    elif k == "upstream_disabled":
        why = "nginx took %s out of rotation after max_fails failures; see the errors that preceded it." % ups
        fix = ["Fix the connect or timeout errors for this upstream."]
    elif k in ("temp_file_upstream", "temp_file_body"):
        why = "Not an error: bodies larger than the in-memory buffers are written to disk, which costs I/O."
        fix = ["Only if it is frequent on hot paths: raise %s (responses) or client_body_buffer_size (uploads)."
               % ("%s_buffers" % p)]
    elif k == "static_404":
        why = "Requests for files that do not exist under %s." % (g["detail_key"] or "root")
        fix = ["Usually harmless (bots, old links, favicon.ico). If real assets are missing, check root/alias and "
               "that the deploy copied the build output."]
    elif k == "client_closed":
        why = ("The client closed the connection before nginx answered (logged as 499 in the access log). When "
               "the backend is slow, clients and load balancers give up first.")
        if acc and acc.get("c499_rt") is not None:
            why += " Clients gave up after a median of %.1f s." % acc["c499_rt"]
        fix = ["Treat many 499s on one path as a slow backend; check the upstream_response_time of that path."]
    elif k == "send_to_client":
        why = "The client went away while nginx was sending the response. Normal in small numbers."
        fix = ["Ignore unless it is most of the traffic for one path."]
    elif k == "tls_noise":
        why = "Clients sent broken TLS or plain HTTP to the HTTPS port; mostly scanners."
        fix = ["Ignore unless real users report errors; lower the log level for it with error_log ... crit; is "
               "not recommended (it hides real errors)."]
    elif k == "host_not_found":
        m = re.search(r'host not found in upstream "([^"]+)"(?: in (\S+))?', msg0)
        why = ("%snginx resolves upstream host names once, at start or reload, and refuses to start if one does not "
               "resolve (common in docker-compose when the backend starts after nginx)." % (
                   "\"%s\"%s did not resolve. " % (m.group(1), " (" + m.group(2) + ")" if m.group(2) else "")
                   if m else ""))
        fix = ["Start nginx after the backend (depends_on with a healthcheck), or resolve at request time: "
               "resolver 127.0.0.11 valid=10s; set $backend http://app:8080; proxy_pass $backend;"]
    elif k == "no_resolver":
        why = "proxy_pass uses a variable, so nginx resolves the name per request, and no resolver is configured."
        fix = ["Add resolver 127.0.0.11 valid=10s; (Docker's DNS) or your network's DNS server to the http or server "
               "block."]
    elif k == "bind_failed":
        why = "nginx cannot listen because another process holds the port."
        fix = ["ss -ltnp | grep ':80\\|:443' shows which process; stop the old nginx, Apache or a container "
               "publishing the same port."]
    elif k == "cert_load":
        why = "The certificate or key path in ssl_certificate(_key) cannot be read."
        fix = ["Check the path exists and is readable by root (nginx reads it at start); after certbot, the live/ "
               "paths are symlinks into archive/."]
    elif k == "server_names_hash":
        why = "A long server_name does not fit the server names hash."
        fix = ["http { server_names_hash_bucket_size 128; }"]
    elif k == "unknown_directive":
        m = re.search(r'unknown directive "([^"]+)"(?: in (\S+))?', msg0)
        name = m.group(1) if m else ""
        close = difflib.get_close_matches(name, KNOWN, n=1, cutoff=0.75) if name else []
        why = "nginx refused the configuration: %s is not a directive it knows%s." % (
            "\"%s\"" % name if name else "a directive", " (" + m.group(2) + ")" if m and m.group(2) else "")
        fix = []
        if close:
            fix.append("Probably a typo for %s: fix it at that line, then nginx -t && systemctl reload nginx."
                       % close[0])
        fix.append("If it is a module directive (brotli, headers_more, geoip2), install the module package and add "
                   "load_module at the top of nginx.conf.")
    else:
        why = "Unclassified nginx %s messages." % ("error" if g["severity"] != "error" else "crit/alert/emerg")
        fix = ["Read the examples; search the exact text in the nginx documentation."]
    return why, fix


def access_stats(reqs):
    if not reqs:
        return None
    by_status = Counter(r["status"] for r in reqs)
    out = {"requests": len(reqs), "by_status": dict(sorted(by_status.items())),
           "errors_5xx": sum(v for k, v in by_status.items() if k >= 500),
           "c499": by_status.get(499, 0), "paths": {}, "slow": [], "timeout_cut": None, "c499_rt": None,
           "timing": any(r["rt"] is not None or r["urt"] is not None for r in reqs)}
    first = [r["time"] for r in reqs if r["time"]]
    out["span"] = span_text(min(first), max(first)) if first else "-"
    for st in (499, 500, 502, 503, 504, 413):
        c = Counter(norm_path(r["request"]) for r in reqs if r["status"] == st)
        if c:
            out["paths"][str(st)] = c.most_common(5)
    t504 = [r["urt"] if r["urt"] is not None else r["rt"] for r in reqs if r["status"] == 504]
    t504 = [x for x in t504 if x is not None]
    if t504:
        med = pct(t504, 50)
        if med and med >= 1:
            out["timeout_cut"] = med
    t499 = [r["rt"] for r in reqs if r["status"] == 499 and r["rt"] is not None]
    if t499:
        out["c499_rt"] = pct(t499, 50)
    per = defaultdict(list)
    for r in reqs:
        t = r["urt"] if r["urt"] is not None else r["rt"]
        if t is not None:
            per[norm_path(r["request"])].append(t)
    slow = []
    for path, vals in per.items():
        if len(vals) >= 5:
            slow.append((path, len(vals), pct(vals, 50), pct(vals, 95), max(vals)))
    slow.sort(key=lambda x: -x[3])
    out["slow"] = [s for s in slow[:5] if s[3] >= 1.0]
    return out


def config_checks(conf):
    """Findings from the config alone."""
    out = []
    if not conf:
        return out
    ups_keepalive = [i for i in conf.get("keepalive", []) if any(b.startswith("upstream") for b in i["block"])]
    if ups_keepalive:
        http11 = [i for i in conf.get("proxy_http_version", []) if i["args"][:1] == ["1.1"]]
        conn = [i for i in conf.get("proxy_set_header", []) if len(i["args"]) >= 2 and i["args"][0].lower() ==
                "connection" and i["args"][1] in ('""', "''")]
        if not http11 or not conn:
            out.append({"kind": "keepalive_unused", "severity": "warning", "status": "-",
                        "title": "Upstream keepalive is configured but not used",
                        "why": "keepalive in the upstream block (%s:%d) only works with proxy_http_version 1.1 and "
                               "an empty Connection header; without them nginx opens a new connection per "
                               "request." % (ups_keepalive[0]["file"], ups_keepalive[0]["line"]),
                        "fix": ["In each location that proxies to it: proxy_http_version 1.1; "
                                "proxy_set_header Connection \"\";"],
                        "count": 0, "upstream": "", "server": "", "pattern": "", "paths": [], "examples": []})
    loc = [i for i in conf.get("proxy_pass", []) if re.match(r"https?://localhost[:/]", (i["args"] or [""])[0])]
    loc += [i for i in conf.get("server", []) if any(b.startswith("upstream") for b in i["block"]) and
            re.match(r"localhost:", (i["args"] or [""])[0])]
    if loc:
        out.append({"kind": "localhost_upstream", "severity": "info", "status": "-",
                    "title": "Upstream uses the name localhost",
                    "why": "%s:%d uses localhost, which can resolve to ::1 first; a backend listening on 127.0.0.1 "
                           "only then refuses half the attempts." % (loc[0]["file"], loc[0]["line"]),
                    "fix": ["Write 127.0.0.1 instead of localhost."],
                    "count": 0, "upstream": "", "server": "", "pattern": "", "paths": [], "examples": []})
    return out


def analyse(events, other_lines, reqs, conf, top):
    groups = build_groups(events)
    acc = access_stats(reqs)
    findings = []
    for g in groups:
        why, fix = advise(g, conf, acc)
        findings.append({"kind": g["kind"], "severity": g["severity"], "status": g["status"],
                         "title": g["title"].replace("{p}", scheme_prefix(g["upstream"])),
                         "upstream": g["upstream"], "server": g["server"], "count": g["count"],
                         "first": fmt_time(g["first"]), "last": fmt_time(g["last"]), "pattern": pattern_text(g),
                         "paths": g["paths"].most_common(top), "clients": g["clients"].most_common(3),
                         "why": why, "fix": fix, "examples": g["examples"],
                         "message": g["messages"][0] if g["messages"] else ""})
    findings += config_checks(conf)
    findings.sort(key=lambda f: (SEV[f["severity"]], -f["count"]))
    times = [e["time"] for e in events if e["time"]]
    levels = Counter(e["level"] for e in events)
    summary = {"lines": len(events), "unparsed_lines": other_lines, "levels": dict(levels),
               "span": span_text(min(times), max(times)) if times else "-",
               "errors": sum(f["count"] for f in findings if f["severity"] == "error"),
               "groups": len(findings)}
    return {"summary": summary, "findings": findings, "access": acc, "config_read": conf is not None,
            "verdict": verdict(findings, acc, bool(events))}


def verdict(findings, acc, has_errors_log=True):
    if not has_errors_log and acc:
        if acc["errors_5xx"]:
            worst = sorted(((k, v) for k, v in acc["paths"].items() if k.startswith("5")), key=lambda kv: -sum(
                n for _, n in kv[1]))
            where = "; ".join("%s on %s" % (k, ", ".join("%s (%d)" % pv for pv in v[:2])) for k, v in worst[:2])
            return ("Only an access log was given: %d of %d requests failed with 5xx (%s). Pass the error log from "
                    "the same time to see why." % (acc["errors_5xx"], acc["requests"], where))
        return "Only an access log was given and it has no 5xx responses."
    errs = [f for f in findings if f["severity"] == "error" and f["kind"] != "no_live_upstreams"]
    if not errs:
        errs = [f for f in findings if f["severity"] == "error"]
    if not errs:
        warn = [f for f in findings if f["severity"] == "warning"]
        if warn:
            return "No backend failures; %d warning group%s to look at, starting with: %s (%d)." % (
                len(warn), "" if len(warn) == 1 else "s", warn[0]["title"], warn[0]["count"])
        if acc and acc["errors_5xx"]:
            return ("The error log has nothing that explains the %d 5xx responses in the access log; they come "
                    "from the backend itself (it returned 5xx) - check the application log." % acc["errors_5xx"])
        return "Nothing in these logs breaks requests."
    top = errs[0]
    if top["kind"] in CONFIG_KINDS:
        return "nginx cannot start or reload with this configuration: %s." % top["message"].rstrip(".")
    where = "upstream " + top["upstream"] if top["upstream"] else ("HTTP " + top["status"] if top["status"] != "-"
                                                                     else "")
    s = "%s: %d time%s%s" % (top["title"], top["count"], "" if top["count"] == 1 else "s",
                              " (%s)" % where if where else "")
    if len(errs) > 1:
        s += "; then %s" % "; ".join("%s (%d)" % (f["title"], f["count"]) for f in errs[1:3])
    return s + "."


# ------------------------------------------------------------------ output

def to_markdown(res, top):
    s = res["summary"]
    out = ["# nginx error log report", "", "**Verdict:** %s" % res["verdict"], ""]
    if s["lines"]:
        out.append("%d error log entr%s, %s. Levels: %s." % (
            s["lines"], "y" if s["lines"] == 1 else "ies", s["span"], ", ".join("%s %d" % kv for kv in sorted(s["levels"].items()))))
    else:
        out.append("No error log entries given.")
    if s["unparsed_lines"]:
        out.append("Skipped 1 line that is not an nginx log entry." if s["unparsed_lines"] == 1 else
                   "Skipped %d lines that are not nginx log entries." % s["unparsed_lines"])
    out.append("")
    if res["findings"]:
        out += ["| # | Severity | HTTP | What | Upstream / zone | Count | When |", "|---|---|---|---|---|---:|---|"]
        for n, f in enumerate(res["findings"], 1):
            out.append("| %d | %s | %s | %s | %s | %s | %s |" % (
                n, f["severity"], f["status"], f["title"], (f["upstream"] or "-").replace("|", "/"),
                f["count"] or "-", f.get("pattern") or "-"))
        out.append("")
    acc = res["access"]
    if acc:
        out += ["## Access log", "", "%d requests, %s. Status codes: %s." % (
            acc["requests"], acc["span"], ", ".join("%s: %d" % kv for kv in acc["by_status"].items()))]
        for st, paths in acc["paths"].items():
            out.append("- %s on %s" % (st, ", ".join("%s (%d)" % kv for kv in paths)))
        if acc["slow"]:
            out += ["", "Slowest paths (upstream time, seconds):", "", "| Path | Requests | p50 | p95 | max |",
                    "|---|---:|---:|---:|---:|"]
            for p, n, p50, p95, mx in acc["slow"]:
                out.append("| %s | %d | %.2f | %.2f | %.2f |" % (p, n, p50, p95, mx))
        elif not acc["timing"]:
            out += ["", "No timing fields in this log format: add $request_time and $upstream_response_time to "
                        "log_format to see which paths are slow."]
        out.append("")
    if res["findings"]:
        out += ["## Findings", ""]
        for n, f in enumerate(res["findings"], 1):
            out += ["### %d. %s (%s%s)" % (n, f["title"], f["severity"],
                                          ", HTTP " + f["status"] if f["status"] != "-" else ""), ""]
            meta = []
            if f["count"]:
                meta.append("%d entr%s%s" % (f["count"], "y" if f["count"] == 1 else "ies",
                                             ", " + f["pattern"] if f["pattern"] else ""))
            if f["upstream"]:
                meta.append("upstream %s" % f["upstream"])
            if f["server"]:
                meta.append("server %s" % f["server"])
            if meta:
                out += ["; ".join(meta) + ".", ""]
            if f["paths"]:
                out += ["Requests: " + ", ".join("`%s` (%d)" % kv for kv in f["paths"][:top]), ""]
            out += [f["why"], "", "**Fix:**", ""] + ["%d. %s" % (i, x) for i, x in enumerate(f["fix"], 1)] + [""]
            if f["examples"]:
                out += ["```", f["examples"][0], "```", ""]
    if not res["config_read"]:
        out += ["Config not read: pass `--config` with the output of `sudo nginx -T` to see the current timeouts, "
                "buffer sizes and keepalive settings next to each finding.", ""]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Explain nginx 502/504/499/413/403 errors from error.log.")
    ap.add_argument("files", nargs="+", help="error.log (required), access.log and nginx -T output in any order")
    ap.add_argument("--config", help="output of nginx -T, or nginx.conf")
    ap.add_argument("--top", type=int, default=5, help="request paths to show per finding")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    events, other, reqs, conf, unknown = [], 0, [], None, []
    try:
        for path in args.files + ([args.config] if args.config else []):
            lines = read_lines(path)
            kind = "config" if path == args.config else sniff(lines)
            if kind == "error":
                ev, o, acc_lines = parse_error_log(lines)
                events += ev
                other += o
                reqs += parse_access_log(acc_lines)
            elif kind == "access":
                reqs += parse_access_log(lines)
            elif kind == "config":
                c = parse_config(lines)
                if conf is None:
                    conf = c
                else:
                    for k, v in c.items():
                        conf[k] += v
            else:
                unknown.append(os.path.basename(path))
    except InputError as e:
        print(str(e))
        return 2
    if unknown:
        print("Not recognised as an nginx error log, access log or config: %s. Expected lines like "
              "'2026/12/09 10:15:32 [error] 1234#1234: *5 upstream timed out ...'." % ", ".join(unknown))
        return 2
    if not events and not reqs:
        print("No nginx error log entries found. Pass the error log (default /var/log/nginx/error.log).")
        return 2
    res = analyse(events, other, reqs, conf, args.top)
    if args.json:
        print(json.dumps(res, indent=2, default=str))
    else:
        print(to_markdown(res, args.top))
    if any(f["severity"] == "error" for f in res["findings"]):
        return 1
    return 1 if not events and res["access"] and res["access"]["errors_5xx"] else 0


if __name__ == "__main__":
    sys.exit(main())
