#!/usr/bin/env python3
"""Explain Go goroutine dumps, panics, deadlocks and data race reports, offline.

Reads a SIGQUIT dump, /debug/pprof/goroutine?debug=1 or ?debug=2, a panic or
fatal error with its traceback, or `go test -race` output. Groups identical
goroutines, finds leaks, lock contention, database/sql pool exhaustion,
unclosed HTTP response bodies, deadlocks, races and recursion.

Usage:
  go_dump.py dump.txt [--module github.com/acme/app] [--json]
  go_dump.py before.txt after.txt          # what grew between two dumps
Exit codes: 0 nothing found, 1 findings, 2 input not recognised.
"""
import argparse
import json
import re
import sys
from collections import Counter, OrderedDict

STD_TOP = {
    "archive", "bufio", "builtin", "bytes", "cmp", "compress", "container", "context",
    "crypto", "database", "debug", "embed", "encoding", "errors", "expvar", "flag", "fmt",
    "go", "hash", "html", "image", "index", "internal", "io", "iter", "log", "maps", "math",
    "mime", "net", "os", "path", "plugin", "reflect", "regexp", "runtime", "slices", "sort",
    "strconv", "strings", "structs", "sync", "syscall", "testing", "text", "time", "unicode",
    "unique", "unsafe", "vendor", "weak",
}

HEADER_RE = re.compile(r"^goroutine (\d+)(?: [^\[\n]*)?\[([^\]]*)\]:\s*$")
FILE_RE = re.compile(r"^\s+(\S+):(\d+)(?:\s|$)")
CREATED_RE = re.compile(r"^created by (\S+?)(?: in goroutine (\d+))?\s*$")
D1_TOTAL_RE = re.compile(r"^goroutine profile: total (\d+)")
D1_GROUP_RE = re.compile(r"^(\d+) @(?: 0x[0-9a-f]+)+\s*$")
D1_FRAME_RE = re.compile(r"^#\s+0x[0-9a-f]+\s+(\S+?)\+0x[0-9a-f]+\s+(\S+):(\d+)")
RACE_ACCESS_RE = re.compile(
    r"^(previous )?((?:atomic )?(?:read|write))(?: of size \d+)? at (0x[0-9a-f]+) by "
    r"(main goroutine|goroutine (\d+)):\s*$", re.I)
RACE_CREATED_RE = re.compile(r"^Goroutine (\d+) \((running|finished)\) created at:")

BLOCKING = {"chan send", "chan receive", "select", "chan send (nil chan)", "chan receive (nil chan)",
            "sync.Mutex.Lock", "sync.RWMutex.Lock", "sync.RWMutex.RLock", "sync.WaitGroup.Wait",
            "sync.Cond.Wait", "semacquire", "sleep", "IO wait"}
LOCK_KINDS = {"sync.Mutex.Lock", "sync.RWMutex.Lock", "sync.RWMutex.RLock"}
INFERRED = "chan or select (debug=1)"
BLOCKING.add(INFERRED)

LEAK_MIN = 50
CONTENTION_MIN = 10
POOL_WAIT_MIN = 5
HTTP_CONN_MIN = 100
OPENER_WARN = 3

MODULE = None


# ---------------------------------------------------------------- frames

def strip_args(line):
    line = line.strip()
    m = re.search(r"\([^()]*\)$", line)
    return line[:m.start()] if m else line


def package_of(func):
    slash = func.rfind("/")
    dot = func.find(".", slash + 1)
    return func[:dot] if dot > 0 else func


def short_func(func):
    """github.com/acme/app/internal/stock.(*Cache).Get -> stock.(*Cache).Get"""
    slash = func.rfind("/")
    return func[slash + 1:] if slash >= 0 else func


def frame_class(func, path):
    if "." not in func:
        return "std"
    pkg = package_of(func)
    top = pkg.split("/")[0]
    if MODULE and pkg.startswith(MODULE):
        return "app"
    if top in STD_TOP:
        return "std"
    if path and ("/pkg/mod/" in path or "/vendor/" in path or "@v" in path):
        return "dep"
    if MODULE and "." in top:
        return "dep"
    return "app"


def short_path(path):
    parts = path.replace("\\", "/").split("/")
    return "/".join(parts[-2:]) if len(parts) > 1 else path


class Goroutine(object):
    def __init__(self, gid, state, count=1):
        self.gid = gid
        self.raw_state = state
        self.count = count
        self.minutes = None
        self.locked = False
        self.frames = []          # (func, path, line)
        self.created_by = None    # (func, path, line, parent)
        if state is not None:
            parts = [p.strip() for p in state.split(",")]
            self.raw_state = parts[0]
            for p in parts[1:]:
                m = re.match(r"(\d+) minutes?", p)
                if m:
                    self.minutes = int(m.group(1))
                elif p == "locked to thread":
                    self.locked = True
        self.kind = None

    def funcs(self):
        return [f[0] for f in self.frames]

    def has(self, *names):
        fs = self.funcs()
        return any(f in names for f in fs)

    def where_frame(self):
        for wanted in ("app", "dep"):
            for f in self.frames:
                if frame_class(f[0], f[1]) == wanted:
                    return f
        for f in reversed(self.frames):
            if f[0] != "runtime.goexit":
                return f
        return None

    def where(self):
        f = self.where_frame()
        if not f:
            return "(no frames)"
        return "%s (%s:%s)" % (short_func(f[0]), short_path(f[1]), f[2])

    def creator(self):
        if self.created_by:
            c = self.created_by
            return "%s (%s:%s)" % (short_func(c[0]), short_path(c[1]), c[2]) if c[1] else short_func(c[0])
        if self.raw_state is None and self.frames:
            entry = self.frames[-1]
            if entry is not self.where_frame():
                return "%s (entry)" % short_func(entry[0])
        return ""

    def signature(self):
        cb = self.created_by[0] if self.created_by else ""
        return (self.kind, tuple(self.funcs()), cb)


def classify(g):
    s = g.raw_state
    if s is None or s in ("semacquire", "waiting"):
        if g.has("sync.(*WaitGroup).Wait"):
            return "sync.WaitGroup.Wait"
        if g.has("sync.(*RWMutex).RLock"):
            return "sync.RWMutex.RLock"
        if g.has("sync.(*RWMutex).Lock"):
            return "sync.RWMutex.Lock"
        if g.has("sync.(*Mutex).Lock", "sync.(*Mutex).lockSlow", "internal/sync.(*Mutex).lockSlow"):
            return "sync.Mutex.Lock"
        if g.has("sync.runtime_notifyListWait", "sync.(*Cond).Wait"):
            return "sync.Cond.Wait"
    if s is not None:
        if s == "runnable" or s.startswith("running"):
            return "running"
        return s
    fs = g.funcs()
    top = fs[:4]
    if any(f in ("runtime.block",) for f in top):
        return "select (no cases)"
    if any(f.startswith("runtime.chanrecv") for f in top):
        return "chan receive"
    if any(f.startswith("runtime.chansend") for f in top):
        return "chan send"
    if any(f == "runtime.selectgo" for f in top):
        return "select"
    if any(f.startswith("internal/poll.runtime_pollWait") or f == "internal/poll.(*pollDesc).wait" for f in fs[:3]):
        return "IO wait"
    if any(f == "time.Sleep" for f in top):
        return "sleep"
    if any(f.startswith("syscall.") or f == "runtime.cgocall" for f in top):
        return "syscall"
    if any(f == "runtime.gopark" for f in top):
        return "waiting"
    # pprof debug=1 hides the leading runtime frames, so channel and select waits are invisible:
    # a stack that starts in app or library code is parked there (running goroutines are rare).
    if fs and frame_class(g.frames[0][0], g.frames[0][1]) != "std":
        return INFERRED
    return "waiting"


# ---------------------------------------------------------------- parsing

def parse(text):
    lines = text.splitlines()
    result = {"preamble": [], "goroutines": [], "races": [], "format": None, "declared_total": None}
    i = 0
    n = len(lines)
    cur = None
    preamble_done = False
    while i < n:
        line = lines[i].rstrip("\r")
        m = HEADER_RE.match(line)
        if m:
            preamble_done = True
            cur = Goroutine(int(m.group(1)), m.group(2))
            if cur.gid != 0:
                result["goroutines"].append(cur)
            result["format"] = result["format"] or "traceback"
            i += 1
            while i < n:
                fl = lines[i].rstrip("\r")
                if not fl.strip() or HEADER_RE.match(fl):
                    break
                cm = CREATED_RE.match(fl.strip())
                if cm:
                    path, lno = "", ""
                    if i + 1 < n:
                        fm = FILE_RE.match(lines[i + 1])
                        if fm:
                            path, lno = fm.group(1), fm.group(2)
                            i += 1
                    cur.created_by = (cm.group(1), path, lno, cm.group(2))
                    i += 1
                    continue
                if fl.startswith("\t") or fl.startswith("..."):
                    i += 1
                    continue
                if i + 1 < n and FILE_RE.match(lines[i + 1]):
                    fm = FILE_RE.match(lines[i + 1])
                    cur.frames.append((strip_args(fl), fm.group(1), fm.group(2)))
                    i += 2
                    continue
                i += 1
            continue
        m = D1_TOTAL_RE.match(line)
        if m:
            result["declared_total"] = int(m.group(1))
            result["format"] = "pprof debug=1"
            preamble_done = True
            i += 1
            continue
        m = D1_GROUP_RE.match(line)
        if m:
            g = Goroutine(None, None, int(m.group(1)))
            result["goroutines"].append(g)
            result["format"] = "pprof debug=1"
            preamble_done = True
            i += 1
            while i < n and lines[i].startswith("#"):
                fm = D1_FRAME_RE.match(lines[i])
                if fm:
                    g.frames.append((fm.group(1), fm.group(2), fm.group(3)))
                i += 1
            continue
        if line.strip() == "WARNING: DATA RACE":
            race, i = parse_race(lines, i + 1)
            result["races"].append(race)
            preamble_done = True
            continue
        if not preamble_done and line.strip():
            result["preamble"].append(line.strip())
        elif line.strip() and not line.startswith("\t") and len(result["preamble"]) < 40:
            if re.match(r"^(panic|fatal error|SIGQUIT|runtime: )", line) or "http: panic serving" in line:
                result["preamble"].append(line.strip())
        i += 1
    for g in result["goroutines"]:
        g.kind = classify(g)
    return result


def parse_race(lines, i):
    race = {"accesses": [], "created": {}}
    cur = None
    n = len(lines)
    while i < n:
        line = lines[i].rstrip("\r")
        if line.startswith("=================="):
            i += 1
            break
        m = RACE_ACCESS_RE.match(line.strip())
        if m:
            cur = {"previous": bool(m.group(1)), "op": m.group(2).lower(), "addr": m.group(3),
                   "goroutine": m.group(5) or "main", "frames": []}
            race["accesses"].append(cur)
            i += 1
            continue
        m = RACE_CREATED_RE.match(line.strip())
        if m:
            cur = {"frames": [], "status": m.group(2)}
            race["created"][m.group(1)] = cur
            i += 1
            continue
        if (cur is not None and line.startswith("  ") and not FILE_RE.match(line)
                and i + 1 < n and FILE_RE.match(lines[i + 1])):
            fm = FILE_RE.match(lines[i + 1])
            cur["frames"].append((strip_args(line), fm.group(1), fm.group(2)))
            i += 2
            continue
        i += 1
    return race, i


# ---------------------------------------------------------------- analysis

PANIC_PATTERNS = [
    (r"assignment to entry in nil map",
     "A map was written before it was created",
     "Create the map before writing: m := make(map[K]V), or in a constructor for struct fields. "
     "A nil map can be read but not written."),
    (r"invalid memory address or nil pointer dereference",
     "Nil pointer dereference",
     "A pointer, interface, map value or returned *T was nil. Check the error returned next to it "
     "before using the value, and guard optional fields."),
    (r"index out of range \[(-?\d+)\] with length (\d+)",
     "Index out of range",
     "Check len() before indexing; an empty slice from a query or split is the usual cause."),
    (r"slice bounds out of range",
     "Slice bounds out of range",
     "Clamp the bounds to len(s) and cap(s) before slicing."),
    (r"integer divide by zero",
     "Integer division by zero",
     "Guard the divisor; a zero count or total is the usual cause."),
    (r"send on closed channel",
     "Send on a closed channel",
     "Only the sender should close a channel, and only once all sends are done. With several senders, "
     "close it after a sync.WaitGroup of the senders finishes, or signal stop through a context instead."),
    (r"close of closed channel",
     "A channel was closed twice",
     "Close it from one place only, or guard it with sync.Once."),
    (r"close of nil channel",
     "A nil channel was closed",
     "The channel was never made: create it with make(chan T) before use."),
    (r"sync: negative WaitGroup counter",
     "WaitGroup.Done called more times than Add",
     "Call wg.Add(1) once per goroutine, before starting it, and Done exactly once (defer wg.Done())."),
    (r"sync: (?:R?[Uu]nlock of unlocked (?:RW)?[Mm]utex|unlock of unlocked mutex)",
     "Unlock of a mutex that is not locked",
     "Lock and Unlock are unbalanced: a defer Unlock plus an explicit Unlock, or an Unlock on a copied "
     "struct. Keep one defer mu.Unlock() right after Lock, and pass structs holding a mutex by pointer."),
    (r"interface conversion",
     "Failed type assertion",
     "Use the two-value form v, ok := x.(T) and handle !ok, or a type switch."),
    (r"concurrent map (?:writes|read and map write|iteration and map write)",
     "Concurrent map access",
     "Two goroutines used one map at the same time without a lock. Guard it with sync.RWMutex (or use "
     "sync.Map for a cache with stable keys), and run the tests with -race to find every place."),
    (r"all goroutines are asleep - deadlock!",
     "Deadlock: every goroutine is blocked",
     "See which goroutine waits for what below: an unbuffered send nobody receives, wg.Wait with a "
     "missing Done, a channel range that is never closed, or a mutex locked twice."),
    (r"stack overflow|goroutine stack exceeds",
     "Stack overflow from unbounded recursion",
     "A function calls itself without reaching its base case (or two methods call each other, such as "
     "String() calling fmt.Sprintf(\"%v\", x) on itself)."),
    (r"out of memory|cannot allocate memory",
     "Out of memory",
     "Take a heap profile (go tool pprof http://host/debug/pprof/heap) before the crash; set GOMEMLIMIT "
     "below the container limit so the GC works harder before the kernel kills the process."),
    (r"makeslice: (?:len|cap) out of range",
     "make() with a negative or huge size",
     "A length computed from input went negative or enormous: validate it before make()."),
]


def describe_crash(preamble):
    msg = None
    kind = None
    for line in preamble:
        m = re.search(r"http: panic serving \S+?:\d+: (.+)$", line)
        if m:
            return "panic", m.group(1), True
        m = re.match(r"^panic: (.+)$", line)
        if m and msg is None:
            msg, kind = m.group(1), "panic"
        m = re.match(r"^fatal error: (.+)$", line)
        if m and msg is None:
            msg, kind = m.group(1), "fatal error"
        if line.startswith("runtime: goroutine stack exceeds") and msg is None:
            msg, kind = "stack overflow", "fatal error"
    return kind, msg, False


def explain_panic(msg):
    for pat, title, fix in PANIC_PATTERNS:
        if re.search(pat, msg):
            return title, fix
    return None, ("A panic raised by the code itself (or a library). Read the message, then the first frame "
                  "of your code below it.")


def recursion(g):
    c = Counter(f[0] for f in g.frames)
    if not c:
        return None
    func, cnt = c.most_common(1)[0]
    if cnt >= 10:
        for f in g.frames:
            if f[0] == func:
                return func, cnt, f
    return None


def receiver_type(func):
    m = re.match(r"^(.*\.\(\*?[A-Za-z_][\w\[\]., ]*\))\.", func)
    return m.group(1) if m else None


def group(goroutines):
    groups = OrderedDict()
    for g in goroutines:
        sig = g.signature()
        if sig not in groups:
            groups[sig] = {"sample": g, "count": 0, "max_minutes": None, "ids": []}
        e = groups[sig]
        e["count"] += g.count
        if g.minutes is not None:
            e["max_minutes"] = max(e["max_minutes"] or 0, g.minutes)
        if g.gid is not None and len(e["ids"]) < 5:
            e["ids"].append(g.gid)
    return sorted(groups.values(), key=lambda e: -e["count"])


def wait_txt(minutes):
    if minutes is None:
        return ""
    if minutes >= 120:
        return "%d h %d min" % (minutes // 60, minutes % 60)
    return "%d min" % minutes


def finding(sev, kind, title, detail, fix, evidence=None):
    return {"severity": sev, "kind": kind, "title": title, "detail": detail, "fix": fix,
            "evidence": evidence or []}


BENIGN = ("net/http.(*conn).serve", "net/http.(*persistConn).readLoop", "net/http.(*persistConn).writeLoop",
          "database/sql.(*DB).connectionOpener", "database/sql.(*Rows).awaitDone",
          "database/sql.(*Tx).awaitDone", "os/signal.signal_recv", "os/signal.loop",
          "net/http.(*Server).Serve", "net.(*netFD).accept", "net/http.(*Transport).dialConn")


def is_benign(g):
    """Idle runtime and library goroutines: a benign frame reached before any app or dependency frame."""
    if g.kind == "select (no cases)":
        return True
    for f in g.frames:
        if any(f[0].startswith(b) for b in BENIGN):
            return True
        if frame_class(f[0], f[1]) != "std":
            return False
    return False


LEAK_FIX = {
    "chan send": "Nobody will ever receive. Usually a function starts a goroutine to send its result, then "
                 "returns early on a timeout or error. Make the channel buffered (make(chan T, 1)) so the send "
                 "always completes, or send inside a select with case <-ctx.Done(): return.",
    "chan receive": "Nobody sends or closes the channel. Close it when the producer finishes (defer close(ch)), "
                    "or receive inside a select with case <-ctx.Done(): return.",
    "select": "Every case waits forever. Add case <-ctx.Done() (and call the cancel func: defer cancel()), "
              "or a timeout case, and make sure the producer closes its channel.",
    "chan send (nil chan)": "The channel is nil: it was never made, and sends on a nil channel block forever. "
                            "Create it with make() before starting the goroutines.",
    "chan receive (nil chan)": "The channel is nil: it was never made, and receives on a nil channel block "
                               "forever. Create it with make() before starting the goroutines.",
    "sync.WaitGroup.Wait": "Done is missing on some path. Put defer wg.Done() first in every worker, and call "
                           "wg.Add before the go statement.",
    "sync.Cond.Wait": "Signal or Broadcast is never called for this condition, or it is called before Wait "
                      "starts. Prefer a channel, which cannot miss a wake-up.",
    "semacquire": "A semaphore (golang.org/x/sync/semaphore, errgroup.SetLimit or a WaitGroup) is never "
                  "released on some path. Release in a defer.",
    "sleep": "Polling loops with time.Sleep that never stop. Use a time.Ticker with select on ctx.Done(), "
             "and Stop the ticker when done.",
    INFERRED: "The debug=1 profile hides whether this is a send, a receive or a select; take ?debug=2 for "
              "the exact state and wait time. Usually a goroutine sends a result nobody waits for any more "
              "(make the channel buffered, size 1) or waits on a channel that is never closed (close it when "
              "the producer is done, or select on ctx.Done()).",
    "IO wait": "Reads with no deadline. Set http.Client.Timeout, net.Conn.SetDeadline, or a context with a "
               "timeout on the request.",
}


def analyze(parsed, previous=None):
    gs = parsed["goroutines"]
    total = sum(g.count for g in gs)
    findings = []
    kind, msg, http_recovered = describe_crash(parsed["preamble"])

    # crash
    if msg:
        title, fix = explain_panic(msg)
        crashed = next((g for g in gs if g.kind == "running"), gs[0] if gs else None)
        evidence = []
        detail = "%s: %s%s" % (kind, msg, "" if msg[-1:] in ".!?" else ".")
        if http_recovered:
            detail += " net/http recovered this panic and closed the connection; the server kept running."
        if crashed:
            rec = recursion(crashed)
            if rec and ("overflow" in msg or "stack exceeds" in msg):
                func, cnt, f = rec
                detail += " %s appears %d times in the stack (%s:%s): that is the recursion." % (
                    short_func(func), cnt, short_path(f[1]), f[2])
            elif "deadlock" not in msg:
                detail += " It happened in goroutine %s at %s." % (crashed.gid, crashed.where())
            for f in crashed.frames[:40]:
                e = "%s  %s:%s" % (short_func(f[0]), f[1], f[2])
                if frame_class(f[0], f[1]) == "app" and e not in evidence:
                    evidence.append(e)
                if len(evidence) >= 4:
                    break
        if "deadlock" in msg:
            blocked = [g for g in gs if g.kind not in ("running",)]
            lines = ["goroutine %s: %s at %s%s" % (g.gid, g.kind, g.where(),
                                                   ", created by " + g.creator() if g.creator() else "")
                     for g in blocked[:8]]
            kinds_now = set(g.kind for g in blocked)
            if "sync.WaitGroup.Wait" in kinds_now and kinds_now & {"chan send", "chan send (nil chan)"}:
                detail += (" The classic case: one goroutine calls wg.Wait() before anyone reads the results, "
                           "while the workers block sending their results, so they never reach wg.Done(). "
                           "Read the results while waiting: start go func() { wg.Wait(); close(results) }() "
                           "and range over results, or make the channel big enough for every result.")
            elif "sync.WaitGroup.Wait" in kinds_now:
                detail += " wg.Wait() never returns: some goroutine skips wg.Done() or wg.Add counts too many."
            elif kinds_now <= {"chan receive", "chan receive (nil chan)"}:
                detail += (" Everyone is receiving and nobody sends: a range over a channel that is never "
                           "closed, or a channel that was never made.")
            findings.append(finding("error", "deadlock", title or "Deadlock", detail, fix, lines))
        elif kind == "fatal error" and "concurrent map" in msg:
            findings.append(finding("error", "concurrent_map", title, detail, fix, evidence))
        else:
            findings.append(finding("error", "panic", title or "Panic", detail, fix, evidence))

    # races
    seen = set()
    for race in parsed["races"]:
        acc = race["accesses"]
        if len(acc) < 2:
            continue
        locs = []
        for a in acc[:2]:
            g = Goroutine(None, "running")
            g.frames = a["frames"]
            locs.append((a, g.where(), g))
        key = tuple(sorted(l[1] for l in locs))
        if key in seen:
            continue
        seen.add(key)
        is_map = any(f[0].startswith("runtime.map") for a in acc[:2] for f in a["frames"][:2])
        what = "a map" if is_map else "a variable"
        detail = "Data race on %s: %s in goroutine %s at %s, and %s in goroutine %s at %s." % (
            what, locs[0][0]["op"], locs[0][0]["goroutine"], locs[0][1],
            locs[1][0]["op"], locs[1][0]["goroutine"], locs[1][1])
        ev = []
        for gid, c in race["created"].items():
            g = Goroutine(None, "running")
            g.frames = c["frames"]
            ev.append("goroutine %s (%s) created at %s" % (gid, c["status"], g.where()))
        fix = ("Guard every access with the same sync.Mutex (sync.RWMutex if reads dominate)%s, or give the "
               "data to one goroutine and talk to it through a channel. Re-run with -race until it reports "
               "nothing." % (", or use sync.Map" if is_map else ", or use sync/atomic for a counter or flag"))
        findings.append(finding("error", "data_race", "Data race between %s and %s" % (
            locs[0][1], locs[1][1]), detail, fix, ev))

    groups = group(gs)

    # database/sql
    pool_waiters = [g for g in gs if g.has("database/sql.(*DB).conn") and g.kind != "running"]
    nwait = sum(g.count for g in pool_waiters)
    openers = sum(g.count for g in gs if g.has("database/sql.(*DB).connectionOpener"))
    rows_open = sum(g.count for g in gs if g.has("database/sql.(*Rows).awaitDone"))
    tx_open = sum(g.count for g in gs if g.has("database/sql.(*Tx).awaitDone"))
    if nwait >= POOL_WAIT_MIN:
        callers = Counter()
        longest = None
        for g in pool_waiters:
            callers[g.where()] += g.count
            if g.minutes is not None:
                longest = max(longest or 0, g.minutes)
        ev = ["%d waiting in %s" % (c, w) for w, c in callers.most_common(4)]
        if rows_open:
            ev.append("%d result sets still open (database/sql.(*Rows).awaitDone)" % rows_open)
        if tx_open:
            ev.append("%d transactions still open (database/sql.(*Tx).awaitDone)" % tx_open)
        cause = []
        if rows_open:
            cause.append("%d open result sets hold connections: a Query whose rows are never closed or "
                         "not read to the end" % rows_open)
        if tx_open:
            cause.append("%d open transactions hold connections: a Begin without Commit or Rollback on "
                         "some path, or slow work inside the transaction" % tx_open)
        detail = "%d goroutines are waiting for a database connection%s. Every connection allowed by " \
                 "SetMaxOpenConns is in use. %s" % (
                     nwait, " (longest %s)" % wait_txt(longest) if longest else "",
                     ("; ".join(cause) + ".") if cause else
                     "No open Rows or Tx goroutines show up, so look for slow queries or connections held "
                     "across slow calls (HTTP, locks) while a transaction is open.")
        findings.append(finding(
            "error", "db_pool", "database/sql pool exhausted: %d goroutines waiting for a connection" % nwait,
            detail,
            "Close every result set (defer rows.Close() right after the error check, and check rows.Err()), "
            "end every transaction (defer tx.Rollback() right after Begin; Commit makes it a no-op), keep "
            "network calls out of transactions, pass a context with a timeout to QueryContext, then size "
            "SetMaxOpenConns to what the database allows.", ev))
    if openers > OPENER_WARN:
        findings.append(finding(
            "error" if openers > 20 else "warning", "db_open",
            "%d separate *sql.DB pools are open" % openers,
            "Each sql.Open starts a pool with its own connectionOpener goroutine; %d of them means sql.Open "
            "is called per request, per tenant or per job, and the pools are never closed. Each keeps idle "
            "connections, so the database runs out of connections long before the app is busy." % openers,
            "Open one *sql.DB at start-up, share it (it is safe for concurrent use), and Close() any extra "
            "pool you really need when its work ends."))

    # net/http client
    rl = [g for g in gs if g.has("net/http.(*persistConn).readLoop")]
    nrl = sum(g.count for g in rl)
    if nrl >= HTTP_CONN_MIN:
        waiting_body = sum(g.count for g in rl if g.kind != "IO wait")
        idle = sum(g.count for g in rl if g.kind == "IO wait")
        longest = max([g.minutes for g in rl if g.minutes is not None] or [0]) or None
        if waiting_body >= idle:
            title = "%d HTTP client connections held by unread response bodies" % waiting_body
            detail = ("%d HTTP client connections (persistConn.readLoop) are open, %d of them waiting for the "
                      "response body to be read or closed%s. Each also keeps a writeLoop goroutine and a "
                      "socket." % (nrl, waiting_body, ", the longest for %s" % wait_txt(longest) if longest else ""))
            fix = ("After every request: defer resp.Body.Close() right after the error check, and drain the body "
                   "(io.Copy(io.Discard, resp.Body)) when you don't read it all, so the connection goes back "
                   "to the pool. This includes error responses (status 4xx/5xx).")
        else:
            title = "%d idle HTTP client connections" % nrl
            detail = ("%d HTTP client connections (persistConn.readLoop) are open and %d of them sit idle. "
                      "That many idle connections usually means a new http.Client with its own Transport is "
                      "built per request, so connections are never reused, or one Transport talks to many "
                      "hosts with no IdleConnTimeout." % (nrl, idle))
            fix = ("Create one http.Client (or one Transport) at start-up and reuse it; set "
                   "Transport.IdleConnTimeout (for example 90s) and MaxIdleConnsPerHost. Never build a "
                   "Transport inside a handler.")
        findings.append(finding("warning", "http_client", title, detail, fix))

    # lock contention
    lock_groups = OrderedDict()
    for g in gs:
        if g.kind in LOCK_KINDS:
            lock_groups.setdefault(g.where(), []).append(g)
    for where, ws in lock_groups.items():
        cnt = sum(g.count for g in ws)
        if cnt < CONTENTION_MIN:
            continue
        sample = ws[0]
        wf = sample.where_frame()
        recv = receiver_type(wf[0]) if wf else None
        pkg = package_of(wf[0]) if wf else None
        holders = []
        for g in gs:
            if g.kind in LOCK_KINDS or g in ws:
                continue
            fs = g.funcs()
            if recv and any(f.startswith(recv + ".") for f in fs):
                holders.append(g)
            elif not recv and pkg and any(package_of(f) == pkg for f in fs) and frame_class(fs[0], "") != "app":
                holders.append(g)
        kinds = Counter(g.kind for g in ws)
        longest = max([g.minutes for g in ws if g.minutes is not None] or [0]) or None
        detail = "%d goroutines wait for one lock at %s (%s)%s." % (
            cnt, where, ", ".join("%s %d" % (k, v) for k, v in kinds.items()),
            ", the longest for %s" % wait_txt(longest) if longest else "")
        ev = []
        if holders:
            detail += " The holder is a goroutine that is inside %s but not waiting for the lock:" % (
                short_func(recv) if recv else short_func(pkg))
            for h in holders[:3]:
                ev.append("goroutine %s: %s at %s%s" % (h.gid, h.kind, h.where(),
                                                         ", %s" % wait_txt(h.minutes) if h.minutes else ""))
        rw = "sync.RWMutex.Lock" in kinds and "sync.RWMutex.RLock" in kinds
        fix = ("Do not hold the lock across slow work: copy what you need under the lock, unlock, then do the "
               "I/O, network or channel operation. ")
        if rw:
            fix += ("A waiting writer (RWMutex.Lock) blocks every new RLock, so one slow reader stalls everyone; "
                    "a goroutine that calls RLock twice while a writer waits deadlocks itself. ")
        if any(h.kind in ("chan send", "chan receive", "select") for h in holders):
            fix += "A holder is blocked on a channel while holding the lock: that can deadlock. "
        findings.append(finding("warning" if not holders or not longest or longest < 10 else "error",
                                "lock", "Lock contention: %d goroutines waiting at %s" % (cnt, where),
                                detail, fix.strip(), ev))

    growth = []
    btotal = None
    if previous is not None:
        before = Counter()
        for g in previous["goroutines"]:
            before[g.where()] += g.count
        btotal = sum(g.count for g in previous["goroutines"])
        now = Counter()
        state_of = {}
        for g in gs:
            now[g.where()] += g.count
            state_of.setdefault(g.where(), g.kind)
        for where, cnt in now.most_common():
            b = before.get(where, 0)
            if cnt - b >= 10 and cnt > b * 1.2:
                growth.append({"state": state_of[where], "where": where, "before": b, "after": cnt})
    grew = dict((x["where"], x) for x in growth)

    # leaks
    lock_wheres = set(lock_groups)
    leak_wheres = set()
    for e in groups:
        g = e["sample"]
        if e["count"] < LEAK_MIN or g.kind not in BLOCKING or g.kind in LOCK_KINDS or is_benign(g):
            continue
        if g.has("database/sql.(*DB).conn") or g.where() in lock_wheres:
            continue
        share = e["count"] * 100.0 / max(total, 1)
        if not (e["max_minutes"] is None or e["max_minutes"] >= 5 or share >= 30 or g.where() in grew):
            continue
        if g.kind == "IO wait" and not e["max_minutes"]:
            continue
        detail = "%d goroutines are blocked in %s at %s%s%s, %.0f%% of all goroutines." % (
            e["count"], g.kind, g.where(),
            ", created by " + g.creator() if g.creator() else "",
            ", the longest for %s" % wait_txt(e["max_minutes"]) if e["max_minutes"] else "", share)
        if g.where() in grew:
            x = grew[g.where()]
            detail += " The group grew from %d to %d between the two dumps." % (x["before"], x["after"])
        leak_wheres.add(g.where())
        findings.append(finding("warning", "leak", "Probable goroutine leak: %d blocked in %s at %s" % (
            e["count"], g.kind, g.where()), detail, LEAK_FIX.get(g.kind, LEAK_FIX["select"])))

    other_growth = [x for x in growth if x["where"] not in leak_wheres]
    if other_growth:
        top = other_growth[0]
        findings.append(finding(
            "warning", "growth", "Goroutines growing: %d -> %d in %s at %s" % (
                top["before"], top["after"], top["state"], top["where"]),
            "Between the two dumps the total went from %d to %d. A group that keeps growing is a leak even "
            "when it looks harmless in one dump." % (btotal, total),
            LEAK_FIX.get(top["state"], LEAK_FIX["select"]),
            ["%s at %s: %d -> %d" % (x["state"], x["where"], x["before"], x["after"]) for x in other_growth[:5]]))

    order = {"error": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: order[f["severity"]])
    states = Counter()
    longest_by_state = {}
    for g in gs:
        states[g.kind] += g.count
        if g.minutes is not None:
            longest_by_state[g.kind] = max(longest_by_state.get(g.kind, 0), g.minutes)
    src = parsed["format"] or ("race report" if parsed["races"] else None)
    if msg and src == "traceback":
        src = "%s traceback" % kind
    elif any(l.startswith("SIGQUIT") for l in parsed["preamble"]):
        src = "SIGQUIT dump"
    elif src == "traceback":
        src = "goroutine dump (debug=2 format)"
    if parsed["races"] and not gs:
        src = "go test -race / -race build output"
    if findings:
        verdict = findings[0]["title"]
        if len(findings) > 1:
            verdict += " (and %d more finding%s)" % (len(findings) - 1, "s" if len(findings) > 2 else "")
    else:
        verdict = "No leak, deadlock, contention or crash found in %d goroutines" % total
    return {
        "verdict": verdict,
        "source": src,
        "total": total,
        "declared_total": parsed["declared_total"],
        "states": [{"state": k, "count": v, "longest_wait_min": longest_by_state.get(k)}
                   for k, v in states.most_common()],
        "groups": [{"count": e["count"], "state": e["sample"].kind, "longest_wait_min": e["max_minutes"],
                    "where": e["sample"].where(), "created_by": e["sample"].creator(),
                    "sample_ids": e["ids"]} for e in groups],
        "growth": growth,
        "findings": findings,
    }


# ---------------------------------------------------------------- output

def md_escape(s):
    return str(s).replace("|", "\\|")


def to_markdown(res, top=10):
    out = ["# Go goroutine dump report", ""]
    out.append("**Verdict:** %s" % res["verdict"])
    out.append("")
    meta = "Input: %s" % res["source"]
    if res["total"]:
        meta += ", %d goroutine%s" % (res["total"], "" if res["total"] == 1 else "s")
    out.append(meta + ".")
    out.append("")
    if res["findings"]:
        out.append("## Findings")
        out.append("")
        for n, f in enumerate(res["findings"], 1):
            out.append("### %d. %s (%s)" % (n, f["title"], f["severity"]))
            out.append("")
            out.append(f["detail"])
            out.append("")
            for e in f["evidence"]:
                out.append("- %s" % e)
            if f["evidence"]:
                out.append("")
            out.append("**Fix:** %s" % f["fix"])
            out.append("")
    if res["growth"]:
        out.append("## Growth between the two dumps")
        out.append("")
        out.append("| Before | After | State | Where |")
        out.append("|---:|---:|---|---|")
        for x in res["growth"][:top]:
            out.append("| %d | %d | %s | %s |" % (x["before"], x["after"], x["state"], md_escape(x["where"])))
        out.append("")
    if res["states"]:
        out.append("## Goroutines by state")
        out.append("")
        out.append("| State | Count | Longest wait |")
        out.append("|---|---:|---|")
        for s in res["states"]:
            out.append("| %s | %d | %s |" % (s["state"], s["count"], wait_txt(s["longest_wait_min"])))
        out.append("")
        out.append("## Largest groups (identical stacks)")
        out.append("")
        out.append("| Count | State | Longest wait | Where | Created by |")
        out.append("|---:|---|---|---|---|")
        for e in res["groups"][:top]:
            out.append("| %d | %s | %s | %s | %s |" % (e["count"], e["state"], wait_txt(e["longest_wait_min"]),
                                                     md_escape(e["where"]), md_escape(e["created_by"])))
        if len(res["groups"]) > top:
            out.append("")
            out.append("%d more groups not shown (--top to change)." % (len(res["groups"]) - top))
        out.append("")
    return "\n".join(out)


def recognised(parsed):
    return bool(parsed["goroutines"] or parsed["races"])


def read(path):
    if path == "-":
        return sys.stdin.read()
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def main(argv=None):
    global MODULE
    ap = argparse.ArgumentParser(description="Explain Go goroutine dumps, panics, deadlocks and races.")
    ap.add_argument("files", nargs="+", help="dump file(s); with two, the first is the earlier dump")
    ap.add_argument("--module", help="your module path, e.g. github.com/acme/app (marks your frames)")
    ap.add_argument("--top", type=int, default=10, help="groups to list (default 10)")
    ap.add_argument("--json", action="store_true", help="print JSON")
    args = ap.parse_args(argv)
    MODULE = args.module
    if len(args.files) > 2:
        print("Pass one dump, or two dumps taken some minutes apart.")
        return 2
    parsed = []
    for p in args.files:
        try:
            text = read(p)
        except (IOError, OSError) as e:
            print("Cannot read %s: %s" % (p, e))
            return 2
        r = parse(text)
        if not recognised(r):
            print("No goroutine traceback, pprof goroutine profile or race report found in %s. Expected lines "
                  "like 'goroutine 12 [chan receive]:', 'goroutine profile: total 340' or "
                  "'WARNING: DATA RACE'." % p)
            return 2
        parsed.append(r)
    res = analyze(parsed[-1], parsed[0] if len(parsed) == 2 else None)
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(to_markdown(res, args.top))
    return 1 if any(f["severity"] in ("error", "warning") for f in res["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
