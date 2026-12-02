#!/usr/bin/env python3
"""Find what blocked an Android app's main thread in an ANR trace.

Reads a traces.txt, the "VM TRACES AT LAST ANR" part of a bugreport, or a
Play Console ANR stack, and reports what the main thread was doing, who held
the lock it waited for, deadlock cycles, and the likely fix.

Usage:
    python3 anr_triage.py TRACE_FILE [--package com.example.app] [--json]

Standard library only. Reads the file it is given and writes to stdout.
"""
import argparse
import json
import re
import sys

THREAD_HEADER = re.compile(r'^"(?P<name>.*)"(?P<daemon> daemon)?(?: prio=(?P<prio>\d+))?(?: tid=(?P<tid>\d+))?\s*(?P<state>\S+)?')
FRAME = re.compile(r'^\s*(?:at |native: #\d+ pc [0-9a-f]+\s+)(?P<frame>.+)$')
WAITING_LOCK = re.compile(r'- waiting to lock <(?P<addr>0x[0-9a-f]+)> \((?:a )?(?P<cls>[^)]*)\)(?: held by (?:thread|tid=)\s*(?P<tid>\d+))?')
LOCKED = re.compile(r'- locked <(?P<addr>0x[0-9a-f]+)>')
WAITING_ON = re.compile(r'- (?:waiting on|parking to wait for) <(?P<addr>0x[0-9a-f]+)>')
PROCESS = re.compile(r'^----- pid (?P<pid>\d+) at (?P<time>.+?) -----$')
CMDLINE = re.compile(r'^Cmd line: (?P<cmd>\S+)')
REASON = re.compile(r'^(?:Subject|Reason): (?P<reason>.+)$', re.MULTILINE)

# Frame patterns that mean "the main thread is waiting on something slow", most
# specific first: a database query also shows file frames, and runBlocking shows a
# park on top, so the first pattern found anywhere on the stack names the cause.
BLOCKING_PATTERNS = [
    ("SharedPreferences commit", re.compile(r"SharedPreferencesImpl\$EditorImpl\.commit"),
     "commit() writes to disk synchronously. Use apply(), or DataStore, and never commit() on the main thread."),
    ("SharedPreferences first load", re.compile(r"SharedPreferencesImpl\.awaitLoadedLocked"),
     "The first read waits for the whole prefs file to load from disk. Pre-load it on a background "
     "thread at startup, shrink the file, or move to DataStore."),
    ("QueuedWork flush", re.compile(r"android\.app\.QueuedWork\.waitToFinish"),
     "Pending apply() writes are flushed on the main thread when an Activity or Service stops. "
     "Write less, or less often, through SharedPreferences."),
    ("database", re.compile(r"android\.database\.sqlite\.|androidx\.room\.|net\.zetetic\.database"),
     "A database query or transaction on the main thread. Run it on a background dispatcher "
     "(Room: suspend DAO functions or Flow)."),
    ("ContentResolver", re.compile(r"android\.content\.ContentResolver\.(query|insert|update|delete|call|openInputStream)"),
     "A ContentProvider call on the main thread, often into another process. Move it to a background thread."),
    ("network", re.compile(r"java\.net\.|okhttp3\.|com\.android\.okhttp\.|javax\.net\.ssl|org\.conscrypt"),
     "Network I/O on the main thread. Use an async call or a background dispatcher."),
    ("file I/O", re.compile(r"java\.io\.File(Input|Output)Stream|java\.io\.RandomAccessFile|libcore\.io\.|java\.nio\.file|android\.os\.FileUtils"),
     "File reads or writes on the main thread. Move them to Dispatchers.IO."),
    ("bitmap decode", re.compile(r"android\.graphics\.BitmapFactory\.decode|android\.graphics\.ImageDecoder\.decode"),
     "Decoding an image on the main thread. Use an image loader (Coil, Glide) or decode in the background."),
    ("runBlocking", re.compile(r"kotlinx\.coroutines\.BuildersKt(__BuildersKt)?\.runBlocking"),
     "runBlocking on the main thread waits for the whole coroutine. Launch from a lifecycle scope instead."),
    ("waiting for another thread", re.compile(
        r"java\.lang\.Thread\.join|java\.util\.concurrent\.CountDownLatch\.await|java\.util\.concurrent\.FutureTask\.get"
        r"|java\.util\.concurrent\.CompletableFuture\.(get|join)|java\.util\.concurrent\.Semaphore\.acquire"),
     "The main thread waits for another thread to finish. Look at that thread below, and replace the wait with a callback or coroutine."),
    ("binder call", re.compile(r"android\.os\.BinderProxy\.transact|android\.os\.Binder\.transact"),
     "A synchronous IPC call into another process (a system service or another app). "
     "Move the call off the main thread, or cache its result."),
    ("Object.wait / park", re.compile(r"java\.lang\.Object\.wait|sun\.misc\.Unsafe\.park|jdk\.internal\.misc\.Unsafe\.park|java\.util\.concurrent\.locks\.LockSupport\.park"),
     "The main thread is parked waiting for a signal. Find the thread meant to signal it."),
    ("Thread.sleep", re.compile(r"java\.lang\.Thread\.sleep"),
     "Thread.sleep on the main thread. Use a delayed message, Handler.postDelayed or delay() in a coroutine."),
]

IDLE = re.compile(r"android\.os\.MessageQueue\.nativePollOnce")
FRAMEWORK = re.compile(r"^(android\.|androidx\.|java\.|javax\.|kotlin\.|kotlinx\.|com\.android\.|dalvik\.|libcore\.|sun\.|jdk\.|com\.google\.android\.gms\.|okhttp3\.|okio\.|art::|/system/|/apex/)")


class Thread:
    def __init__(self, name, tid, state, daemon):
        self.name = name
        self.tid = tid
        self.state = state or "Unknown"
        self.daemon = daemon
        self.frames = []
        self.waiting_lock = None  # (addr, class, holder tid)
        self.locked = set()
        self.waiting_on = set()

    def as_dict(self):
        return {"name": self.name, "tid": self.tid, "state": self.state, "frames": self.frames[:25]}


def parse(text):
    """Returns (process info, threads by tid, list of threads in order)."""
    info = {"pid": None, "time": None, "package": None, "reason": None}
    m = REASON.search(text)
    if m:
        info["reason"] = m.group("reason").strip()
    threads, order, current = {}, [], None
    for raw in text.splitlines():
        line = raw.rstrip()
        pm = PROCESS.match(line)
        if pm:
            # A trace file can hold several processes; keep the first one (the app that froze).
            if info["pid"] is not None and order:
                break
            info["pid"], info["time"] = pm.group("pid"), pm.group("time").strip()
            continue
        cm = CMDLINE.match(line)
        if cm and info["package"] is None:
            info["package"] = cm.group("cmd")
            continue
        if line.startswith('"'):
            tm = THREAD_HEADER.match(line)
            if tm:
                tid = tm.group("tid") or str(len(order) + 1)
                current = Thread(tm.group("name"), tid, tm.group("state"), bool(tm.group("daemon")))
                threads[tid] = current
                order.append(current)
                continue
        if current is None:
            continue
        fm = FRAME.match(line)
        if fm:
            current.frames.append(fm.group("frame").strip())
            continue
        wm = WAITING_LOCK.search(line)
        if wm:
            current.waiting_lock = (wm.group("addr"), wm.group("cls"), wm.group("tid"))
            continue
        lm = LOCKED.search(line)
        if lm:
            current.locked.add(lm.group("addr"))
            continue
        om = WAITING_ON.search(line)
        if om:
            current.waiting_on.add(om.group("addr"))
    return info, threads, order


def find_main(threads, order):
    for t in order:
        if t.name == "main":
            return t
    return threads.get("1")


def lock_holder(threads, thread):
    """The thread holding the lock `thread` waits for, from 'held by' or from '- locked'."""
    if not thread.waiting_lock:
        return None
    addr, _, tid = thread.waiting_lock
    if tid and tid in threads:
        return threads[tid]
    for t in threads.values():
        if addr in t.locked and t is not thread:
            return t
    return None


def deadlock_cycle(threads, start):
    """Follows 'waiting to lock ... held by' from start; returns the cycle if it comes back."""
    seen, path, t = set(), [], start
    while t is not None and t.tid not in seen:
        seen.add(t.tid)
        path.append(t)
        t = lock_holder(threads, t)
    if t is not None and t in path:
        return path[path.index(t):]
    return None


def app_frames(frames, package):
    if package:
        prefix = package.split(":")[0]
        own = [f for f in frames if f.startswith(prefix)]
        if own:
            return own
    return [f for f in frames if not FRAMEWORK.match(f)]


def classify(thread):
    """The most specific blocking pattern anywhere on the stack, and the topmost frame matching it."""
    for label, pattern, advice in BLOCKING_PATTERNS:
        for frame in thread.frames:
            if pattern.search(frame):
                return label, frame, advice
    return None


def analyze(text, package=None):
    info, threads, order = parse(text)
    if package:
        info["package"] = package
    main = find_main(threads, order)
    report = {"process": info, "main": None, "verdict": None, "culprit_frame": None, "advice": None,
              "lock": None, "deadlock": None, "app_frames": [], "other_busy_threads": [], "warnings": []}
    if not order:
        report["verdict"] = "no threads found"
        report["warnings"].append("No thread stacks were found. Is this an ANR trace (traces.txt or the "
                                  "'VM TRACES AT LAST ANR' section of a bugreport)?")
        return report
    if main is None:
        report["verdict"] = "no main thread"
        report["warnings"].append('No "main" thread in the trace; the dump may be from another process or truncated.')
        return report

    report["main"] = main.as_dict()
    report["app_frames"] = app_frames(main.frames, info["package"])[:8]
    cycle = deadlock_cycle(threads, main)
    holder = lock_holder(threads, main)

    if cycle:
        report["verdict"] = "deadlock"
        report["deadlock"] = [{"thread": t.name, "tid": t.tid, "waits_for": t.waiting_lock[0] if t.waiting_lock else None,
                               "top_app_frame": (app_frames(t.frames, info["package"]) or t.frames or ["?"])[0]} for t in cycle]
        report["advice"] = ("The threads below each hold a lock the next one wants. Take the locks in one fixed order "
                            "everywhere, hold them for less time, or replace the shared lock with a single-threaded "
                            "dispatcher or Mutex.")
    elif holder is not None:
        report["verdict"] = "blocked on a lock"
        addr, cls, _ = main.waiting_lock
        held = classify(holder)
        report["lock"] = {"address": addr, "class": cls, "holder": holder.as_dict(),
                          "holder_doing": held[0] if held else None, "holder_frame": held[1] if held else None}
        report["advice"] = ("The main thread waits for a lock that thread \"%s\" holds%s. Don't take that lock on the "
                            "main thread, or don't hold it during slow work on the other thread."
                            % (holder.name, " while doing " + held[0] if held else ""))
    elif main.waiting_lock:
        report["verdict"] = "blocked on a lock"
        report["lock"] = {"address": main.waiting_lock[0], "class": main.waiting_lock[1], "holder": None}
        report["advice"] = "The main thread waits for a lock, but the trace doesn't show which thread holds it."
        report["warnings"].append("Lock holder not in the trace; it may be in another process or the dump is partial.")
    else:
        found = classify(main)
        if found:
            report["verdict"], report["culprit_frame"], report["advice"] = found
        # Native frames (epoll) sit above nativePollOnce on an idle looper.
        elif any(IDLE.search(f) for f in main.frames[:4]):
            report["verdict"] = "main thread idle"
            report["advice"] = ("The main thread was idle when the dump was taken, so its stack is not the cause. The "
                                "slow work already finished, or the ANR is a broadcast, service or ContentProvider "
                                "timeout. Check the ANR reason, other busy threads below, and CPU load.")
        elif main.state.lower() in ("runnable", "native", "suspended") and report["app_frames"]:
            report["verdict"] = "busy on the main thread"
            report["culprit_frame"] = report["app_frames"][0]
            report["advice"] = ("The main thread was running app code. Profile that code path; move heavy "
                                "computation off the main thread or split it into smaller pieces.")
        else:
            report["verdict"] = "unclear"
            report["advice"] = "No known blocking pattern on the main thread; read the full stack below."

    for t in order:
        if t is main:
            continue
        if t.state.lower() == "runnable" and app_frames(t.frames, info["package"]):
            report["other_busy_threads"].append({"name": t.name, "tid": t.tid,
                                                 "top_app_frame": app_frames(t.frames, info["package"])[0]})
    if info["reason"] is None:
        report["warnings"].append("No ANR reason in the input; include the 'Subject:' or 'Reason:' line if you have it.")
    return report


def to_markdown(r):
    out = ["# ANR triage", ""]
    p = r["process"]
    if p.get("package") or p.get("pid"):
        out.append("**Process:** %s (pid %s) at %s" % (p.get("package") or "?", p.get("pid") or "?", p.get("time") or "?"))
    if p.get("reason"):
        out.append("**ANR reason:** %s" % p["reason"])
    out += ["", "## Verdict: %s" % r["verdict"], ""]
    if r.get("advice"):
        out += [r["advice"], ""]
    if r.get("culprit_frame"):
        out += ["**Where:** `%s`" % r["culprit_frame"], ""]
    if r.get("lock"):
        lk = r["lock"]
        out.append("**Lock:** `%s` (%s)" % (lk["address"], lk["class"]))
        if lk.get("holder"):
            h = lk["holder"]
            out.append('**Held by:** "%s" (tid %s, %s)%s' % (h["name"], h["tid"], h["state"],
                       ", doing " + lk["holder_doing"] if lk.get("holder_doing") else ""))
            out += ["", "Holder's stack (top):", "```"] + h["frames"][:12] + ["```"]
        out.append("")
    if r.get("deadlock"):
        out.append("**Deadlock cycle:**")
        for d in r["deadlock"]:
            out.append('- "%s" (tid %s) waits for `%s` at `%s`' % (d["thread"], d["tid"], d["waits_for"], d["top_app_frame"]))
        out.append("")
    if r.get("app_frames"):
        out += ["**Your code on the main thread (top first):**"] + ["- `%s`" % f for f in r["app_frames"]] + [""]
    if r.get("main"):
        out += ["Main thread (%s), top of stack:" % r["main"]["state"], "```"] + r["main"]["frames"][:15] + ["```", ""]
    if r.get("other_busy_threads"):
        out.append("**Other threads running your code:**")
        out += ['- "%s" (tid %s): `%s`' % (t["name"], t["tid"], t["top_app_frame"]) for t in r["other_busy_threads"][:8]]
        out.append("")
    for w in r.get("warnings", []):
        out.append("> Note: %s" % w)
    return "\n".join(out).rstrip() + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Find what blocked an Android app's main thread in an ANR trace.")
    ap.add_argument("trace", help="traces.txt, a bugreport excerpt, or a Play Console ANR stack")
    ap.add_argument("--package", help="the app's package, to pick out its own frames (read from 'Cmd line:' when present)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    args = ap.parse_args(argv)
    with open(args.trace, encoding="utf-8", errors="replace") as f:
        report = analyze(f.read(), args.package)
    sys.stdout.write(json.dumps(report, indent=2) + "\n" if args.json else to_markdown(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
