#!/usr/bin/env python3
"""Find why a Java service hangs or is slow from thread dumps (jstack, jcmd Thread.print, kill -3).

Reports deadlocks, exhausted connection pools (HikariCP, DBCP, Tomcat JDBC, c3p0,
Apache HttpClient), lock contention and who holds the lock, threads stuck on slow
database queries or HTTP calls without timeouts, synchronous logging, regex
backtracking, CPU-heavy app code, and threads stuck in the same place across
several dumps.

Usage:
    python3 thread_dump.py DUMP [DUMP ...] [--package com.example] [--json]

A file may hold several dumps (taken a few seconds apart); several files work too.
Standard library only; reads the files and writes a report to stdout. Exit code 1
when it finds a problem, 2 when the input isn't a thread dump.
"""
import argparse
import json
import re
import sys
from collections import OrderedDict

HEADER = re.compile(r'^"(?P<name>.*)"(?P<rest>.*)$')
STATE = re.compile(r"^\s+java\.lang\.Thread\.State: (?P<state>[A-Z_]+)")
FRAME = re.compile(r"^\s+at (?P<frame>\S.*)$")
WAITING_LOCK = re.compile(r"^\s+- waiting to lock <(?P<addr>0x[0-9a-f]+)> \(a (?P<cls>[^)]+)\)")
PARKING = re.compile(r"^\s+- parking to wait for\s+<(?P<addr>0x[0-9a-f]+)> \(a (?P<cls>[^)]+)\)")
WAITING_ON = re.compile(r"^\s+- waiting on <(?P<addr>0x[0-9a-f]+)> \(a (?P<cls>[^)]+)\)")
LOCKED = re.compile(r"^\s+- locked <(?P<addr>0x[0-9a-f]+)> \(a (?P<cls>[^)]+)\)")
OWNABLE = re.compile(r"^\s+- <(?P<addr>0x[0-9a-f]+)> \(a (?P<cls>[^)]+)\)")
CPU = re.compile(r"\bcpu=(?P<cpu>[\d.]+)ms")
DUMP_START = re.compile(r"^Full thread dump (?P<vm>.+?):?\s*$", re.M)
JVM_DEADLOCK = re.compile(r'^"(?P<name>.+)":\s*\n\s+waiting (?:to lock monitor|for ownable synchronizer) [^\n]*\n\s+which is held by "(?P<holder>.+)"', re.M)

FRAMEWORK = re.compile(
    r"^(java\.|javax\.|jakarta\.|jdk\.|sun\.|com\.sun\.|org\.springframework\.|org\.apache\.|org\.hibernate\.|"
    r"com\.zaxxer\.|io\.netty\.|reactor\.|ch\.qos\.|org\.slf4j\.|com\.fasterxml\.|org\.postgresql\.|com\.mysql\.|"
    r"oracle\.|com\.microsoft\.|org\.mariadb\.|okhttp3\.|okio\.|kotlin\.|kotlinx\.|io\.undertow\.|org\.eclipse\.|"
    r"io\.grpc\.|com\.google\.|io\.micrometer\.|feign\.|redis\.clients\.|io\.lettuce\.|org\.aspectj\.|net\.bytebuddy\.|"
    r"org\.glassfish\.|io\.opentelemetry\.|brave\.|scala\.|akka\.|groovy\.|org\.codehaus\.|com\.mchange\.|org\.quartz\.|"
    r"io\.vertx\.|org\.jboss\.|com\.oracle\.|org\.junit\.|io\.quarkus\.|io\.micronaut\.|com\.amazonaws\.|software\.amazon\.)")

SOCKET_READ = re.compile(r"java\.net\.SocketInputStream\.socketRead0|sun\.nio\.ch\.NioSocketImpl\.(read|park|timedRead)|"
                         r"sun\.nio\.ch\.SocketDispatcher\.read0|sun\.nio\.ch\.Net\.poll|sun\.security\.ssl\.SSLSocketImpl\$AppInputStream\.read")
DB_DRIVER = re.compile(r"^(org\.postgresql\.|com\.mysql\.|oracle\.jdbc\.|com\.microsoft\.sqlserver\.|org\.mariadb\.jdbc\.|org\.h2\.|com\.ibm\.db2\.)")
HTTP_CLIENT = re.compile(r"^(org\.apache\.http\.|org\.apache\.hc\.|okhttp3\.|java\.net\.http\.|jdk\.internal\.net\.http\.|"
                         r"sun\.net\.www\.protocol\.https?\.|org\.springframework\.web\.client\.|feign\.|org\.springframework\.web\.reactive\.function\.client\.)")

# (label, pattern on any frame, extra condition, kind). First match wins, most specific first.
PATTERNS = [
    ("waiting for a database connection",
     re.compile(r"com\.zaxxer\.hikari\.pool\.HikariPool\.getConnection|org\.apache\.commons\.pool2\.impl\.GenericObjectPool\.borrowObject|"
                r"org\.apache\.tomcat\.jdbc\.pool\.ConnectionPool\.borrowConnection|com\.mchange\.v2\.resourcepool\.BasicResourcePool\.awaitAvailable"),
     None, "pool"),
    ("waiting for an HTTP client connection",
     re.compile(r"org\.apache\.http\.pool\.AbstractConnPool\.getPoolEntryBlocking|org\.apache\.hc\.core5\.pool\.(StrictConnPool|LaxConnPool)\.lease|"
                r"org\.apache\.http\.impl\.conn\.PoolingHttpClientConnectionManager\.leaseConnection"),
     None, "http_pool"),
    ("database query", DB_DRIVER, "socket", "db"),
    ("outgoing HTTP call", HTTP_CLIENT, "socket", "http"),
    ("Redis call", re.compile(r"^(redis\.clients\.jedis\.|io\.lettuce\.core\.|org\.redisson\.)"), None, "redis"),
    ("regular expression", re.compile(r"^java\.util\.regex\.Pattern\$"), "runnable_top", "regex"),
    ("synchronous logging", re.compile(r"ch\.qos\.logback\.core\.(OutputStreamAppender|AppenderBase|UnsynchronizedAppenderBase)\.|"
                                       r"org\.apache\.log4j\.Category\.callAppenders|org\.apache\.logging\.log4j\.core\.appender\.OutputStreamManager"),
     "blocked_or_top", "logging"),
    ("class loading", re.compile(r"^java\.lang\.ClassLoader\.loadClass"), "blocked", "classload"),
    ("waiting for another thread", re.compile(r"java\.util\.concurrent\.(CompletableFuture\.(get|join)|FutureTask\.get|CountDownLatch\.await|"
                                              r"CyclicBarrier\.await)|java\.lang\.Thread\.join"), None, "future"),
    ("file I/O", re.compile(r"java\.io\.(FileInputStream\.read|FileOutputStream\.write|RandomAccessFile\.)|sun\.nio\.ch\.FileChannelImpl\.|"
                            r"java\.io\.FileDescriptor\.sync"), "top", "file"),
    ("socket read", SOCKET_READ, "top", "socket"),
    ("Thread.sleep", re.compile(r"^java\.lang\.Thread\.sleep"), "top", "sleep"),
]
IDLE = re.compile(r"java\.util\.concurrent\.ThreadPoolExecutor\.getTask|org\.apache\.tomcat\.util\.threads\.TaskQueue\.(take|poll)|"
                  r"java\.util\.concurrent\.ForkJoinPool\.(awaitWork|runWorker)|sun\.nio\.ch\.(EPoll\.wait|EPollArrayWrapper\.epollWait|"
                  r"KQueue\.poll|WEPoll\.wait|SelectorImpl\.select|EPollSelectorImpl\.doSelect)|io\.netty\.channel\.(nio\.NioEventLoop\.select|"
                  r"epoll\.Native\.epollWait)|sun\.nio\.ch\.Net\.accept|java\.net\.PlainSocketImpl\.socketAccept|"
                  r"sun\.nio\.ch\.ServerSocketChannelImpl\.accept|java\.lang\.ref\.Reference\.waitForReferencePendingList|"
                  r"java\.lang\.ref\.ReferenceQueue\.remove|jdk\.internal\.misc\.InnocuousThread|"
                  r"java\.util\.concurrent\.ScheduledThreadPoolExecutor\$DelayedWorkQueue\.take|java\.util\.TimerThread\.mainLoop|"
                  r"org\.springframework\.scheduling\.concurrent")

ADVICE = {
    "pool": ("Database connection pool exhausted",
             "Every connection is in use and {n} threads are queued for one. Fix what holds the connections first: the "
             "threads below running queries (slow SQL, missing index, long transactions, a transaction kept open during "
             "an HTTP call or a report job sharing the pool). Then size the pool to what the database can take, set "
             "connectionTimeout, and turn on leak detection (Hikari: leakDetectionThreshold) to catch connections "
             "that are never closed."),
    "http_pool": ("HTTP client connection pool exhausted",
                  "{n} threads wait for a pooled HTTP connection. Apache HttpClient allows only a few connections per "
                  "host by default (2 per route in 4.x, 5 in 5.x): raise setDefaultMaxPerRoute/setMaxTotal, always "
                  "consume or close responses, and set connection-request, connect and response timeouts."),
    "db": ("Threads waiting on slow database queries",
           "{n} threads are blocked reading from the database. Find the running SQL on the database side "
           "(pg_stat_activity, SHOW PROCESSLIST, v$session), add the missing index or rewrite the query, and set a "
           "query timeout so one slow query can't hold a thread forever."),
    "http": ("Threads waiting on slow outgoing HTTP calls",
             "{n} threads are blocked reading responses from another service. Set connect and read timeouts (RestTemplate "
             "and HttpURLConnection have none by default), add a circuit breaker, and keep slow calls off request threads."),
    "redis": ("Threads waiting on Redis",
              "{n} threads wait for Redis. Check Redis latency and slow log, the client's pool size and timeouts, and big "
              "keys or KEYS/SMEMBERS calls on large sets."),
    "regex": ("Regular expression running for a long time",
              "{n} threads are evaluating a regular expression. Nested quantifiers such as (a+)+ or (.*)* backtrack "
              "exponentially on some inputs. Fix the pattern (possessive quantifiers, atomic groups, no nested "
              "repeats), limit the input length, or validate without a regex."),
    "logging": ("Threads blocked on synchronous logging",
                "{n} threads wait to write log lines. Use an async appender (logback AsyncAppender, log4j2 async "
                "loggers), log less at INFO, and never log large payloads on hot paths."),
    "classload": ("Class loading contention",
                  "{n} threads wait on the class loader. Usually a warm-up spike; if it lasts, look for code that "
                  "creates classes at runtime (proxies, scripting, reflection-heavy libraries)."),
    "future": ("Threads waiting for other threads",
               "{n} threads block on a Future, latch or join. Check what they wait for; if the work runs in the same "
               "pool as the waiters, the pool can starve itself. Give the waits a timeout."),
    "file": ("Threads doing file I/O",
             "{n} threads are reading or writing files. Check disk latency and whether this work belongs on request threads."),
    "socket": ("Threads waiting on network reads",
               "{n} threads wait on a socket read from code the analyzer doesn't recognise. Find the remote side from "
               "the frames and make sure the client has a read timeout."),
    "sleep": ("Threads sleeping",
              "{n} threads are in Thread.sleep in app code: retry or polling loops. Use scheduled tasks or backoff "
              "with a limit."),
}


ONE = (("{n} threads are", "1 thread is"), ("{n} threads wait", "1 thread waits"),
       ("{n} threads block", "1 thread blocks"), ("{n} threads read", "1 thread reads"))


def count_text(text, n):
    if n == 1:
        for many, one in ONE:
            text = text.replace(many, one)
    return text.format(n=n)


class Thread:
    def __init__(self, name, rest):
        self.name = name
        self.daemon = " daemon" in rest
        m = CPU.search(rest)
        self.cpu = float(m.group("cpu")) if m else None
        self.state = "NO_JAVA_STATE"
        self.frames = []
        self.waits_for = None       # (addr, class, kind)
        self.waiting_on = None
        self.owns = OrderedDict()   # addr -> class
        self.label = None
        self.kind = None
        self.idle = False

    def top(self, n=8):
        return self.frames[:n]


def split_dumps(text):
    starts = [m.start() for m in DUMP_START.finditer(text)]
    if not starts:
        return [(None, text)]
    out = []
    for i, s in enumerate(starts):
        e = starts[i + 1] if i + 1 < len(starts) else len(text)
        vm = DUMP_START.match(text, s).group("vm")
        out.append((vm, text[s:e]))
    return out


def parse_dump(text):
    threads, current, ownable = [], None, False
    for line in text.splitlines():
        if line.startswith('"'):
            m = HEADER.match(line)
            if m and (" tid=" in line or " nid=" in line or " prio=" in line or "#" in line):
                current = Thread(m.group("name"), m.group("rest"))
                threads.append(current)
                ownable = False
                continue
        if current is None:
            continue
        if line.startswith("Found ") and "deadlock" in line:
            current = None
            continue
        m = STATE.match(line)
        if m:
            current.state = m.group("state")
            continue
        m = FRAME.match(line)
        if m:
            current.frames.append(m.group("frame").strip())
            continue
        if "Locked ownable synchronizers" in line:
            ownable = True
            continue
        for rx, kind in ((WAITING_LOCK, "monitor"), (PARKING, "lock")):
            m = rx.match(line)
            if m:
                current.waits_for = (m.group("addr"), m.group("cls"), kind)
                break
        else:
            m = WAITING_ON.match(line)
            if m:
                current.waiting_on = (m.group("addr"), m.group("cls"))
                continue
            m = LOCKED.match(line)
            if m:
                current.owns[m.group("addr")] = m.group("cls")
                continue
            if ownable:
                m = OWNABLE.match(line)
                if m:
                    current.owns[m.group("addr")] = m.group("cls")
    jvm_deadlocks = [(m.group("name"), m.group("holder")) for m in JVM_DEADLOCK.finditer(text)]
    return threads, jvm_deadlocks


def app_frames(frames, package):
    if package:
        own = [f for f in frames if f.startswith(package)]
        if own:
            return own
    return [f for f in frames if not FRAMEWORK.match(f)]


def classify(t):
    if not t.frames:
        t.kind = "jvm"
        return
    top = t.frames[:3]
    for label, rx, cond, kind in PATTERNS:
        hit = next((f for f in t.frames if rx.search(f)), None)
        if hit is None:
            continue
        if cond == "socket" and not any(SOCKET_READ.search(f) for f in t.frames[:12]):
            continue
        if cond == "top" and not any(rx.search(f) for f in top):
            continue
        if cond == "runnable_top" and not (t.state == "RUNNABLE" and any(rx.search(f) for f in t.frames[:6])):
            continue
        if cond == "blocked" and t.state != "BLOCKED":
            continue
        if cond == "blocked_or_top" and not (t.state == "BLOCKED" or any(rx.search(f) for f in top)):
            continue
        t.label, t.kind = label, kind
        return
    lock_wait = t.waits_for is not None and (t.waits_for[2] == "monitor" or "Lock" in t.waits_for[1])
    if not lock_wait and any(IDLE.search(f) for f in t.frames[:12]):
        t.idle, t.kind = True, "idle"
        return
    if lock_wait:
        t.kind = "lock"
        t.label = "waiting for a lock"
        return
    if t.state == "RUNNABLE":
        t.kind = "cpu"
        t.label = "running code"
    else:
        t.kind = "other"


def pool_of(name):
    return re.sub(r"\d+(?!.*\d)", "*", name)


def owners(threads):
    out = {}
    for t in threads:
        for addr in t.owns:
            out.setdefault(addr, t)
    return out


def find_cycles(threads):
    own = owners(threads)
    cycles, seen_sets = [], set()
    for start in threads:
        path, t = [], start
        while t is not None and t not in path:
            path.append(t)
            t = own.get(t.waits_for[0]) if t.waits_for else None
            if t is not None and t is path[-1]:
                t = None
        if t is not None and t in path:
            cyc = path[path.index(t):]
            key = frozenset(x.name for x in cyc)
            if key not in seen_sets:
                seen_sets.add(key)
                cycles.append(cyc)
    return cycles


def describe(t, package):
    af = app_frames(t.frames, package)
    return {"name": t.name, "state": t.state, "doing": t.label or ("idle" if t.idle else t.kind),
            "app_frame": af[0] if af else (t.frames[0] if t.frames else None), "cpu_ms": t.cpu}


def analyze(texts, package=None):
    dumps = []
    for text in texts:
        for vm, part in split_dumps(text):
            threads, jvm_dl = parse_dump(part)
            if threads:
                dumps.append({"vm": vm, "threads": threads, "jvm_deadlocks": jvm_dl})
    report = {"dumps": len(dumps), "vm": None, "threads": 0, "states": {}, "verdict": "no threads found",
              "findings": [], "pools": [], "busy": [], "warnings": []}
    if not dumps:
        report["warnings"].append("No Java threads found. Is this a HotSpot thread dump from jstack, jcmd <pid> "
                                  "Thread.print or kill -3?")
        return report
    last = dumps[-1]
    threads = last["threads"]
    for t in threads:
        classify(t)
    report["vm"] = last["vm"]
    report["threads"] = len(threads)
    for t in threads:
        key = "JVM internal" if t.kind == "jvm" else t.state
        report["states"][key] = report["states"].get(key, 0) + 1
    F = report["findings"]

    def add(kind, title, text, threads_=(), extra=None):
        f = {"kind": kind, "title": title, "advice": text, "threads": [describe(t, package) for t in threads_][:12]}
        if extra:
            f.update(extra)
        F.append(f)

    # 1. Deadlocks: computed from lock owners, plus what the JVM itself reported.
    by_name = {t.name: t for t in threads}
    cycles = find_cycles(threads)
    reported = last["jvm_deadlocks"]
    if not cycles and reported:
        names = []
        for a, b in reported:
            for n in (a, b):
                if n not in names:
                    names.append(n)
        cycles = [[by_name[n] for n in names if n in by_name]]
    for cyc in cycles:
        chain = []
        for i, t in enumerate(cyc):
            nxt = cyc[(i + 1) % len(cyc)]
            af = app_frames(t.frames, package)
            chain.append({"thread": t.name, "waits_for": t.waits_for[0] if t.waits_for else None,
                          "lock_class": t.waits_for[1] if t.waits_for else None, "held_by": nxt.name,
                          "at": af[0] if af else (t.frames[0] if t.frames else None)})
        add("deadlock", "Deadlock between %d threads" % len(cyc),
            "These threads each hold a lock the next one needs, so none of them will ever continue. Take the locks in "
            "one fixed order everywhere, use tryLock with a timeout, or merge them into one lock. A restart is the "
            "only way out for the stuck threads.", cyc, {"cycle": chain, "jvm_reported": bool(reported)})

    deadlocked = {t.name for c in cycles for t in c}
    busy = [t for t in threads if t.kind not in ("idle", "jvm") and t.name not in deadlocked]

    # 2. Pools and slow dependencies, by what the threads are doing.
    groups = OrderedDict()
    for t in busy:
        if t.kind in ADVICE:
            groups.setdefault(t.kind, []).append(t)
    for kind in ("pool", "http_pool"):
        if kind in groups and len(groups[kind]) >= 2:
            title, text = ADVICE[kind]
            holders = groups.get("db" if kind == "pool" else "http", [])
            add(kind, title, count_text(text, len(groups[kind])), groups[kind],
                {"holders": [describe(t, package) for t in holders]})

    # 3. Lock contention: several threads waiting for a lock somebody holds.
    own = owners(threads)
    waiting = OrderedDict()
    for t in busy:
        if t.waits_for and t.waits_for[0] in own and own[t.waits_for[0]] is not t:
            waiting.setdefault(t.waits_for[0], []).append(t)
    for addr, ws in sorted(waiting.items(), key=lambda kv: -len(kv[1])):
        if len(ws) < 2:
            continue
        holder = own[addr]
        doing = holder.label or ("idle" if holder.idle else holder.state.lower())
        add("contention", "%d threads waiting for one lock" % len(ws),
            "Thread \"%s\" holds %s (%s) and is busy with: %s. Do the slow part outside the synchronized block or "
            "lock, keep only the shared-state update inside it, or use a concurrent collection instead of a global lock."
            % (holder.name, addr, own[addr].owns[addr], doing),
            ws, {"lock": addr, "lock_class": own[addr].owns[addr], "holder": describe(holder, package)})

    for kind in ("db", "http", "redis", "regex", "logging", "classload", "future", "file", "socket", "sleep"):
        ts = groups.get(kind, [])
        if (kind == "db" and any(f["kind"] == "pool" for f in F)) or (kind == "http" and any(f["kind"] == "http_pool" for f in F)):
            continue  # already listed as the pool's holders
        minimum = 1 if kind in ("regex",) else 2
        if len(ts) >= minimum:
            title, text = ADVICE[kind]
            add(kind, title, count_text(text, len(ts)), ts)

    # 4. Threads stuck in the same place in every dump.
    if len(dumps) > 1:
        stuck = []
        for t in busy:
            same = True
            for d in dumps[:-1]:
                other = next((o for o in d["threads"] if o.name == t.name), None)
                if other is None or other.top(8) != t.top(8) or other.state != t.state:
                    same = False
                    break
            if same:
                stuck.append(t)
        if stuck:
            add("stuck", "%s in the same place in %s" % ("1 thread" if len(stuck) == 1 else "%d threads" % len(stuck),
                                                          "both dumps" if len(dumps) == 2 else "all %d dumps" % len(dumps)),
                "Their stacks didn't change between dumps: they are hung, or looping in that code. Read the app frame "
                "of each.", stuck)
        cpu_delta = []
        first = {o.name: o for o in dumps[0]["threads"]}
        for t in threads:
            o = first.get(t.name)
            if o and o.cpu is not None and t.cpu is not None and t.cpu - o.cpu > 0:
                cpu_delta.append((t.cpu - o.cpu, t))
        report["cpu_between_dumps"] = [dict(describe(t, package), cpu_ms_between=round(d, 1))
                                       for d, t in sorted(cpu_delta, key=lambda x: -x[0])[:5]]

    cpu_threads = [t for t in busy if t.kind == "cpu" and app_frames(t.frames[:5], package)]
    if cpu_threads and not any(f["kind"] in ("stuck",) for f in F):
        add("cpu", "%s running app code" % ("1 thread" if len(cpu_threads) == 1 else "%d threads" % len(cpu_threads)),
            "These threads were executing your code, not waiting. If CPU is high, profile them (async-profiler or JFR) "
            "and take two more dumps a few seconds apart to see whether they stay in the same place.", cpu_threads)

    pools = OrderedDict()
    for t in threads:
        if t.kind == "jvm":
            continue
        p = pools.setdefault(pool_of(t.name), {"pool": pool_of(t.name), "threads": 0, "busy": 0, "doing": {}})
        p["threads"] += 1
        if not t.idle:
            p["busy"] += 1
            key = t.label or t.kind
            p["doing"][key] = p["doing"].get(key, 0) + 1
    report["pools"] = sorted(pools.values(), key=lambda p: (-p["busy"], -p["threads"]))
    report["busy"] = [describe(t, package) for t in busy][:30]
    order = ["deadlock", "pool", "http_pool", "contention", "regex", "db", "http", "redis", "logging", "stuck",
             "cpu", "classload", "future", "file", "socket", "sleep"]
    F.sort(key=lambda f: order.index(f["kind"]))
    report["verdict"] = F[0]["title"] if F else "no obvious problem"
    if not F:
        report["warnings"].append("Nothing stands out: most threads are idle. If the service was slow when this dump "
                                  "was taken, take 3 dumps 5-10 seconds apart during the slowness, and check GC "
                                  "(GC logs, jstat -gcutil) and CPU.")
    if len(dumps) == 1 and F and F[0]["kind"] not in ("deadlock",):
        report["warnings"].append("One dump is one moment. Take 2-3 more, 5-10 seconds apart, to tell stuck threads "
                                  "from slow ones.")
    return report


def to_markdown(r):
    out = ["# Java thread dump analysis", ""]
    if r["threads"]:
        states = " · ".join("%s %d" % (k, v) for k, v in sorted(r["states"].items(), key=lambda kv: -kv[1]))
        out.append("**%d threads** in %d dump%s%s · %s" % (r["threads"], r["dumps"], "" if r["dumps"] == 1 else "s",
                                                          " · " + r["vm"] if r["vm"] else "", states))
        out.append("")
    out += ["## Verdict: %s" % r["verdict"], ""]
    for i, f in enumerate(r["findings"], 1):
        out += ["### %d. %s" % (i, f["title"]), "", f["advice"], ""]
        if f.get("cycle"):
            out += ['- "%s" waits for `%s` (%s), held by "%s", at `%s`' % (
                c["thread"], c["waits_for"], c["lock_class"], c["held_by"], c["at"]) for c in f["cycle"]]
            if f.get("jvm_reported"):
                out.append("- The JVM reported this deadlock itself.")
            out.append("")
        elif f.get("holder"):
            h = f["holder"]
            out += ['Lock `%s` (%s) is held by "%s" (%s), at `%s`.' % (f["lock"], f["lock_class"], h["name"], h["doing"], h["app_frame"]), ""]
        if not f.get("cycle"):
            out += ['- "%s" (%s): `%s`' % (t["name"], t["doing"], t["app_frame"]) for t in f["threads"]]
            out.append("")
        if f.get("holders"):
            out += ["Holding connections and running queries now:", ""]
            out += ['- "%s": `%s`' % (t["name"], t["app_frame"]) for t in f["holders"]]
            out.append("")
    if r.get("cpu_between_dumps"):
        out += ["## CPU used between the first and last dump", ""]
        out += ['- "%s": %d ms, at `%s`' % (t["name"], t["cpu_ms_between"], t["app_frame"]) for t in r["cpu_between_dumps"]]
        out.append("")
    if r["pools"]:
        out += ["## Thread pools", "", "| Pool | Threads | Busy | Busy doing |", "|---|---|---|---|"]
        for p in r["pools"][:15]:
            doing = ", ".join("%s %d" % (k, v) for k, v in sorted(p["doing"].items(), key=lambda kv: -kv[1]))
            out.append("| %s | %d | %d | %s |" % (p["pool"], p["threads"], p["busy"], doing))
        out.append("")
    for w in r["warnings"]:
        out.append("> Note: %s" % w)
    return "\n".join(out).rstrip() + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Find why a Java service hangs or is slow from thread dumps.")
    ap.add_argument("dumps", nargs="+", help="thread dump files (jstack, jcmd Thread.print, kill -3 output)")
    ap.add_argument("--package", help="your code's package prefix, e.g. com.example (guessed when omitted)")
    ap.add_argument("--json", action="store_true", help="print JSON")
    args = ap.parse_args(argv)
    texts = []
    for path in args.dumps:
        with open(path, encoding="utf-8", errors="replace") as f:
            texts.append(f.read())
    r = analyze(texts, args.package)
    sys.stdout.write(json.dumps(r, indent=2) + "\n" if args.json else to_markdown(r))
    if not r["dumps"]:
        return 2
    return 1 if r["findings"] else 0


if __name__ == "__main__":
    sys.exit(main())
