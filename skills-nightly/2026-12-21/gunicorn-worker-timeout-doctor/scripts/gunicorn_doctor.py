#!/usr/bin/env python3
"""Gunicorn / uWSGI worker timeout doctor.

Reads Gunicorn error logs, uWSGI logs, nginx error logs, kernel OOM lines
(dmesg / journalctl -k) and Gunicorn settings (gunicorn.conf.py, the gunicorn
command line from a Dockerfile, Procfile, systemd unit or compose file,
GUNICORN_CMD_ARGS) and nginx proxy timeouts, then explains why workers time
out, get killed or fail to boot, which requests and code lines were stuck,
and what to change.

Python 3.8+, standard library only, no network calls. Reads the files given
on the command line and writes the report to stdout.

Exit codes: 0 nothing to fix, 1 problems found, 2 input not recognised.
"""

import argparse
import gzip
import json
import re
import shlex
import sys
from collections import Counter, OrderedDict, defaultdict

# --------------------------------------------------------------------------
# Line prefixes added by journald, docker compose, kubectl and docker logs.
# --------------------------------------------------------------------------
PREFIXES = [
    # journalctl / syslog: "May 01 10:00:00 host gunicorn[123]: "
    re.compile(r"^[A-Z][a-z]{2} +\d{1,2} \d\d:\d\d:\d\d \S+ [^\s:]+(?:\[\d+\])?: "),
    # journalctl -o short-iso: "2024-05-01T10:00:00+0000 host gunicorn[123]: "
    re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:[+-]\d{4}|Z)? \S+ [^\s:]+(?:\[\d+\])?: "),
    # docker compose: "web-1  | "
    re.compile(r"^[\w.-]+\s+\| ?"),
    # docker logs -t / kubectl --timestamps: "2024-05-01T10:00:00.123456789Z "
    re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z "),
]

GUNI_HEAD = re.compile(
    r"\[(?P<ts>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?: [+-]\d{4})?)\] \[(?P<pid>\d+)\] \[(?P<lvl>[A-Z]+)\] (?P<msg>.*)$"
)

RE_TIMEOUT = re.compile(r"WORKER TIMEOUT \(pid:(\d+)\)")
RE_SENT_SIG = re.compile(r"Worker \(pid:(\d+)\) was sent (\w+)!")
RE_TERM_SIG = re.compile(r"Worker with pid (\d+) was terminated due to signal (\d+)")
RE_EXIT_CODE = re.compile(r"Worker \(pid:(\d+)\) exited with code (\d+)")
RE_BOOT = re.compile(r"Booting worker with pid: (\d+)")
RE_ERR_REQ = re.compile(r"Error handling request(?: (?P<path>\S+))?")
RE_INVALID = re.compile(r"Invalid request from ip=(\S+?):? (.*)")
RE_CONN_USE = re.compile(r"Connection in use: (.*)")
RE_LISTEN = re.compile(r"Listening at: (\S+)")
RE_WORKER_CLASS = re.compile(r"Using worker: (\S+)")
RE_GUNI_VER = re.compile(r"Starting gunicorn (\d+(?:\.\d+)+)")
RE_FIND_ATTR = re.compile(r"Failed to find (?:attribute|application object) '?([^'\s]+)'?(?: in '([^']+)')?")

# uWSGI
RE_HARAKIRI = re.compile(r"HARAKIRI ON WORKER (\d+) \(pid: (\d+), try: \d+\)")
RE_HARAKIRI_REQ = re.compile(r"HARAKIRI: --- uWSGI worker (\d+) \(pid: (\d+)\) WAS managing request (\S+)")
RE_HARAKIRI_REQ2 = re.compile(r"HARAKIRI \[core \d+\] (\S+) - (\w+) (\S+) since")
RE_UWSGI_DIED = re.compile(r"DAMN ! worker (\d+) \(pid: (\d+)\) died, killed by signal (\d+)")
RE_UWSGI_QUEUE = re.compile(r"uWSGI listen queue of socket \"?([^\"(]+?)\"? \(fd: \d+\) full !!! \((\d+)/(\d+)\)")
RE_UWSGI_NOAPP = re.compile(r"no python application found")
RE_UWSGI_SIGPIPE = re.compile(r"SIGPIPE: writing to a closed pipe/socket/fd .*? on request (\S+)")
RE_UWSGI_BROKEN = re.compile(r"uwsgi_response_\w+\(\): Broken pipe")
RE_UWSGI_LINE = re.compile(r"^\[pid: \d+\|app: \d+\|req: \d+/\d+\]")

# kernel
RE_OOM_KILLED = re.compile(r"(?:Out of memory|Memory cgroup out of memory): Killed process (\d+) \(([^)]+)\)")
RE_OOM_KILLED2 = re.compile(r"oom-kill:.*?task=([^,\s]+),pid=(\d+)")

# nginx
RE_NGX = re.compile(
    r"\[error\] \d+#\d+: \*\d+ (?P<what>upstream timed out \(110: [^)]*\) while reading response header from upstream"
    r"|upstream prematurely closed connection while reading response header from upstream"
    r"|connect\(\) failed \(111: [^)]*\) while connecting to upstream"
    r"|recv\(\) failed \(104: [^)]*\) while reading response header from upstream)"
    r".*?request: \"(?P<method>[A-Z]+) (?P<path>\S+)"
)

# traceback
RE_FRAME = re.compile(r'^\s*File "(?P<file>[^"]+)", line (?P<line>\d+), in (?P<func>\S+)')
RE_EXC_LINE = re.compile(r"^(?:[A-Za-z_][\w.]*)(?:Error|Exception|Exit|Interrupt|Warning|Timeout|Fault)\b.*|^[A-Za-z_][\w.]*: .*")

LIB_MARKERS = ("site-packages", "dist-packages", "/lib/python", "\\lib\\", "<frozen", "/usr/lib/")

CATEGORIES = [
    # (key, label, path or code markers)
    ("http", "an outbound HTTP call", ("requests/", "urllib3/", "httpx/", "httpcore/", "http/client.py", "aiohttp/", "urllib/request.py")),
    ("db", "a database query", ("psycopg", "pymysql/", "MySQLdb/", "mysql/connector", "django/db/", "sqlalchemy/", "asyncpg/", "cx_Oracle", "oracledb/", "pymongo/", "pyodbc", "sqlite3/")),
    ("redis", "a Redis call", ("redis/", "django_redis/")),
    ("cloud", "a cloud SDK call", ("botocore/", "boto3/", "google/cloud/", "google/api_core/", "azure/")),
    ("email", "sending email", ("smtplib.py", "django/core/mail/")),
    ("subprocess", "a subprocess", ("subprocess.py",)),
    ("lock", "waiting for a lock or another thread", ("threading.py", "queue.py", "concurrent/futures/")),
    ("file", "file or disk I/O", ("shutil.py", "zipfile.py", "tarfile.py")),
]
CATEGORY_LABEL = {k: label for k, label, _ in CATEGORIES}
CATEGORY_LABEL.update({
    "sleep": "time.sleep()",
    "socket": "network I/O (socket/ssl)",
    "cpu": "CPU-bound work in the app's own code",
    "unknown": "unknown (no traceback in the log)",
})

FIX = {
    "http": "Give every outbound call a timeout shorter than the worker timeout, e.g. "
            "`requests.get(url, timeout=(3.05, 10))` (requests has no default timeout), add retries with backoff, "
            "and move slow third-party calls to a background job (Celery, RQ, Dramatiq) or cache their result.",
    "db": "Find the slow query (EXPLAIN ANALYZE, an index on the filtered columns, fewer N+1 queries) and cap query time "
          "below the worker timeout: PostgreSQL `options='-c statement_timeout=20000'` in the connection options, "
          "MySQL `SET SESSION max_execution_time=20000` for SELECTs. Large exports and reports belong in a background job.",
    "redis": "Set `socket_timeout` and `socket_connect_timeout` on the Redis client (redis-py waits forever by default) "
             "and avoid blocking commands (BLPOP, KEYS) in requests.",
    "cloud": "Pass `botocore.config.Config(connect_timeout=3, read_timeout=10, retries={'max_attempts': 3})` "
             "(or the SDK's timeout options), and move large uploads/downloads to a background job or presigned URLs.",
    "email": "Send email from a background job or an async email API; SMTP handshakes can take tens of seconds.",
    "subprocess": "Pass `timeout=` to subprocess.run()/communicate() and run long commands in a background job.",
    "lock": "A request is waiting for a lock, queue or future that another request or thread holds; add a timeout to "
            "the acquire/get/result call and check what holds it.",
    "file": "Large file work (zip, copy, export) belongs in a background job that writes the result for later download.",
    "sleep": "Remove `time.sleep()` from the request path (polling or retry loops); retry in a background job instead.",
    "socket": "A socket read or write without a timeout; set a socket or client timeout below the worker timeout.",
    "cpu": "The worker was busy in the app's own code. Profile that function (py-spy, cProfile), paginate or batch "
           "the work, or move it to a background job. With gevent/eventlet workers CPU work blocks every request "
           "on that worker.",
    "unknown": "See the finding for workers that timed out without a traceback.",
}


def strip_prefix(line):
    for rx in PREFIXES:
        m = rx.match(line)
        if m:
            return line[m.end():], True
    return line, False


def is_lib(path):
    p = path.replace("\\", "/")
    return any(m in p for m in LIB_MARKERS)


def is_gunicorn(path):
    p = path.replace("\\", "/")
    return "/gunicorn/" in p or "/uwsgi" in p


def classify_stack(frames):
    """frames: list of dicts (file, line, func, code), outermost first.

    Returns (category, app_frame, lib_frame)."""
    useful = [f for f in frames if not is_gunicorn(f["file"])]
    if not useful:
        return "unknown", None, None
    app_frames = [f for f in useful if not is_lib(f["file"])]
    app = app_frames[-1] if app_frames else None
    deeper = useful[useful.index(app) + 1:] if app else useful
    # code of the app frame itself
    if app and re.search(r"\b(?:time\.)?sleep\(", app.get("code", "")):
        return "sleep", app, None
    for key, _label, markers in CATEGORIES:
        for f in deeper:
            p = f["file"].replace("\\", "/")
            if any(m in p for m in markers):
                return key, app, f
    for f in deeper:
        p = f["file"].replace("\\", "/")
        if p.endswith("socket.py") or p.endswith("ssl.py") or p.endswith("selectors.py"):
            return "socket", app, f
        if p.endswith("time.py") or f["func"] == "sleep":
            return "sleep", app, f
    if app:
        return "cpu", app, deeper[-1] if deeper else None
    return "unknown", None, useful[-1]


class Block:
    """A traceback that follows a Gunicorn ERROR line."""

    def __init__(self, ts, pid, path, kind):
        self.ts = ts
        self.pid = pid
        self.path = path
        self.kind = kind  # "request" or "boot"
        self.frames = []
        self.exc = None
        self._pending = None

    def feed(self, raw):
        m = RE_FRAME.match(raw)
        if m:
            self._pending = {"file": m.group("file"), "line": int(m.group("line")), "func": m.group("func"), "code": ""}
            self.frames.append(self._pending)
            return True
        s = raw.rstrip("\n")
        if s.startswith("Traceback ("):
            # a new (chained) traceback starts; keep frames from the last one only
            self.frames = []
            self._pending = None
            return True
        if s.startswith("During handling") or s.startswith("The above exception") or not s.strip():
            return True
        if s.startswith("    ") and self._pending is not None and not self._pending["code"]:
            self._pending["code"] = s.strip()
            return True
        if s.startswith(" ") or s.startswith("\t"):
            # caret lines (^^^^) and other indented detail
            return True
        if RE_EXC_LINE.match(s) and not GUNI_HEAD.search(s):
            self.exc = s.strip()
            return True
        return False


class Doctor:
    def __init__(self):
        self.recognised = False
        self.sources = []
        self.gunicorn_lines = 0
        self.uwsgi_lines = 0
        self.nginx_lines = 0
        self.kernel_lines = 0
        self.timeouts = []          # (ts, pid)
        self.timeout_pids = set()
        self.signals = []           # (ts, pid, signame)
        self.exit_codes = []        # (ts, pid, code)
        self.boots = []             # (ts, pid)
        self.blocks = []            # Block
        self.no_uri = 0
        self.invalid = Counter()
        self.conn_in_use = []
        self.failed_boot = 0
        self.find_attr = []
        self.autorestart = 0
        self.version = None
        self.worker_class_log = None
        self.listen = None
        self.oom_kernel = []        # (pid, name)
        self.oom_rss = {}           # pid -> anon-rss kB
        self.harakiri = []          # (pid, path)
        self.uwsgi_died = []        # (worker, pid, sig)
        self.uwsgi_queue = []       # (socket, n, max)
        self.uwsgi_noapp = 0
        self.uwsgi_sigpipe = Counter()
        self.uwsgi_broken = 0
        self.nginx = Counter()      # (what, path)
        self.settings = OrderedDict()
        self.settings_src = {}
        self.nginx_read_timeout = None
        self.cpus = None
        self.first_ts = None
        self.last_ts = None

    # ------------------------------------------------------------------ input
    def read_file(self, path):
        try:
            if path.endswith(".gz"):
                with gzip.open(path, "rt", encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            else:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
        except OSError as e:
            print("error: cannot read %s: %s" % (path, e.strerror), file=sys.stderr)
            sys.exit(2)
        self.sources.append(path)
        self.parse_text(text, path)

    def parse_text(self, text, name="stdin"):
        lines = text.splitlines()
        if self._looks_like_python_config(lines, name):
            self.parse_python_config(lines, name)
            return
        self.parse_commands(text, name)
        self.parse_nginx_conf(lines)
        self.parse_log(lines)

    @staticmethod
    def _looks_like_python_config(lines, name):
        if name.endswith(".py"):
            return True
        keys = ("bind", "workers", "worker_class", "timeout", "threads", "max_requests", "graceful_timeout")
        hits = sum(1 for ln in lines if re.match(r"^\s*(%s)\s*=" % "|".join(keys), ln))
        return hits >= 2 and not any(GUNI_HEAD.search(ln) for ln in lines[:200])

    def _set(self, key, value, src):
        key = key.replace("-", "_")
        self.settings[key] = value
        self.settings_src[key] = src
        self.recognised = True

    def parse_python_config(self, lines, name):
        for ln in lines:
            m = re.match(r"^\s*([a-z_]+)\s*=\s*(.+?)\s*(?:#.*)?$", ln)
            if not m:
                continue
            key, raw = m.group(1), m.group(2)
            val = self._py_value(raw)
            if val is not None:
                self._set(key, val, name)

    @staticmethod
    def _py_value(raw):
        raw = raw.strip()
        if re.match(r"^-?\d+(?:\.\d+)?$", raw):
            return float(raw) if "." in raw else int(raw)
        if raw in ("True", "False"):
            return raw == "True"
        m = re.match(r"^['\"]([^'\"]*)['\"]$", raw)
        if m:
            return m.group(1)
        m = re.match(r"^multiprocessing\.cpu_count\(\)\s*\*\s*(\d+)\s*\+\s*(\d+)$", raw)
        if m:
            return "cpu*%s+%s" % (m.group(1), m.group(2))
        m = re.match(r"^int\(\s*os\.environ\.get\(\s*['\"]\w+['\"]\s*,\s*['\"]?(\d+)['\"]?\s*\)\s*\)$", raw)
        if m:
            return int(m.group(1))
        return None

    FLAG_MAP = {
        "-w": "workers", "--workers": "workers",
        "-k": "worker_class", "--worker-class": "worker_class",
        "-t": "timeout", "--timeout": "timeout",
        "--threads": "threads",
        "--graceful-timeout": "graceful_timeout",
        "--max-requests": "max_requests",
        "--max-requests-jitter": "max_requests_jitter",
        "--worker-tmp-dir": "worker_tmp_dir",
        "-b": "bind", "--bind": "bind",
        "--keep-alive": "keepalive",
        "--worker-connections": "worker_connections",
        "--preload": "preload_app",
        "-c": "config", "--config": "config",
    }

    def parse_commands(self, text, name):
        for ln in text.splitlines():
            s = ln.strip()
            if "gunicorn" not in s or GUNI_HEAD.search(s):
                continue
            args = None
            m = re.search(r"\[(.*gunicorn.*)\]", s)
            if m and s.lstrip().startswith(("CMD", "ENTRYPOINT", "command")):
                try:
                    args = json.loads("[" + m.group(1) + "]")
                except ValueError:
                    args = None
            if args is None:
                m = re.search(r"GUNICORN_CMD_ARGS\s*[=:]\s*['\"]?([^'\"]+)", s)
                if m:
                    try:
                        args = ["gunicorn"] + shlex.split(m.group(1))
                    except ValueError:
                        args = None
            if args is None:
                m = re.search(r"(?:^|[\s:=\"'])((?:\S*/)?gunicorn\s.+)$", s)
                if not m:
                    continue
                try:
                    args = shlex.split(m.group(1).rstrip("\"'"))
                except ValueError:
                    continue
            self._parse_args(args, name)

    def _parse_args(self, args, name):
        it = 0
        found = False
        while it < len(args):
            a = str(args[it])
            key, val = a, None
            if a.startswith("--") and "=" in a:
                key, val = a.split("=", 1)
            if key in self.FLAG_MAP:
                setting = self.FLAG_MAP[key]
                if setting == "preload_app":
                    self._set(setting, True, name)
                    found = True
                    it += 1
                    continue
                if val is None:
                    if it + 1 >= len(args):
                        break
                    val = str(args[it + 1])
                    it += 1
                if re.match(r"^\d+$", val):
                    val = int(val)
                self._set(setting, val, name)
                found = True
            it += 1
        if found:
            self.recognised = True

    def parse_nginx_conf(self, lines):
        for ln in lines:
            m = re.match(r"^\s*(proxy_read_timeout|uwsgi_read_timeout)\s+(\d+)(s|m)?\s*;", ln)
            if m:
                v = int(m.group(2)) * (60 if m.group(3) == "m" else 1)
                self.nginx_read_timeout = max(self.nginx_read_timeout or 0, v)
                self.recognised = True

    def _ts(self, ts):
        if ts:
            if self.first_ts is None or ts < self.first_ts:
                self.first_ts = ts
            if self.last_ts is None or ts > self.last_ts:
                self.last_ts = ts

    def parse_log(self, lines):
        block = None
        for raw0 in lines:
            raw, _prefixed = strip_prefix(raw0)
            head = GUNI_HEAD.search(raw)
            if block is not None:
                if head is None and block.feed(raw):
                    continue
                block = None
            if head:
                self.gunicorn_lines += 1
                self.recognised = True
                block = self._gunicorn_line(head)
                continue
            self._other_line(raw)

    def _gunicorn_line(self, head):
        ts, pid, lvl, msg = head.group("ts"), int(head.group("pid")), head.group("lvl"), head.group("msg")
        self._ts(ts)
        m = RE_TIMEOUT.search(msg)
        if m:
            p = int(m.group(1))
            self.timeouts.append((ts, p))
            self.timeout_pids.add(p)
            return None
        m = RE_SENT_SIG.search(msg)
        if m:
            self.signals.append((ts, int(m.group(1)), m.group(2)))
            return None
        m = RE_TERM_SIG.search(msg)
        if m:
            names = {"9": "SIGKILL", "6": "SIGABRT", "15": "SIGTERM", "11": "SIGSEGV"}
            self.signals.append((ts, int(m.group(1)), names.get(m.group(2), "signal " + m.group(2))))
            return None
        m = RE_EXIT_CODE.search(msg)
        if m:
            self.exit_codes.append((ts, int(m.group(1)), int(m.group(2))))
            return None
        m = RE_BOOT.search(msg)
        if m:
            self.boots.append((ts, int(m.group(1))))
            return None
        if "Error handling request (no URI read)" in msg:
            self.no_uri += 1
            return Block(ts, pid, None, "request")
        m = RE_ERR_REQ.search(msg)
        if m and lvl == "ERROR":
            b = Block(ts, pid, m.group("path"), "request")
            self.blocks.append(b)
            return b
        if "Exception in worker process" in msg:
            b = Block(ts, pid, None, "boot")
            self.blocks.append(b)
            return b
        if "Worker failed to boot" in msg or "App failed to load" in msg:
            self.failed_boot += 1
            return None
        m = RE_FIND_ATTR.search(msg)
        if m:
            self.find_attr.append(msg.strip())
            return None
        m = RE_INVALID.search(msg)
        if m:
            reason = re.sub(r"'[^']*'|\"[^\"]*\"", "...", m.group(2))[:60]
            self.invalid[reason] += 1
            return None
        m = RE_CONN_USE.search(msg)
        if m:
            self.conn_in_use.append(m.group(1))
            return None
        if "Autorestarting worker after current request" in msg:
            self.autorestart += 1
            return None
        m = RE_GUNI_VER.search(msg)
        if m:
            self.version = m.group(1)
            return None
        m = RE_WORKER_CLASS.search(msg)
        if m:
            self.worker_class_log = m.group(1)
            return None
        m = RE_LISTEN.search(msg)
        if m:
            self.listen = m.group(1)
        return None

    def _other_line(self, raw):
        m = RE_HARAKIRI.search(raw)
        if m:
            self.uwsgi_lines += 1
            self.recognised = True
            self.harakiri.append([int(m.group(2)), None])
            return
        m = RE_HARAKIRI_REQ.search(raw)
        if m:
            self.uwsgi_lines += 1
            pid = int(m.group(2))
            for h in reversed(self.harakiri):
                if h[0] == pid and h[1] is None:
                    h[1] = m.group(3)
                    break
            else:
                self.harakiri.append([pid, m.group(3)])
            return
        m = RE_HARAKIRI_REQ2.search(raw)
        if m:
            self.uwsgi_lines += 1
            for h in reversed(self.harakiri):
                if h[1] is None:
                    h[1] = m.group(3)
                    break
            return
        m = RE_UWSGI_DIED.search(raw)
        if m:
            self.uwsgi_lines += 1
            self.recognised = True
            self.uwsgi_died.append((int(m.group(1)), int(m.group(2)), int(m.group(3))))
            return
        m = RE_UWSGI_QUEUE.search(raw)
        if m:
            self.uwsgi_lines += 1
            self.recognised = True
            self.uwsgi_queue.append((m.group(1).strip(), int(m.group(2)), int(m.group(3))))
            return
        if RE_UWSGI_NOAPP.search(raw):
            self.uwsgi_lines += 1
            self.recognised = True
            self.uwsgi_noapp += 1
            return
        m = RE_UWSGI_SIGPIPE.search(raw)
        if m:
            self.uwsgi_lines += 1
            self.recognised = True
            self.uwsgi_sigpipe[m.group(1)] += 1
            return
        if RE_UWSGI_BROKEN.search(raw):
            self.uwsgi_lines += 1
            self.recognised = True
            self.uwsgi_broken += 1
            return
        if RE_UWSGI_LINE.match(raw) or raw.startswith("*** Starting uWSGI") or "uWSGI worker" in raw:
            self.uwsgi_lines += 1
            self.recognised = True
            return
        m = RE_OOM_KILLED.search(raw) or None
        if m:
            self.kernel_lines += 1
            self.recognised = True
            self.oom_kernel.append((int(m.group(1)), m.group(2)))
            r = re.search(r"anon-rss:(\d+)kB", raw)
            if r:
                self.oom_rss[int(m.group(1))] = int(r.group(1))
            return
        m = RE_OOM_KILLED2.search(raw)
        if m:
            self.kernel_lines += 1
            self.recognised = True
            pair = (int(m.group(2)), m.group(1))
            if pair not in self.oom_kernel:
                self.oom_kernel.append(pair)
            return
        m = RE_NGX.search(raw)
        if m:
            self.nginx_lines += 1
            self.recognised = True
            what = m.group("what")
            if what.startswith("upstream timed out"):
                kind = "504 upstream timed out"
            elif what.startswith("upstream prematurely"):
                kind = "502 upstream prematurely closed"
            elif what.startswith("connect()"):
                kind = "502 connection refused"
            else:
                kind = "502 connection reset"
            path = m.group("path").split("?")[0]
            self.nginx[(kind, path)] += 1

    # --------------------------------------------------------------- analysis
    def _rss_note(self, pid):
        rss = self.oom_rss.get(pid)
        if rss:
            return " (kernel OOM killer confirms; worker used %.1f GB)" % (rss / 1048576.0)
        return " (kernel OOM killer confirms)"

    def setting(self, key, default=None):
        return self.settings.get(key, default)

    def analyse(self):
        findings = []

        def add(sev, cause, title, detail, fix, evidence=None, count=0):
            findings.append(OrderedDict([
                ("severity", sev), ("cause", cause), ("title", title), ("count", count),
                ("detail", detail), ("fix", fix), ("evidence", evidence or []),
            ]))

        timeout = self.setting("timeout", 30)
        worker_class = str(self.setting("worker_class", self.worker_class_log or "sync"))
        threads = self.setting("threads", 1)
        if isinstance(threads, int) and threads > 1 and worker_class in ("sync", "gunicorn.workers.sync.SyncWorker"):
            worker_class = "gthread"
        wc_short = worker_class.split(".")[-1].lower()
        workers = self.setting("workers", 1)

        # ---- timeouts with tracebacks --------------------------------------
        abort_blocks = []
        error_blocks = []
        for b in self.blocks:
            if b.kind != "request":
                continue
            is_abort = any(f["func"] == "handle_abort" for f in b.frames) or (
                b.exc and b.exc.startswith("SystemExit") and b.pid in self.timeout_pids)
            (abort_blocks if is_abort else error_blocks).append(b)

        groups = OrderedDict()
        for b in abort_blocks:
            cat, app, lib = classify_stack(b.frames)
            loc = "%s:%d in %s()" % (app["file"], app["line"], app["func"]) if app else "-"
            libloc = "%s:%d in %s()" % (lib["file"].split("site-packages/")[-1], lib["line"], lib["func"]) if lib else ""
            key = (cat, (b.path or "-").split("?")[0], loc)
            g = groups.setdefault(key, {"count": 0, "pids": [], "code": app["code"] if app else "",
                                        "lib": libloc, "first": b.ts, "last": b.ts})
            g["count"] += 1
            g["pids"].append(b.pid)
            g["last"] = b.ts

        traced_pids = {b.pid for b in abort_blocks}
        killed_pids = {pid for _ts, pid, sig in self.signals if sig == "SIGKILL"}
        untraced = [(ts, p) for ts, p in self.timeouts if p not in traced_pids and p not in killed_pids]
        self.timeout_groups = groups
        if self.timeouts:
            by_cat = defaultdict(list)
            for (cat, path, loc), g in groups.items():
                by_cat[cat].append((path, loc, g))
            for cat, items in by_cat.items():
                total = sum(g["count"] for _p, _l, g in items)
                ev = []
                for path, loc, g in sorted(items, key=lambda x: -x[2]["count"]):
                    line = "%dx %s - stuck at %s" % (g["count"], path, loc)
                    if g["code"]:
                        line += ": `%s`" % g["code"]
                    if g["lib"]:
                        line += " (inside %s)" % g["lib"]
                    ev.append(line)
                add("error", "timeout-" + cat,
                    "Worker timeouts while waiting on %s" % CATEGORY_LABEL[cat],
                    "%d request(s) ran longer than the %ss worker timeout; Gunicorn aborted the worker and the client "
                    "got a 502 or a dropped connection." % (total, timeout),
                    FIX[cat], ev, total)
            if untraced:
                old = self.version is not None and tuple(int(x) for x in self.version.split(".")[:2]) < (20, 1)
                if old:
                    why = "Gunicorn before 20.1 does not log where a timed-out worker was; upgrade it to get the traceback."
                elif self.version is None:
                    why = ("Gunicorn before 20.1 does not log where a timed-out worker was; on a newer version the "
                           "log was cut short or its level hides ERROR lines.")
                else:
                    why = ("Gunicorn %s logs a traceback after an abort, so this log is cut short, the error log level "
                           "hides ERROR lines, or the worker died before it could write." % self.version)
                add("error", "timeout-unknown",
                    "Worker timeouts with no traceback",
                    "%d WORKER TIMEOUT line(s) without a traceback of where the worker was. %s" % (len(untraced), why),
                    "Run `py-spy dump --pid <worker pid>` while a request hangs, or call "
                    "`faulthandler.dump_traceback_later(25)` at the start of slow views. In Docker, Gunicorn's "
                    "heartbeat file on a slow overlay /tmp can also cause false timeouts: add `--worker-tmp-dir /dev/shm`."
                    if not self.setting("worker_tmp_dir") else
                    "Run `py-spy dump --pid <worker pid>` while a request hangs, or call "
                    "`faulthandler.dump_traceback_later(25)` at the start of slow views.",
                    ["%s pid %d" % (ts, p) for ts, p in untraced[:5]], len(untraced))

        # ---- signals ---------------------------------------------------------
        kernel_pids = {p for p, _n in self.oom_kernel}
        oom_ev, stuck_ev, other_sig = [], [], Counter()
        for ts, pid, sig in self.signals:
            if sig == "SIGKILL":
                if pid in self.timeout_pids and pid not in kernel_pids:
                    stuck_ev.append("%s pid %d" % (ts, pid))
                else:
                    oom_ev.append("%s pid %d%s" % (ts, pid, self._rss_note(pid) if pid in kernel_pids else ""))
            elif sig not in ("SIGABRT", "SIGTERM", "SIGQUIT", "SIGINT", "SIGHUP"):
                other_sig[sig] += 1
        kernel_only = [(p, n) for p, n in self.oom_kernel
                       if not any(p == s[1] for s in self.signals)]
        if oom_ev or kernel_only:
            ev = oom_ev[:8] + ["kernel killed pid %d (%s)%s" % (p, n, self._rss_note(p).replace(" (kernel OOM killer confirms", ""))
                               for p, n in kernel_only[:5]]
            n = len(oom_ev) + len(kernel_only)
            confirmed = bool(kernel_pids)
            add("error", "oom",
                "Workers killed with SIGKILL - out of memory" + ("" if confirmed else " (likely)"),
                "%d worker(s) were killed by SIGKILL without a worker timeout first. %s" % (
                    n, "The kernel OOM killer lines confirm it." if confirmed else
                    "Gunicorn's own words are 'Perhaps out of memory?'; check `dmesg -T | grep -i -E 'killed process|oom'` "
                    "or `kubectl describe pod` (OOMKilled) to confirm."),
                "Each worker is a full copy of the app: memory = workers x per-worker RSS. Lower `workers` (or use "
                "`--threads` instead of more processes), raise the container memory limit, stream large responses "
                "and files instead of building them in memory, and add `max_requests = 1000` with "
                "`max_requests_jitter = 100` to recycle workers that grow. `preload_app = True` shares the app's "
                "code pages between workers.",
                ev, n)
        if stuck_ev:
            add("warning", "stuck-in-c",
                "Timed-out workers ignored SIGABRT and had to be SIGKILLed",
                "%d worker(s) did not stop after the timeout abort, so the worker was blocked inside C code or a "
                "system call (a driver call, a DNS lookup, a native library) where Python could not run the abort." % len(stuck_ev),
                "Add a timeout at the driver or socket level (connect_timeout, statement_timeout, socket timeouts); "
                "a Python-level timeout cannot interrupt a blocked C call.",
                stuck_ev[:5], len(stuck_ev))
        if other_sig:
            add("error", "crash-signal", "Workers crashed with a signal",
                ", ".join("%s x%d" % (s, n) for s, n in other_sig.items()) + ". SIGSEGV usually means a native "
                "extension crashed (often one that is not fork-safe with `preload_app`).",
                "Check the native libraries loaded in the app (grpc, some DB drivers, ML libraries); try without "
                "`preload_app`, or create those clients after fork in a `post_fork` hook.",
                [], sum(other_sig.values()))

        # ---- boot failures ----------------------------------------------------
        boot_blocks = [b for b in self.blocks if b.kind == "boot"]
        exit3 = [e for e in self.exit_codes if e[2] == 3]
        if boot_blocks or self.failed_boot or self.find_attr or exit3:
            excs = Counter(b.exc or "unknown exception" for b in boot_blocks)
            ev = ["%dx %s" % (n, e) for e, n in excs.most_common(5)] + self.find_attr[:3]
            detail = "The app could not be imported, so workers exit right after booting (exit code 3) and " \
                     "Gunicorn stops ('Reason: Worker failed to boot')."
            fix = "Fix the first exception shown. Usual causes: the wrong APP_MODULE (`module:variable`, e.g. " \
                  "`myproject.wsgi:application` for Django, `main:app` for Flask), running from the wrong directory " \
                  "(`--chdir /app`), a package missing from the image, or a settings/env variable read at import time."
            if any("ModuleNotFoundError" in e or "ImportError" in e for e in excs):
                fix = "A module is missing or the import path is wrong: install the package in the same environment " \
                      "Gunicorn runs in, or fix APP_MODULE / `--chdir` / PYTHONPATH. " + fix
            if self.find_attr:
                fix = "The module was found but not the WSGI object: name the variable after the colon " \
                      "(`app:app`, `app:create_app()`). " + fix
            add("error", "boot", "Workers fail to boot", detail, fix, ev,
                max(len(boot_blocks), self.failed_boot, len(exit3), len(self.find_attr)))
        if self.conn_in_use:
            add("error", "port-in-use", "The bind address is already in use",
                "Gunicorn could not bind %s; another process (an old Gunicorn master, a second container, the "
                "dev server) holds it." % ", ".join(sorted(set(self.conn_in_use))),
                "Find the holder with `ss -ltnp | grep <port>` and stop it, or bind another port.",
                [], len(self.conn_in_use))

        # ---- request errors (not timeouts) ------------------------------------
        if error_blocks:
            c = Counter((b.exc or "unknown").split(":")[0] for b in error_blocks)
            paths = Counter(b.path or "-" for b in error_blocks)
            add("warning", "app-exception", "Unhandled exceptions in requests",
                "%d request(s) raised an exception that reached Gunicorn: %s." % (
                    len(error_blocks), ", ".join("%s x%d" % kv for kv in c.most_common(4))),
                "Read the traceback for each; these are app bugs, not worker settings.",
                ["%dx %s" % (n, p) for p, n in paths.most_common(5)], len(error_blocks))

        # ---- no URI read / invalid ---------------------------------------------
        if self.no_uri >= 3:
            add("warning", "idle-connections", "Connections that sent nothing ('no URI read')",
                "%d connection(s) were opened and never sent a request. With sync workers each one holds a whole "
                "worker until the timeout; load balancers that pre-open connections and slow clients cause this." % self.no_uri,
                "Put nginx in front of Gunicorn (it buffers slow clients), or switch to `--worker-class gthread "
                "--threads 4`; on AWS ALB keep the app's keep-alive longer than the ALB idle timeout only with a "
                "threaded or async worker.",
                [], self.no_uri)
        if self.invalid:
            tls = sum(n for r, n in self.invalid.items() if "Invalid HTTP method" in r or "Invalid HTTP Version" in r)
            add("info", "invalid-requests", "Invalid requests",
                "%d invalid request(s): %s.%s" % (sum(self.invalid.values()),
                                                  ", ".join("%s x%d" % kv for kv in self.invalid.most_common(3)),
                                                  " 'Invalid HTTP method' with binary data is usually HTTPS sent to "
                                                  "the plain-HTTP port, or scanners." if tls else ""),
                "Make sure the load balancer or proxy talks plain HTTP to Gunicorn (TLS ends at the proxy); "
                "ignore scanner noise.", [], sum(self.invalid.values()))

        # ---- restarts --------------------------------------------------------------
        if len(self.boots) >= 10 and self.timeouts == [] and not oom_ev and not self.autorestart:
            add("warning", "restart-storm", "Many worker restarts",
                "%d workers booted in the log window without a timeout or OOM line; workers are exiting "
                "for another reason (exit codes: %s)." % (len(self.boots), ", ".join(
                    "%d x%d" % kv for kv in Counter(e[2] for e in self.exit_codes).most_common(3)) or "none logged"),
                "Look at the lines just before each 'Booting worker' for the reason.", [], len(self.boots))

        # ---- uWSGI ----------------------------------------------------------------------
        if self.harakiri:
            paths = Counter(h[1].split("?")[0] if h[1] else "-" for h in self.harakiri)
            add("error", "harakiri", "uWSGI HARAKIRI: requests ran past the harakiri limit",
                "%d request(s) were killed by uWSGI's harakiri timer (the uWSGI equivalent of a Gunicorn worker "
                "timeout)." % len(self.harakiri),
                "Find what those endpoints wait on (add `py-tracebacker` or `harakiri-verbose = true`), give outbound "
                "calls and queries timeouts below `harakiri`, and move long work to a background job. Keep nginx "
                "`uwsgi_read_timeout` above `harakiri`.",
                ["%dx %s" % (n, p) for p, n in paths.most_common(8)], len(self.harakiri))
        harakiri_pids = {h[0] for h in self.harakiri}
        died9 = [d for d in self.uwsgi_died if d[2] == 9 and d[1] not in harakiri_pids]
        if died9:
            add("error", "oom", "uWSGI workers killed by signal 9 - out of memory (likely)",
                "%d worker(s) died with signal 9 (SIGKILL)%s." % (
                    len(died9), "; the kernel OOM killer lines confirm it" if self.oom_kernel else
                    "" if self.harakiri else "; check `dmesg -T | grep -i killed` to confirm"),
                "Lower `processes`, set `reload-on-rss = 512` (MB) to recycle growing workers, and raise the memory limit.",
                ["worker %d pid %d" % (w, p) for w, p, _s in died9[:5]], len(died9))
        other_died = [d for d in self.uwsgi_died if d[2] != 9]
        if other_died:
            add("error", "crash-signal", "uWSGI workers crashed",
                ", ".join("signal %d" % d[2] for d in other_died[:5]) + "; signal 11 is a native extension crash.",
                "Try `lazy-apps = true` so each worker imports the app after fork.", [], len(other_died))
        if self.uwsgi_queue:
            mx = max(q[2] for q in self.uwsgi_queue)
            add("error", "queue-full", "uWSGI listen queue full",
                "The socket backlog (%d) filled %d time(s): every worker was busy and new connections waited or "
                "were refused." % (mx, len(self.uwsgi_queue)),
                "This is a symptom: workers are stuck on slow requests (see harakiri) or there are too few. Fix the "
                "slow requests first; then raise `listen` (and `net.core.somaxconn`) or add processes/threads.",
                [], len(self.uwsgi_queue))
        if self.uwsgi_noapp:
            add("error", "boot", "uWSGI found no Python application",
                "The module/callable setting did not load ('no python application found'); every request returns 500.",
                "Check `module = myproject.wsgi:application` (or `wsgi-file` + `callable`), `chdir` and the virtualenv; "
                "the import error is printed earlier in the uWSGI startup log.", [], self.uwsgi_noapp)
        if self.uwsgi_sigpipe or self.uwsgi_broken:
            n = sum(self.uwsgi_sigpipe.values()) + self.uwsgi_broken
            add("info", "client-gone", "Clients disconnected before the response (SIGPIPE / broken pipe)",
                "%d response(s) could not be written because the client or nginx had already closed the connection, "
                "usually because nginx timed out first." % n,
                "Compare nginx `uwsgi_read_timeout` with `harakiri`; if these are the slow endpoints, fix them.",
                ["%dx %s" % (c, p) for p, c in self.uwsgi_sigpipe.most_common(5)], n)

        # ---- nginx correlation -----------------------------------------------------
        if self.nginx:
            ev = ["%dx %s %s" % (n, k, p) for (k, p), n in self.nginx.most_common(8)]
            t504 = sum(n for (k, _p), n in self.nginx.items() if k.startswith("504"))
            t502 = sum(n for (k, _p), n in self.nginx.items() if "prematurely" in k)
            ref = sum(n for (k, _p), n in self.nginx.items() if "refused" in k)
            parts = []
            if t502:
                parts.append("%d x 502 'upstream prematurely closed': the app server killed the worker mid-request "
                             "(the timeouts above)" % t502)
            if t504:
                parts.append("%d x 504: nginx gave up first%s, while the worker kept running" % (
                    t504, " after %ss" % self.nginx_read_timeout if self.nginx_read_timeout else ""))
            if ref:
                parts.append("%d x 502 connection refused: nothing listening (Gunicorn down, restarting, or a wrong "
                             "proxy_pass port)" % ref)
            add("info", "nginx", "What users saw in nginx", "; ".join(parts) + ".",
                "The same endpoints should appear in the timeout findings; fix those requests, then line up the "
                "timeouts (see the settings check).", ev, sum(self.nginx.values()))

        # ---- settings ---------------------------------------------------------------
        settings_ev = []
        if self.settings:
            if isinstance(timeout, int) and timeout == 0:
                add("warning", "setting-timeout", "timeout = 0 disables the worker timeout",
                    "Stuck workers are never replaced; one hung call can take a worker out for good.",
                    "Set a timeout (30-60s for web requests) and fix the slow requests instead.", [], 0)
            elif isinstance(timeout, int) and timeout >= 300:
                add("warning", "setting-timeout", "Very long worker timeout (%ss)" % timeout,
                    "A timeout this long hides stuck requests and lets a few slow requests occupy every worker.",
                    "Keep web requests under 30-60s; move long jobs to a background queue and lower the timeout.", [], 0)
            if self.nginx_read_timeout and isinstance(timeout, int) and timeout > self.nginx_read_timeout:
                add("warning", "setting-mismatch",
                    "Gunicorn timeout (%ss) is longer than nginx's read timeout (%ss)" % (timeout, self.nginx_read_timeout),
                    "nginx answers 504 after %ss while the worker keeps working on a response nobody will read, so "
                    "Gunicorn never logs where it was stuck." % self.nginx_read_timeout,
                    "Make nginx wait slightly longer than Gunicorn: `proxy_read_timeout %ds;` with `timeout = %d`, or "
                    "lower the Gunicorn timeout below %ss." % (timeout + 5, timeout, self.nginx_read_timeout), [], 0)
            mr = self.setting("max_requests", 0)
            if isinstance(mr, int) and mr > 0 and not self.setting("max_requests_jitter"):
                add("info", "setting-jitter", "max_requests without max_requests_jitter",
                    "All workers reach max_requests (%d) at about the same time and restart together, which shows "
                    "up as a burst of slow or failed requests." % mr,
                    "Add `max_requests_jitter = %d`." % max(1, mr // 10), [], 0)
            if self.cpus and isinstance(workers, int) and workers > 2 * self.cpus + 1:
                add("warning" if oom_ev or self.oom_kernel else "info", "setting-workers",
                    "%d workers on %d CPU(s)" % (workers, self.cpus),
                    "More than 2 x CPUs + 1 processes add memory use and context switching without more throughput.",
                    "Use `workers = %d`; add `--threads` for I/O-bound apps." % (2 * self.cpus + 1), [], 0)
        if self.timeouts and wc_short in ("sync", "syncworker") and isinstance(workers, int) and workers <= 4 \
                and isinstance(threads, int) and threads <= 1:
            add("warning", "setting-concurrency",
                "Only %d sync worker(s): one slow request blocks a whole worker" % workers,
                "A sync worker serves one request at a time. While %d request(s) wait on a slow call, every other "
                "request queues behind them, so timeouts spread to fast endpoints too." % workers,
                "Fix the slow calls first. Then raise concurrency: `--worker-class gthread --threads 4` (I/O-bound "
                "apps) or more workers if memory allows.", [], 0)
        if self.timeouts and wc_short in ("gevent", "geventworker", "eventlet", "eventletworker"):
            add("warning", "setting-async",
                "Timeouts with a %s worker: something blocks the event loop" % wc_short,
                "An async worker only times out when its event loop stops: CPU-bound code, or a library that is not "
                "patched by monkey-patching (C database drivers such as psycopg2 or mysqlclient, gRPC).",
                "Use a patched or pure-Python driver (psycogreen for psycopg2, PyMySQL), keep CPU work out of "
                "requests, or switch to gthread.", [], 0)
        if not self.settings and self.timeouts:
            settings_ev.append("Settings were not given; defaults assumed (timeout 30, 1 sync worker). Pass the "
                               "Gunicorn command line or gunicorn.conf.py to check them.")

        order = {"error": 0, "warning": 1, "info": 2}
        findings.sort(key=lambda f: (order[f["severity"]], -f["count"]))
        self.findings = findings
        self.notes = settings_ev
        return findings

    # ----------------------------------------------------------------- output
    def summary(self):
        return OrderedDict([
            ("sources", self.sources),
            ("window", [self.first_ts, self.last_ts]),
            ("gunicorn_version", self.version),
            ("worker_timeouts", len(self.timeouts)),
            ("timeouts_with_traceback", sum(g["count"] for g in self.timeout_groups.values())),
            ("sigkill", sum(1 for s in self.signals if s[2] == "SIGKILL")),
            ("worker_boots", len(self.boots)),
            ("uwsgi_harakiri", len(self.harakiri)),
            ("kernel_oom_kills", len(self.oom_kernel)),
            ("nginx_errors", sum(self.nginx.values())),
            ("settings", self.effective_settings()),
        ])

    def effective_settings(self):
        out = OrderedDict()
        defaults = OrderedDict([("workers", 1), ("worker_class", self.worker_class_log or "sync"), ("threads", 1),
                                ("timeout", 30), ("graceful_timeout", 30), ("max_requests", 0)])
        for k, d in defaults.items():
            if k == "worker_class" and k not in self.settings and self.worker_class_log:
                out[k] = "%s (log)" % self.worker_class_log
            elif k in self.settings:
                out[k] = "%s (%s)" % (self.settings[k], self.settings_src.get(k))
            else:
                out[k] = "%s (default)" % d
        for k, v in self.settings.items():
            if k not in out:
                out[k] = "%s (%s)" % (v, self.settings_src.get(k))
        if self.nginx_read_timeout:
            out["nginx proxy_read_timeout"] = "%ss" % self.nginx_read_timeout
        return out

    def verdict(self):
        errs = [f for f in self.findings if f["severity"] == "error"]
        if not self.findings:
            return "No worker problems found."
        if not errs:
            return "No worker failures in the log; %d setting or noise item(s) to review." % len(self.findings)
        top = errs[0]
        return "%s (%d)." % (top["title"], top["count"]) + (
            " %d more problem(s) below." % (len(self.findings) - 1) if len(self.findings) > 1 else "")

    def markdown(self):
        s = self.summary()
        out = ["# Gunicorn / uWSGI worker report", ""]
        out.append("**Verdict:** " + self.verdict())
        out.append("")
        out.append("Input: %s" % ", ".join(s["sources"]) if s["sources"] else "Input: stdin")
        if s["window"][0]:
            out.append("Log window: %s to %s" % tuple(s["window"]))
        counts = []
        for label, key in (("worker timeouts", "worker_timeouts"), ("with traceback", "timeouts_with_traceback"),
                           ("SIGKILL", "sigkill"), ("worker boots", "worker_boots"),
                           ("uWSGI harakiri", "uwsgi_harakiri"), ("kernel OOM kills", "kernel_oom_kills"),
                           ("nginx upstream errors", "nginx_errors")):
            if s[key]:
                counts.append("%s %s" % (s[key], label))
        if counts:
            out.append("Counts: " + ", ".join(counts))
        out.append("")
        if self.timeout_groups:
            out.append("## Timed-out requests")
            out.append("")
            out.append("| Count | Request | Waiting on | Stuck at (app code) |")
            out.append("|---:|---|---|---|")
            for (cat, path, loc), g in sorted(self.timeout_groups.items(), key=lambda kv: -kv[1]["count"]):
                where = loc + (" `%s`" % g["code"] if g["code"] else "")
                out.append("| %d | %s | %s | %s |" % (g["count"], path, CATEGORY_LABEL[cat], where.replace("|", "\\|")))
            out.append("")
        out.append("## Findings")
        out.append("")
        if not self.findings:
            out.append("Nothing to fix: no worker timeouts, kills, boot failures or risky settings found.")
            out.append("")
        for i, f in enumerate(self.findings, 1):
            out.append("### %d. [%s] %s" % (i, f["severity"].upper(), f["title"]))
            out.append("")
            out.append(f["detail"])
            if f["evidence"]:
                out.append("")
                for e in f["evidence"]:
                    out.append("- " + e)
            out.append("")
            out.append("**Fix:** " + f["fix"])
            out.append("")
        if self.gunicorn_lines or self.settings:
            out.append("## Gunicorn settings used")
            out.append("")
            for k, v in s["settings"].items():
                out.append("- %s: %s" % (k, v))
        for n in self.notes:
            out.append("")
            out.append("Note: " + n)
        out.append("")
        return "\n".join(out)

    def as_json(self):
        return json.dumps(OrderedDict([
            ("verdict", self.verdict()),
            ("summary", self.summary()),
            ("timed_out_requests", [
                OrderedDict([("count", g["count"]), ("request", path), ("waiting_on", cat), ("app_frame", loc),
                             ("code", g["code"]), ("library_frame", g["lib"]), ("pids", g["pids"])])
                for (cat, path, loc), g in self.timeout_groups.items()]),
            ("findings", self.findings),
            ("notes", self.notes),
        ]), indent=2)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Explain Gunicorn/uWSGI worker timeouts, kills and boot failures.")
    ap.add_argument("files", nargs="*", help="logs (.log/.gz), gunicorn.conf.py, Dockerfile/Procfile/unit, nginx conf; '-' for stdin")
    ap.add_argument("--cmd", action="append", default=[], help="the gunicorn command line, quoted (repeatable)")
    ap.add_argument("--cpus", type=int, help="CPU count of the host or container limit, for the workers check")
    ap.add_argument("--json", action="store_true", help="JSON output")
    args = ap.parse_args(argv)

    d = Doctor()
    d.cpus = args.cpus
    if not args.files and not args.cmd:
        if sys.stdin.isatty():
            ap.print_usage(sys.stderr)
            print("error: give log or config files, or pipe a log on stdin", file=sys.stderr)
            return 2
        args.files = ["-"]
    for f in args.files:
        if f == "-":
            d.parse_text(sys.stdin.read(), "stdin")
            d.sources.append("stdin")
        else:
            d.read_file(f)
    for c in args.cmd:
        try:
            d._parse_args(shlex.split(c), "--cmd")
        except ValueError:
            print("error: cannot parse --cmd %r" % c, file=sys.stderr)
            return 2
    if not d.recognised:
        print("error: no Gunicorn, uWSGI, nginx or kernel OOM lines and no Gunicorn settings found in the input. "
              "Expected lines like '[2024-05-01 10:00:00 +0000] [12] [CRITICAL] WORKER TIMEOUT (pid:34)'.",
              file=sys.stderr)
        return 2
    d.analyse()
    print(d.as_json() if args.json else d.markdown())
    return 1 if any(f["severity"] in ("error", "warning") for f in d.findings) else 0


if __name__ == "__main__":
    sys.exit(main())
