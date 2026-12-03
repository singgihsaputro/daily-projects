#!/usr/bin/env python3
"""Explain an iOS/iPadOS crash report (.ips from iOS 15+, or the older .crash text) and point at the fix.

Names the kind of crash from the exception type, codes, termination reason and the
runtime's own message: Swift runtime traps (force-unwrapped nil, index out of
range, failed cast, overflow), uncaught Objective-C exceptions (unrecognized
selector, table/collection view batch updates, mutation during enumeration),
EXC_BAD_ACCESS (nil dereference vs. a freed object), watchdog kills (0x8badf00d),
file locks held in the background (0xdead10cc), thermal, CPU/memory resource
limits and jetsam memory reports. Shows the crashed thread's frames from the app
and says whether the report needs symbolication first.

Usage:
    python3 ios_crash.py REPORT.ips|REPORT.crash [--app-name MyApp] [--json]

Standard library only; reads the file and writes a report to stdout. Exit code 1
for a crash it explained, 2 when the file isn't a crash report.
"""
import argparse
import json
import re
import sys

TERMINATION_CODES = {
    "8badf00d": ("watchdog", "Watchdog: the app took too long to launch, resume, suspend or answer a system event, "
                             "and iOS killed it. The main thread was blocked: look at its frames for synchronous "
                             "network calls, file or database work, locks or semaphores, or heavy work at launch."),
    "dead10cc": ("file-lock", "The app was suspended while holding a file lock or an SQLite database lock in a shared "
                              "container (App Group). Finish or cancel writes before going to the background, "
                              "wrap them in beginBackgroundTask, and close database transactions."),
    "c00010ff": ("thermal", "The device was too hot and iOS killed the app. Not a code bug unless the app drives the "
                            "CPU/GPU hard: check rendering, location and background work."),
    "deadfa11": ("force-quit", "The user force-quit the app (held the power button or similar). Not a crash."),
    "baadca11": ("pushkit", "A VoIP push arrived but the app didn't report a call to CallKit in time. Report every "
                            "PushKit VoIP push with CXProvider.reportNewIncomingCall before returning."),
}

SWIFT_TRAPS = [
    (re.compile(r"Unexpectedly found nil while (?:implicitly )?unwrapping an Optional", re.I), "force-unwrap",
     "A force unwrap (!) or implicitly unwrapped optional was nil. Unwrap with if let / guard let, or give it a "
     "default with ??, and find out why the value was nil (an outlet not connected, data not loaded yet, a failed "
     "decode)."),
    (re.compile(r"Index out of range", re.I), "index",
     "An array was read at an index it doesn't have. Check indices against count (or use indices.contains), and "
     "look for the array changing between the count and the read (another thread, a reload)."),
    (re.compile(r"Could not cast value of type '([^']+)' .* to '([^']+)'", re.I), "cast",
     "A forced cast (as!) failed. Use as? and handle the other type."),
    (re.compile(r"(Arithmetic overflow|Integer overflow|Division by zero|Not enough bits)", re.I), "arithmetic",
     "Integer overflow or division by zero traps in Swift. Use the &+ family if wrapping is intended, check the "
     "divisor, or widen the type."),
    (re.compile(r"Fatal error: (?!Unexpectedly|Index out of range)(.+)", re.I), "fatal",
     "The code called fatalError() / precondition() / a try! failed. The message says which."),
    (re.compile(r"Simultaneous accesses to .* but modification requires exclusive access", re.I), "exclusivity",
     "Swift exclusivity violation: the same variable was read and modified at once (often an inout parameter, "
     "or a struct mutated from a closure). Copy the value first."),
]

OBJC_EXCEPTIONS = [
    (re.compile(r"unrecognized selector sent to instance", re.I),
     "A method was called on an object that doesn't have it: usually an object of the wrong type (JSON gave an "
     "NSNumber where a String was expected), or a freed object whose memory now holds something else. Check the "
     "type at the call site; Zombie Objects in the scheme diagnostics catches the second case."),
    (re.compile(r"Invalid update: invalid number of (rows|items) in section", re.I),
     "UITableView/UICollectionView batch update: the data source count after the update doesn't match the "
     "inserts/deletes you told the view about. Update the model and the view in the same performBatchUpdates on the "
     "main thread, or use diffable data sources."),
    (re.compile(r"Collection .* was mutated while being enumerated", re.I),
     "An NSArray/NSDictionary was changed while being looped over, often from another thread. Loop over a copy, or "
     "confine the collection to one queue."),
    (re.compile(r"index \d+ beyond bounds|NSRangeException", re.I),
     "An NSArray was read beyond its end. Check the index against count."),
    (re.compile(r"(must|only) be (used|performed|called) (from|on) the main thread|Main Thread Checker|"
                r"Modifications to the layout engine must not be performed from a background thread", re.I),
     "UIKit was used from a background thread. Move the UI work to the main thread (DispatchQueue.main.async or "
     "@MainActor)."),
    (re.compile(r"this class is not key value coding-compliant for the key (\w+)", re.I),
     "A storyboard/xib outlet points at a property that no longer exists. Remove the broken connection in "
     "Interface Builder."),
    (re.compile(r"attempt to insert nil object|object cannot be nil", re.I),
     "nil was inserted into an NSArray/NSDictionary. Check the value before inserting."),
    (re.compile(r"Could not load NIB|Could not find a storyboard named", re.I),
     "A nib or storyboard name is wrong, or the file isn't in the target."),
]

FRAME_TEXT = re.compile(r"^(\d+)\s+(\S(?:.*?\S)?)\s+\t?(0x[0-9a-fA-F]+)\s+(.*)$")


def load(text):
    """Returns a normalized report dict, or raises ValueError."""
    stripped = text.lstrip()
    if stripped.startswith("{"):
        return load_ips(stripped)
    if re.search(r"^(Exception Type|Incident Identifier):", text, re.M):
        return load_text(text)
    raise ValueError("not an iOS crash report (.ips JSON or .crash text)")


def load_ips(text):
    first, _, rest = text.partition("\n")
    try:
        header = json.loads(first)
        body = json.loads(rest) if rest.strip() else {}
    except json.JSONDecodeError:
        try:
            body, header = json.loads(text), {}
        except json.JSONDecodeError:
            raise ValueError("an .ips file must be a JSON header line followed by a JSON body")
    bug_type = str(header.get("bug_type") or body.get("bug_type") or "")
    r = {"format": "ips", "bug_type": bug_type,
         "app": header.get("app_name") or body.get("procName"),
         "bundle_id": header.get("bundleID") or (body.get("bundleInfo") or {}).get("CFBundleIdentifier"),
         "version": "%s (%s)" % (header.get("app_version", "?"), header.get("build_version", "?")) if header.get("app_version") else None,
         "os": header.get("os_version") or (body.get("osVersion") or {}).get("train"),
         "device": body.get("modelCode"), "time": header.get("timestamp") or body.get("captureTime"),
         "exception_type": None, "signal": None, "codes": None, "subtype": None,
         "termination": None, "messages": [], "crashed_thread": None, "threads": {}, "last_exception": [],
         "objc_reason": None, "jetsam": None}
    if bug_type == "298" or "largestProcess" in body:
        r["app"] = r["app"] or body.get("largestProcess")
        r["device"] = r["device"] or body.get("product")
        r["jetsam"] = {"largest": body.get("largestProcess"),
                       "app_entry": next((p for p in body.get("processes", [])
                                          if p.get("name") == r["app"] or p.get("name") == header.get("name")), None)}
        return r
    exc = body.get("exception") or {}
    r["exception_type"], r["signal"] = exc.get("type"), exc.get("signal")
    r["codes"], r["subtype"] = exc.get("codes"), exc.get("subtype")
    term = body.get("termination")
    if term:
        r["termination"] = json.dumps(term)
    for lib, msgs in (body.get("asi") or {}).items():
        r["messages"] += [m for m in msgs if isinstance(m, str)]
    reason = body.get("exceptionReason") or {}
    if reason:
        r["objc_reason"] = "%s: %s" % (reason.get("name", "?"), reason.get("reason") or reason.get("composed_message") or "")
    images = body.get("usedImages") or []

    def frame(f):
        img = images[f["imageIndex"]] if isinstance(f.get("imageIndex"), int) and f["imageIndex"] < len(images) else {}
        name = img.get("name") or "?"
        sym = f.get("symbol")
        loc = ""
        if f.get("sourceFile"):
            loc = " (%s:%s)" % (f["sourceFile"], f.get("sourceLine", "?"))
        return {"image": name, "symbol": (sym + loc) if sym else None, "offset": f.get("imageOffset"),
                "in_app": ".app/" in (img.get("path") or "") or name == r["app"]}

    for i, t in enumerate(body.get("threads") or []):
        r["threads"][i] = {"name": t.get("queue") or t.get("name") or "", "frames": [frame(f) for f in t.get("frames", [])]}
        if t.get("triggered"):
            r["crashed_thread"] = i
    if r["crashed_thread"] is None and "faultingThread" in body:
        r["crashed_thread"] = body["faultingThread"]
    r["last_exception"] = [frame(f) for f in body.get("lastExceptionBacktrace") or []]
    return r


def load_text(text):
    def field(name):
        m = re.search(r"^%s:\s*(.+)$" % re.escape(name), text, re.M)
        return m.group(1).strip() if m else None
    r = {"format": "crash", "bug_type": None, "app": None, "bundle_id": field("Identifier"),
         "version": field("Version"), "os": field("OS Version"), "device": field("Hardware Model"),
         "time": field("Date/Time"), "exception_type": None, "signal": None, "codes": field("Exception Codes"),
         "subtype": field("Exception Subtype"), "termination": field("Termination Reason"),
         "messages": [], "crashed_thread": None, "threads": {}, "last_exception": [], "objc_reason": None, "jetsam": None}
    proc = field("Process")
    if proc:
        r["app"] = proc.split(" [")[0]
    et = field("Exception Type")
    if et:
        m = re.match(r"(\S+)(?:\s*\((\w+)\))?", et)
        r["exception_type"], r["signal"] = m.group(1), m.group(2)
    trig = field("Triggered by Thread")
    if trig and trig.isdigit():
        r["crashed_thread"] = int(trig)
    m = re.search(r"^Application Specific Information:\n((?:.+\n?)+?)(?:\n|$)", text, re.M)
    if m:
        r["messages"] += [l.strip() for l in m.group(1).splitlines() if l.strip()]
    m = re.search(r"Terminating app due to uncaught exception '(\w+)', reason: '(.+?)'", text)
    if m:
        r["objc_reason"] = "%s: %s" % (m.group(1), m.group(2))
    app_paths = set(re.findall(r"^\s*0x[0-9a-f]+ - +0x[0-9a-f]+ +(\S+) .*?\.app/", text, re.M))
    current, section = None, None
    for line in text.splitlines():
        hm = re.match(r"^Thread (\d+)(?: name:\s*(.*)| Crashed:|:)", line)
        if hm:
            tid = int(hm.group(1))
            current = r["threads"].setdefault(tid, {"name": "", "frames": []})
            if hm.group(2):
                current["name"] = hm.group(2).strip()
            if "Crashed" in line and r["crashed_thread"] is None:
                r["crashed_thread"] = tid
            section = "thread"
            continue
        if line.startswith("Last Exception Backtrace:"):
            section, current = "lastexc", None
            continue
        if not line.strip():
            if section == "lastexc" and r["last_exception"]:
                section = None
            continue
        fm = FRAME_TEXT.match(line.strip())
        if fm and section in ("thread", "lastexc"):
            image, rest = fm.group(2).strip(), fm.group(4).strip()
            # Unsymbolicated frames read "<load address> + <offset>" or "<image name> + <offset>".
            raw = re.match(r"^(?:0x[0-9a-fA-F]+|%s) \+ (\d+)$" % re.escape(image), rest)
            f = {"image": image, "symbol": None if raw else rest, "offset": int(raw.group(1)) if raw else None,
                 "in_app": image == r["app"] or image in app_paths}
            if section == "thread" and current is not None:
                current["frames"].append(f)
            elif section == "lastexc":
                r["last_exception"].append(f)
    return r


def diagnose(r, app_name=None):
    if app_name:
        r["app"] = app_name
        for t in list(r["threads"].values()) + [{"frames": r["last_exception"]}]:
            for f in t["frames"]:
                f["in_app"] = f["in_app"] or f["image"] == app_name
    out = {"kind": None, "verdict": None, "explanation": None, "message": None, "frames": [], "symbolicated": None,
           "next": [], "warnings": []}
    if r.get("jetsam"):
        j = r["jetsam"]
        out.update(kind="jetsam", verdict="Killed for memory (jetsam), not a crash",
                   explanation="iOS ran low on memory and ended processes, starting with the biggest. If your app is the "
                               "largest process (%s) or was in the foreground, reduce its memory: image caches sized to "
                               "the screen, release view controllers, stream large files instead of loading them, "
                               "and check for leaks with Instruments (Leaks, Allocations)." % (j.get("largest") or "?"))
        return out
    term = (r.get("termination") or "").lower()
    # .ips files may store the code only as a decimal number ("code": 2343432205 is 0x8badf00d).
    term += " " + " ".join("%x" % int(n) for n in re.findall(r'"code":\s*(\d+)', term))
    code_hit = next((v for k, v in TERMINATION_CODES.items() if k in term or k in (r.get("codes") or "").lower()), None)
    text = " ".join(r["messages"] + [r.get("objc_reason") or "", r.get("termination") or ""])
    et, sig = r.get("exception_type") or "", r.get("signal") or ""
    thread = r["threads"].get(r["crashed_thread"]) if r["crashed_thread"] is not None else None
    frames = thread["frames"] if thread else []
    if code_hit:
        kind, expl = code_hit
        out.update(kind=kind, verdict={"watchdog": "Watchdog kill (0x8badf00d)", "file-lock": "Killed holding a file lock in the background (0xdead10cc)",
                                       "thermal": "Thermal kill (0xc00010ff)", "force-quit": "Force-quit by the user (0xdeadfa11)",
                                       "pushkit": "VoIP push not reported to CallKit (0xbaadca11)"}[kind], explanation=expl)
        if kind == "watchdog":
            main = r["threads"].get(0, {"frames": []})["frames"]
            frames = main
            out["warnings"].append("For a watchdog kill the crashed thread isn't the point: read the main thread's "
                                   "frames (shown) for what blocked it.")
    elif r.get("objc_reason") or r["last_exception"]:
        reason = r.get("objc_reason") or ""
        advice = next((a for rx, a in OBJC_EXCEPTIONS if rx.search(reason)), None)
        out.update(kind="objc-exception", verdict="Uncaught Objective-C exception" + (": " + reason.split(":")[0] if reason else ""),
                   message=reason or None,
                   explanation=advice or "An NSException was thrown and nothing caught it, so the app called abort(). "
                                         "The Last Exception Backtrace shows where it was thrown; the reason says why.")
        frames = r["last_exception"] or frames
    elif et in ("EXC_BREAKPOINT", "EXC_BAD_INSTRUCTION") or sig in ("SIGTRAP", "SIGILL"):
        trap = next(((k, a, m) for rx, k, a in SWIFT_TRAPS for m in [rx.search(text)] if m), None)
        if trap:
            k, a, m = trap
            out.update(kind="swift-" + k, verdict="Swift runtime trap: " + m.group(0)[:120], explanation=a,
                       message=next((x for x in r["messages"] if m.group(0)[:30] in x), m.group(0)))
        else:
            out.update(kind="swift-trap", verdict="Swift runtime trap (%s)" % (et or sig),
                       explanation="Swift stops the app on a programming error: force unwrap of nil, array index out "
                                   "of range, as! cast failure, integer overflow, try! failure, fatalError/precondition. "
                                   "The report has no runtime message, so read the top app frame: the line it points "
                                   "at has one of these.")
    elif et == "EXC_BAD_ACCESS" or sig in ("SIGSEGV", "SIGBUS"):
        sub = (r.get("subtype") or "") + " " + (r.get("codes") or "")
        addr = re.search(r"at (0x[0-9a-fA-F]+)", sub) or re.search(r", (0x[0-9a-fA-F]+)", sub)
        value = int(addr.group(1), 16) if addr else None
        top_sym = next((f["symbol"] or "" for f in frames[:1]), "")
        if "pointer authentication" in sub.lower() or "objc_msgSend" in top_sym or "objc_release" in top_sym or \
                "swift_release" in top_sym or "objc_retain" in top_sym:
            out.update(kind="dangling", verdict="EXC_BAD_ACCESS on a freed object",
                       explanation="The app used an object after it was deallocated: an unowned/unsafe reference, a "
                                   "delegate or observer that outlived its owner (KVO, NotificationCenter with "
                                   "selectors), or a data race freeing it on another thread. Reproduce with Address "
                                   "Sanitizer, Zombie Objects and Thread Sanitizer on in the scheme's Diagnostics.")
        elif value is not None and value < 0x10000:
            out.update(kind="null", verdict="EXC_BAD_ACCESS: read near address 0 (%s)" % addr.group(1),
                       explanation="A nil/NULL pointer was dereferenced: often C or Objective-C++ code, an unsafe "
                                   "pointer, or a C library given nil. The top app frame shows which.")
        else:
            out.update(kind="bad-access", verdict="EXC_BAD_ACCESS (%s)" % (r.get("subtype") or sig or "invalid address"),
                       explanation="Invalid memory access: a freed object, a corrupted pointer, a data race, or a stack "
                                   "overflow from deep recursion (look for the same frame repeated). Turn on Address "
                                   "Sanitizer and Thread Sanitizer to reproduce.")
            if frames and len(frames) > 50 and len({f["symbol"] for f in frames[:40]}) < 5:
                out.update(kind="stack-overflow", verdict="Stack overflow: the same frames repeat",
                           explanation="Infinite or very deep recursion. Find the repeated app frame and the condition "
                                       "that should stop it (a property setter calling itself, didSet loops, layout "
                                       "loops).")
    elif et == "EXC_RESOURCE":
        out.update(kind="resource", verdict="Resource limit exceeded (%s)" % (r.get("subtype") or "CPU or memory"),
                   explanation="The app went over a system limit: CPU time in the background, memory (high water mark), "
                               "or wakeups. Move heavy work out of the background, lower memory peaks, batch timers.")
    elif et == "EXC_GUARD":
        out.update(kind="guard", verdict="EXC_GUARD: a guarded resource was misused",
                   explanation="Usually a file descriptor the system guards (often SQLite's) was closed or used by "
                               "other code. Look for close() on descriptors you didn't open.")
    elif et == "EXC_CRASH" and sig == "SIGABRT":
        malloc = re.search(r"malloc: \*\*\*.*|pointer being freed was not allocated|double free", text)
        out.update(kind="abort", verdict="abort() called (SIGABRT)",
                   message=malloc.group(0) if malloc else (r["messages"][0] if r["messages"] else None),
                   explanation="Something called abort(): " + ("the malloc message means heap corruption (double free, "
                               "buffer overrun); use Address Sanitizer." if malloc else "an uncaught C++ exception, a "
                               "failed assertion, or a framework that detected an invalid state. The message and "
                               "the top frames say which."))
    elif et == "EXC_CRASH" and sig == "SIGKILL":
        out.update(kind="killed", verdict="Killed by the system (SIGKILL)",
                   explanation="iOS ended the app. The termination reason says why; without a known code this is "
                               "often a watchdog-like timeout in an extension, or a code-signing problem.")
    else:
        out.update(kind="unknown", verdict="%s %s" % (et or "Unknown exception", sig).strip(),
                   explanation="Read the crashed thread's top app frames.")

    out["frames"] = [f for f in frames][:25]
    app_frames = [f for f in out["frames"] if f["in_app"]]
    if app_frames:
        out["symbolicated"] = all(f["symbol"] for f in app_frames)
        if not out["symbolicated"]:
            out["next"].append("Symbolicate first: open the report in Xcode (Window > Devices and Simulators > View "
                               "Device Logs, or drag it into Organizer > Crashes) with the build's dSYM, or run "
                               "`xcrun atos -arch arm64 -o MyApp.app.dSYM/Contents/Resources/DWARF/MyApp -l <load "
                               "address> <addresses>`.")
    else:
        out["warnings"].append("No frames from the app itself on this thread: the crash is inside system code called "
                               "by the app, or the app's binary name differs (pass --app-name).")
    if out["kind"] in ("dangling", "bad-access", "null", "abort"):
        out["next"].append("Reproduce with the scheme's Diagnostics: Address Sanitizer, Thread Sanitizer, Zombie Objects.")
    return out


def to_markdown(r, d):
    out = ["# iOS crash report", "",
           "**%s** %s · %s · %s · %s" % (r.get("app") or "?", r.get("version") or "", r.get("os") or "?",
                                         r.get("device") or "?", r.get("time") or ""), "",
           "## Verdict: %s" % d["verdict"], ""]
    if r.get("exception_type"):
        out.append("Exception: `%s%s`%s" % (r["exception_type"], " (%s)" % r["signal"] if r.get("signal") else "",
                                           " · %s" % r["subtype"] if r.get("subtype") else ""))
    if d.get("message"):
        out += ["", "Message: `%s`" % d["message"]]
    out += ["", d["explanation"], ""]
    if d["frames"]:
        title = "Crashed thread" if d["kind"] not in ("watchdog", "objc-exception") else (
            "Main thread" if d["kind"] == "watchdog" else "Where the exception was thrown")
        out += ["### %s (app frames marked ▶)" % title, "", "```"]
        for i, f in enumerate(d["frames"][:15]):
            out.append("%s %2d  %-22s %s" % ("▶" if f["in_app"] else " ", i, f["image"][:22],
                                            f["symbol"] or "(not symbolicated) +%s" % (f["offset"] if f["offset"] is not None else "?")))
        out += ["```", ""]
    for n in d["next"]:
        out.append("- " + n)
    if d["next"]:
        out.append("")
    for w in d["warnings"]:
        out.append("> Note: %s" % w)
    return "\n".join(out).rstrip() + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Explain an iOS crash report (.ips or .crash).")
    ap.add_argument("report")
    ap.add_argument("--app-name", help="the app's executable name, if the report's process name differs")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    with open(args.report, encoding="utf-8", errors="replace") as f:
        text = f.read()
    try:
        r = load(text)
    except ValueError as e:
        sys.stderr.write("Can't read %s: %s\n" % (args.report, e))
        return 2
    d = diagnose(r, args.app_name)
    sys.stdout.write(json.dumps({"report": {k: v for k, v in r.items() if k != "threads"}, "diagnosis": d},
                                indent=2, ensure_ascii=False) + "\n" if args.json else to_markdown(r, d))
    return 0 if d["kind"] == "force-quit" else 1


if __name__ == "__main__":
    sys.exit(main())
