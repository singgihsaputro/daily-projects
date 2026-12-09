#!/usr/bin/env python3
"""Explain Android native crashes (tombstones): signal, cause, the library and function to blame, next steps.

Reads tombstone files (/data/tombstones, bugreport FS/data/tombstones), logcat output with the DEBUG
crash dump (threadtime or brief format), or a native stack pasted from Play Console or another crash reporter.
Several crashes in one file are grouped by signature.

Usage:
  tombstone.py tombstone_03 [more files ...] [--package com.example.app] [--json]
Exit codes: 0 no native crash found, 1 native crash(es) explained, 2 input not recognised.
"""
import argparse
import gzip
import json
import os
import re
import sys
from collections import Counter, OrderedDict

SEPARATOR = re.compile(r"^\*\*\* \*\*\* \*\*\*")
THREAD_SEP = re.compile(r"^--- --- ---")
LOGCAT_TT = re.compile(r"^\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}\s+\d+\s+\d+\s+([VDIWEFA])\s+(.*?)\s*: ?(.*)$")
LOGCAT_BRIEF = re.compile(r"^([VDIWEFA])/(.*?)\s*\(\s*\d+\): ?(.*)$")
FRAME = re.compile(r"^\s*#(\d+)\s+pc\s+(?:0x)?([0-9a-fA-F]+)\s+(\S+)(.*)$")
SIGNAL = re.compile(r"signal (\d+) \((\w+)\), code (-?\d+) \(([^)]*)\)(?:,|\s)+fault addr (\S+)")
LIBC_FATAL = re.compile(r"Fatal signal (\d+) \((\w+)\), code (-?\d+) \(([^)]*)\), fault addr (\S+) in tid (\d+) "
                        r"\(([^)]*)\), pid (\d+) \(([^)]*)\)")
JAVA_FATAL = re.compile(r"FATAL EXCEPTION: (.*)")

SYSTEM_PREFIXES = ("/system/", "/apex/", "/vendor/", "/product/", "/system_ext/", "/odm/", "[vdso]", "/linker",
                   "[anon:", "<anonymous", "/dev/")
LIBC_FRAMES = re.compile(r"^(abort|raise|tgkill|pthread_kill|__fortify_fatal|__stack_chk_fail|__assert2?|"
                         r"async_safe_fatal|fdsan_error|android_fdsan|scudo::|__libc_|__pthread_|syscall|"
                         r"__cxa_|__gnu_cxx|std::__terminate|std::terminate|__cxxabiv1|abort_message|"
                         r"demangling_terminate_handler|art::Runtime::Abort|art::LogMessage|android::base::"
                         r"LogMessage|android::base::DefaultAborter|art::JavaVMExt::JniAbort)")
SYSTEM_COMPONENTS = [
    (re.compile(r"com\.google\.android\.webview|com\.android\.chrome|trichromelibrary|libwebviewchromium|"
                r"libmonochrome|libchrome\.so"), "Android System WebView / Chrome"),
    (re.compile(r"com\.google\.android\.gms"), "Google Play services"),
]
ENGINES = OrderedDict([
    ("libflutter.so", "Flutter engine"), ("libapp.so", "Flutter app code (Dart AOT)"),
    ("libhermes.so", "React Native Hermes JS engine"), ("libjsc.so", "React Native JavaScriptCore"),
    ("libreactnativejni.so", "React Native bridge"), ("libreactnative.so", "React Native core"),
    ("libjsi.so", "React Native JSI"), ("libfbjni.so", "fbjni"), ("libil2cpp.so", "Unity IL2CPP game code"),
    ("libunity.so", "Unity engine"), ("libmain.so", "Unity launcher"), ("libmonosgen-2.0.so", ".NET/Xamarin runtime"),
    ("libmonodroid.so", ".NET/Xamarin runtime"), ("libc++_shared.so", "the C++ runtime bundled in the app"),
    ("librealm-jni.so", "Realm database"), ("libsqlcipher.so", "SQLCipher"), ("libtensorflowlite_jni.so",
                                                                              "TensorFlow Lite"),
    ("libopencv_java4.so", "OpenCV"), ("libcrashlytics.so", "Firebase Crashlytics NDK"),
    ("libcrashlytics-handler.so", "Firebase Crashlytics NDK"), ("libsentry.so", "Sentry NDK"),
    ("libsentry-android.so", "Sentry NDK"), ("libbugsnag-ndk.so", "Bugsnag NDK"), ("libgodot_android.so", "Godot"),
    ("libUE4.so", "Unreal Engine"), ("libUnreal.so", "Unreal Engine"), ("libcocos2djs.so", "Cocos"),
    ("libcocos.so", "Cocos"), ("libyoga.so", "Yoga layout"), ("libimagepipeline.so", "Fresco"),
    ("libconceal.so", "Conceal"), ("libmmkv.so", "MMKV"), ("libssl.so", "a bundled OpenSSL"),
    ("libcrypto.so", "a bundled OpenSSL/BoringSSL"),
])
REPORTER_LIBS = {"libcrashlytics.so", "libcrashlytics-handler.so", "libcrashlytics-common.so", "libsentry.so",
                 "libsentry-android.so", "libbugsnag-ndk.so"}
GPU_LIBS = re.compile(r"(adreno|libGLES|libEGL|libvulkan|mali|libllvm-glnext|libgsl|libIMGegl|powervr|libsc-a3xx|"
                      r"libGLESv2_|libRSDriver|gralloc)", re.I)
THREADS = [
    (re.compile(r"^(RenderThread|hwuiTask\d*)$"), "Android's UI rendering thread (HWUI)"),
    (re.compile(r"^FinalizerDaemon$"), "the finalizer thread: a finalize() or Cleaner freeing native memory"),
    (re.compile(r"^HeapTaskDaemon$"), "the garbage collector thread (often a sign of earlier heap corruption)"),
    (re.compile(r"^Signal Catcher$"), "ART's signal catcher (usually busy writing an ANR dump)"),
    (re.compile(r"^GLThread"), "a GLSurfaceView render thread"),
    (re.compile(r"^1\.(ui|raster|io|platform)$"), "a Flutter engine thread"),
    (re.compile(r"^(mqt_js|mqt_v_js|hermes)"), "the React Native JS thread"),
    (re.compile(r"^mqt_native_modules"), "the React Native native-modules thread"),
    (re.compile(r"^Unity"), "a Unity engine thread"),
    (re.compile(r"^(Chrome_|CrRenderer|CrGpu|ThreadPool)"), "a WebView (Chromium) thread"),
    (re.compile(r"^binder:"), "a binder thread handling an incoming IPC call"),
]
FLUTTER_THREADS = re.compile(r"^1\.(ui|raster|io)$")


class InputError(Exception):
    pass


# ------------------------------------------------------------------ reading

def read_text(path):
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
    if b"\x00" in raw[:4096] and b"*** ***" not in raw[:4096]:
        raise InputError("%s is a binary file. Protobuf tombstones (tombstone_NN.pb) cannot be read; use the text "
                         "file next to it (tombstone_NN without .pb) or adb bugreport." % os.path.basename(path))
    return raw.decode("utf-8", "replace").splitlines()


def strip_logcat(lines):
    """Return (lines for the tombstone parser, libc fatal lines, java crash lines)."""
    out, libc, java = [], [], []
    logcat = 0
    for line in lines:
        m = LOGCAT_TT.match(line) or LOGCAT_BRIEF.match(line)
        if m:
            logcat += 1
            tag, text = m.group(2).strip(), m.group(3)
            if tag in ("DEBUG", "crash_dump64", "crash_dump32", "tombstoned"):
                out.append(text)
            elif tag == "libc" and LIBC_FATAL.search(text):
                libc.append(text)
            elif tag == "AndroidRuntime":
                java.append(text)
            continue
        out.append(line)
    return out, libc, java, logcat


def new_crash():
    return {"fingerprint": "", "abi": "", "timestamp": "", "uptime": None, "cmdline": "", "pid": None, "tid": None,
            "thread": "", "process": "", "signal": None, "signame": "", "code": "", "codename": "", "fault": "",
            "causes": [], "abort": "", "frames": [], "dealloc": [], "alloc": [], "source": "tombstone"}


def parse_frame(m):
    rest = m.group(4) or ""
    build = re.search(r"\(BuildId: ([0-9a-fA-F]+)\)", rest)
    rest = re.sub(r"\(BuildId: [0-9a-fA-F]+\)", "", rest)
    off = re.search(r"\(offset (0x[0-9a-fA-F]+)\)", rest)
    rest = re.sub(r"\(offset 0x[0-9a-fA-F]+\)", "", rest).strip()
    func = rest[1:-1] if rest.startswith("(") and rest.endswith(")") else rest
    path = m.group(3)
    lib = path.split("!")[-1].split("/")[-1]
    return {"n": int(m.group(1)), "pc": m.group(2).lower().lstrip("0") or "0", "path": path, "lib": lib,
            "func": func, "build_id": build.group(1) if build else "", "offset": off.group(1) if off else ""}


def parse_tombstones(lines):
    crashes, cur, section, in_main = [], None, None, False
    abort_buf = None
    for raw in lines:
        line = raw.rstrip()
        s = line.strip()
        if SEPARATOR.match(s):
            cur = new_crash()
            crashes.append(cur)
            section, in_main = None, True
            continue
        if s.startswith("Build fingerprint:"):
            if cur is None or cur["fingerprint"] or cur["signal"] is not None:
                cur = new_crash()
                crashes.append(cur)
                section, in_main = None, True
            cur["fingerprint"] = s.split(":", 1)[1].strip().strip("'")
            continue
        if cur is None:
            if FRAME.match(line) or s.startswith("pid:") or SIGNAL.search(s):
                cur = new_crash()
                crashes.append(cur)
                section, in_main = None, True
            else:
                continue
        if abort_buf is not None:
            abort_buf.append(s)
            if s.endswith("'"):
                cur["abort"] = " ".join(abort_buf)[:-1]
                abort_buf = None
            continue
        if THREAD_SEP.match(s):
            in_main = False
            section = None
            continue
        if not in_main:
            continue
        m = re.match(r"pid: (\d+), tid: (\d+)(?:, name: (.*?))?\s+>>> (.*?) <<<", s)
        if m:
            cur["pid"], cur["tid"] = int(m.group(1)), int(m.group(2))
            cur["thread"], cur["process"] = (m.group(3) or "").strip(), m.group(4).strip()
            continue
        m = SIGNAL.search(s)
        if m:
            cur["signal"], cur["signame"] = int(m.group(1)), m.group(2)
            cur["code"], cur["codename"], cur["fault"] = m.group(3), m.group(4), m.group(5).rstrip(",")
            continue
        if s.startswith("ABI:"):
            cur["abi"] = s.split(":", 1)[1].strip().strip("'")
        elif s.startswith("Timestamp:"):
            cur["timestamp"] = s.split(":", 1)[1].strip()
        elif s.startswith("Process uptime:"):
            m = re.search(r"(\d+)s", s)
            cur["uptime"] = int(m.group(1)) if m else None
        elif s.startswith("Cmdline:"):
            cur["cmdline"] = s.split(":", 1)[1].strip()
        elif s.startswith("Cause:"):
            cur["causes"].append(s.split(":", 1)[1].strip())
        elif s.startswith("Abort message:"):
            v = s.split(":", 1)[1].strip()
            if v.startswith("'") and (len(v) == 1 or not v.endswith("'")):
                abort_buf = [v[1:]]
            else:
                cur["abort"] = v.strip("'")
        elif s.startswith("backtrace:"):
            section = "frames"
        elif re.match(r"deallocated by thread", s):
            section = "dealloc"
        elif re.match(r"allocated by thread", s):
            section = "alloc"
        elif re.match(r"(memory near|code around|memory map|stack:|registers|x0 |r0 |open files|log )", s):
            section = None
        else:
            m = FRAME.match(line)
            if m:
                if section is None and not cur["frames"]:
                    section = "frames"
                if section in ("frames", "dealloc", "alloc"):
                    cur[section].append(parse_frame(m))
    return [c for c in crashes if c["signal"] is not None or c["frames"]]


def from_libc(text):
    m = LIBC_FATAL.search(text)
    c = new_crash()
    c["signal"], c["signame"], c["code"], c["codename"], c["fault"] = int(m.group(1)), m.group(2), m.group(3), \
        m.group(4), m.group(5)
    c["tid"], c["thread"], c["pid"], c["process"] = int(m.group(6)), m.group(7), int(m.group(8)), m.group(9)
    c["source"] = "logcat"
    return c


# ------------------------------------------------------------------ classification

def is_system(frame, package):
    p = frame["path"]
    if package and package in p:
        return False
    if p.startswith(SYSTEM_PREFIXES):
        return True
    for rx, _ in SYSTEM_COMPONENTS:
        if rx.search(p):
            return True
    return False


def component(frame, package):
    p, lib = frame["path"], frame["lib"]
    for rx, name in SYSTEM_COMPONENTS:
        if rx.search(p):
            return "system", name
    if is_system(frame, package):
        if GPU_LIBS.search(lib) or "/vendor/" in p:
            return "system", "GPU or vendor driver (%s)" % lib if GPU_LIBS.search(lib) else "vendor library (%s)" % lib
        return "system", lib
    if lib in ENGINES:
        return "engine", ENGINES[lib]
    if lib.endswith((".odex", ".oat", ".vdex", ".apk", ".jar", ".dex")) or "dalvik" in p or "jit" in p:
        return "java", "Java/Kotlin code (compiled)"
    return "app", lib


def fault_int(c):
    try:
        return int(c["fault"], 16)
    except (ValueError, TypeError):
        return None


def classify(c):
    """Return (kind, short title, explanation)."""
    abort, causes, sig = c["abort"], " | ".join(c["causes"]), c["signame"]
    fa = fault_int(c)
    pc0 = c["frames"][0]["pc"] if c["frames"] else None
    if abort:
        m = re.search(r"JNI DETECTED ERROR IN APPLICATION: (.*?)(?:\s+in call to|\s+from |$)", abort)
        if m:
            detail = m.group(1)
            hint = ""
            if "deleted" in detail and "reference" in detail:
                hint = (" A jobject was used after DeleteLocalRef/DeleteGlobalRef, or a local reference was kept "
                        "past the JNI call that created it (store a NewGlobalRef instead).")
            elif "pending exception" in detail:
                hint = (" A JNI call was made while a Java exception was pending; check ExceptionCheck() after "
                        "every call that can throw and return or clear it.")
            elif "Modified UTF-8" in detail:
                hint = (" NewStringUTF got bytes that are not Modified UTF-8 (emoji, other encodings, or "
                        "garbage). Build the string from UTF-16 with NewString, or validate first.")
            elif "null" in detail.lower():
                hint = " A null jobject, jclass or jmethodID was passed: a FindClass/GetMethodID lookup failed."
            elif "local reference table overflow" in abort:
                hint = " Too many local references in one native frame: call DeleteLocalRef inside loops."
            return ("jni_error", "JNI misuse caught by CheckJNI",
                    "ART's CheckJNI stopped the process because native code used JNI incorrectly: %s.%s" % (
                        detail.rstrip("."), hint))
        if "local reference table overflow" in abort:
            return ("jni_error", "JNI local reference table overflow",
                    "Native code created more JNI local references than allowed without returning to Java. Call "
                    "DeleteLocalRef for objects created inside loops, or use PushLocalFrame/PopLocalFrame.")
        m = re.search(r"Scudo ERROR: ([^:]+?)(?: at address| when|:|$)(.*)", abort)
        if m:
            what = m.group(1).strip()
            if "invalid chunk state" in what or "deallocat" in abort:
                return ("double_free", "Heap: double free or free of a bad pointer",
                        "The Scudo allocator caught free() of memory that is not a live allocation (%s): freed "
                        "twice, never allocated by malloc, or the pointer was overwritten." % abort)
            if "allocation type mismatch" in what:
                return ("alloc_mismatch", "Heap: new/delete mismatch",
                        "Memory was released with the wrong function (%s): delete on malloc'd memory, free() on "
                        "new'd memory, or delete instead of delete[]." % abort)
            return ("heap_corruption", "Heap corruption",
                    "The Scudo allocator found a damaged heap chunk (%s). Something wrote outside an allocation "
                    "or used it after free; the crash point is where it was noticed, not where it happened." % abort)
        m = re.search(r"FORTIFY: (.*)", abort)
        if m:
            d = m.group(1)
            if "destroyed mutex" in d or "uninitialized" in d:
                return ("use_after_free", "Use after free (destroyed mutex)",
                        "FORTIFY caught %s: the object owning the mutex was already destroyed. Typical for "
                        "callbacks that outlive the C++ object they point to." % d)
            if "FD_SET" in d:
                return ("fd_leak", "File descriptor number above FD_SETSIZE",
                        "FORTIFY caught %s: select() can only handle fds below 1024; the process has too many open "
                        "files (a leak) or should use poll()." % d)
            return ("buffer_overflow", "Buffer overflow stopped by FORTIFY",
                    "FORTIFY caught a libc call that would write past a buffer: %s." % d)
        m = re.search(r"fdsan: (.*)", abort)
        if m:
            return ("fd_double_close", "File descriptor closed twice (fdsan)",
                    "fdsan caught a file descriptor being closed by code that does not own it: %s. Usually a "
                    "double close: one owner closes an fd number that another owner has since reused." % m.group(1))
        if "stack corruption detected" in abort:
            return ("stack_overflow_buffer", "Stack buffer overflow",
                    "-fstack-protector found the stack canary overwritten when the function returned: a local "
                    "array was written past its end (strcpy, sprintf, memcpy with the wrong size).")
        m = re.search(r"terminating (?:with|due to) uncaught exception of type ([^:]+)(?::\s*(.*))?", abort)
        if m:
            return ("cpp_exception", "Uncaught C++ exception",
                    "A C++ exception (%s%s) left native code without a handler, so std::terminate aborted. Catch "
                    "exceptions at the JNI boundary and turn them into Java exceptions." % (
                        m.group(1).strip(), ": " + m.group(2).strip() if m.group(2) else ""))
        if re.search(r"bad_alloc|Out of memory|failed to allocate|Failed to allocate|mmap.*failed", abort):
            return ("native_oom", "Native out of memory",
                    "A native allocation failed (%s). Large bitmaps or buffers, a native leak, or a 32-bit "
                    "process running out of address space." % abort)
        m = re.search(r"Check failed: (.*)", abort)
        if m:
            return ("check_failed", "Internal assertion (CHECK) failed",
                    "A CHECK in native code failed: %s. In ART this usually follows JNI misuse or heap corruption by "
                    "app code; in the Flutter engine or WebView it is an engine assertion." % m.group(1))
        m = re.search(r"assertion \"(.*?)\" failed", abort)
        if m:
            return ("assert", "assert() failed", "An assert() in native code failed: %s." % m.group(1))
        return ("abort", "abort() with a message",
                "Native code called abort(): \"%s\". The frames above abort show who called it." % abort)
    if "seccomp prevented call" in causes:
        m = re.search(r"system call (\d+)", causes)
        return ("seccomp", "Blocked system call (seccomp)",
                "Android's seccomp filter killed the app for a system call it does not allow (%s)%s. Usually a "
                "bundled library or old NDK code calling a raw syscall directly." % (
                    causes, "" if not m else ""))
    if re.search(r"stack overflow", causes) or (sig == "SIGSEGV" and re.search(r"stack pointer is in a non-existent "
                                                                                 r"map", causes)):
        return ("stack_overflow", "Stack overflow",
                "The thread ran out of stack: unbounded recursion, or a very large local array on a thread with "
                "a small stack. Look for a function that repeats in the backtrace.")
    if re.search(r"Use After Free", causes, re.I):
        return ("use_after_free", "Use after free",
                "Memory was used after it was freed (%s). The 'deallocated by' stack shows where it was freed." %
                causes)
    if re.search(r"Buffer (Overflow|Underflow)", causes, re.I):
        return ("buffer_overflow", "Heap buffer overflow",
                "Code read or wrote outside a heap allocation (%s)." % causes)
    if re.search(r"(Double|Invalid|Wild) Free", causes, re.I):
        return ("double_free", "Double or invalid free", "A pointer was freed twice or was never allocated (%s)." %
                causes)
    if "null pointer dereference" in causes or (sig == "SIGSEGV" and fa is not None and fa < 0x1000):
        return ("null_deref", "Null pointer dereference",
                "Native code read or wrote through a null pointer%s." % (
                    " (field at offset 0x%x of a null object)" % fa if fa else ""))
    if "execute-only" in causes:
        return ("xom", "Read from execute-only memory",
                "Code tried to read data from an execute-only code page; usually code that reads its own "
                "instructions (old JIT or packers).")
    if sig == "SIGSEGV" and fa is not None and pc0 is not None and fa == int(pc0, 16):
        return ("bad_jump", "Jump to an invalid address",
                "The program counter itself points at unmapped memory: a call through a bad function pointer or "
                "a corrupted vtable (an object used after it was deleted).")
    if sig == "SIGSEGV":
        tagged = fa is not None and (fa >> 56) not in (0,)
        if c["codename"] == "SEGV_ACCERR":
            return ("access_error", "Write to read-only or protected memory",
                    "The address is mapped but not with that permission: writing to a string literal or const data, "
                    "or executing data.")
        if c["codename"].startswith("SEGV_MTE"):
            return ("use_after_free", "Memory tagging error (MTE)",
                    "The hardware memory tagging check failed: the pointer's tag does not match the memory, which "
                    "means use after free or out-of-bounds access.")
        return ("wild_pointer", "Invalid pointer access",
                "Native code accessed an unmapped address%s: a dangling pointer (object already freed), an "
                "uninitialized pointer, or memory corruption." % (
                    " (a tagged heap pointer, so most likely a freed or corrupted object)" if tagged else ""))
    if sig == "SIGBUS":
        return ("bus_error", "Bus error",
                "Misaligned access (%s) or access to a file mapping beyond its end (the file was truncated "
                "while mapped)." % c["codename"])
    if sig == "SIGILL":
        return ("illegal_instruction", "Illegal instruction",
                "The CPU hit an invalid instruction: __builtin_trap() or UBSan trap in the code, or a library built "
                "for CPU features this device lacks.")
    if sig == "SIGTRAP":
        return ("trap", "Trap instruction (brk)",
                "Code executed a trap: __builtin_trap(), a Rust or Kotlin/Native panic configured to abort, or "
                "UBSan in trap mode.")
    if sig == "SIGFPE":
        return ("fpe", "Arithmetic error", "Integer division by zero or overflow in native code.")
    if sig == "SIGABRT":
        return ("abort", "abort() without a message",
                "Native code called abort() without a message. The frames above abort show who called it.")
    if sig == "SIGSYS":
        return ("seccomp", "Blocked system call (seccomp)", "Android's seccomp filter killed the app for a system call it "
                "does not allow.")
    if not sig:
        if any((f["func"] or "").startswith(("abort", "__fortify_fatal", "__libc_fatal")) for f in c["frames"][:4]):
            return ("abort", "abort() called (no signal line in the input)",
                    "The backtrace starts in abort(): native code stopped the process on purpose. Paste the whole "
                    "tombstone to see the abort message, which usually names the reason.")
        return ("unknown", "Native crash (no signal line in the input)",
                "Only the backtrace was given, so the crash type is unknown. Paste the whole tombstone (signal, "
                "Cause and Abort message lines) for a diagnosis.")
    return ("signal", "Fatal signal %s" % sig, "The process received a fatal signal.")


def culprit(c, package):
    """First frame that is not libc/abort machinery and not a system library; else first non-libc frame."""
    frames = c["frames"]
    rows = []
    for f in frames:
        kind, name = component(f, package)
        rows.append((f, kind, name))
    for f, kind, name in rows:
        if kind in ("app", "engine") and f["lib"] not in REPORTER_LIBS:
            return f, kind, name
    for f, kind, name in rows:
        if not LIBC_FRAMES.match(f["func"] or "") and f["lib"] not in ("libc.so", "libc++.so"):
            return f, kind, name
    return (rows[0] if rows else (None, "", ""))


def thread_hint(name):
    for rx, text in THREADS:
        if rx.search(name or ""):
            return text
    return ""


def device_of(fp):
    m = re.match(r"([^/]+)/([^/]+)/([^:]+):([^/]+)/", fp or "")
    if not m:
        return "", ""
    return "%s %s" % (m.group(1), m.group(3)), m.group(4)


def analyse_crash(c, package):
    pkg = package or c["process"].split(":")[0] or c["cmdline"].split(":")[0]
    kind, title, why = classify(c)
    cf, ckind, cname = culprit(c, pkg)
    device, android = device_of(c["fingerprint"])
    frames = []
    for f in c["frames"][:16]:
        k, name = component(f, pkg)
        frames.append({"n": f["n"], "pc": f["pc"], "lib": f["lib"], "path": f["path"], "func": f["func"],
                       "build_id": f["build_id"], "where": k, "component": name})
    app_frames = [f for f in c["frames"] if component(f, pkg)[0] in ("app", "engine")]
    unsym = [f for f in app_frames if not f["func"]]
    where = ""
    if cf:
        where = "%s%s" % (cf["lib"], " (" + cf["func"] + ")" if cf["func"] else " pc 0x%s" % cf["pc"])
    sig = "%s|%s|%s" % (kind, cf["lib"] if cf else "", (cf["func"].split("+")[0] if cf and cf["func"] else
                                                      (cf["pc"] if cf else "")))
    return {"kind": kind, "title": title, "why": why, "signal": c["signame"], "signo": c["signal"],
            "code": c["codename"], "fault": c["fault"], "causes": c["causes"], "abort": c["abort"],
            "thread": c["thread"], "thread_hint": thread_hint(c["thread"]), "process": c["process"] or c["cmdline"],
            "pid": c["pid"], "tid": c["tid"], "abi": c["abi"], "device": device, "android": android,
            "fingerprint": c["fingerprint"], "timestamp": c["timestamp"], "uptime": c["uptime"],
            "culprit": {"lib": cf["lib"], "func": cf["func"], "pc": cf["pc"], "path": cf["path"],
                        "build_id": cf["build_id"], "where": ckind, "component": cname} if cf else None,
            "where": where, "frames": frames, "unsymbolized": [{"lib": f["lib"], "pc": f["pc"],
                                                                 "build_id": f["build_id"]} for f in unsym],
            "dealloc": [{"lib": f["lib"], "func": f["func"], "pc": f["pc"]} for f in c["dealloc"][:8]],
            "signature": sig, "source": c["source"], "package": pkg}


def next_steps(a):
    steps = []
    cul = a["culprit"] or {}
    lib = cul.get("lib", "")
    libs = sorted(set(u["lib"] for u in a["unsymbolized"]))
    if libs and not any(l in ("libapp.so", "libflutter.so", "libil2cpp.so") for l in libs):
        pcs = " ".join("0x" + u["pc"] for u in a["unsymbolized"] if u["lib"] == libs[0])[:200]
        steps.append("Symbolize the %s frames with the unstripped .so from the same build (find app/build -path "
                     "'*merged_native_libs*' -name %s): $ANDROID_NDK/ndk-stack -sym <dir with unstripped libs for %s> "
                     "-dump tombstone.txt, or llvm-addr2line -C -f -e <unstripped %s> %s." % (
                         ", ".join(libs), libs[0], a["abi"] or "the ABI", libs[0], pcs))
        bid = [u["build_id"] for u in a["unsymbolized"] if u["build_id"]]
        if bid:
            steps.append("Check it is the same build: llvm-readelf -n %s | grep 'Build ID' must print %s." % (
                libs[0], bid[0]))
    if "libapp.so" in libs or (lib == "libapp.so"):
        steps.append("Dart frames: flutter symbolize -i tombstone.txt -d <dir with app.android-arm64.symbols>; "
                     "this needs the release built with --split-debug-info and the symbols kept per version.")
    if lib == "libflutter.so":
        steps.append("This is inside the Flutter engine. Note the engine version (flutter --version), check the "
                     "Flutter issue tracker for the top frame, and look at which plugin or platform view was "
                     "active; engine frames are symbolized with the engine's symbols.zip for that version.")
    if lib in ("libil2cpp.so",) or "libil2cpp.so" in libs:
        steps.append("Unity: symbolize libil2cpp.so frames with libil2cpp.sym.so (or .dbg.so) from the build's "
                     "symbols zip: llvm-addr2line -C -f -e libil2cpp.sym.so <pcs>.")
    if lib in ("libhermes.so", "libreactnativejni.so", "libjsi.so", "libreactnative.so"):
        steps.append("React Native: look for a JavaScript error just before the crash (adb logcat -s ReactNativeJS "
                     "AndroidRuntime) and the native module called last; Hermes crashes are often a JS exception "
                     "thrown inside a native callback, or a native module used after the bridge was torn down.")
    k = a["kind"]
    comp = cul.get("component", "") if cul.get("where") == "system" else ""
    foreign = "WebView" in comp or "GPU" in comp or "vendor" in comp
    if k == "null_deref":
        steps.append("In %s, check every pointer the function dereferences at that line: a lookup that can fail "
                     "(FindClass, GetStringUTFChars, dlsym, a map lookup) or an object used after it was reset."
                     % (a["where"] or "the culprit frame"))
    elif k in ("use_after_free", "double_free", "heap_corruption", "wild_pointer", "bad_jump",
               "alloc_mismatch") and not foreign:
        steps.append("Reproduce with a memory checker so the crash points at the real bug: enable HWASan "
                     "(-fsanitize=hwaddress, arm64) or ASan in a debug build, or GWP-ASan in the manifest "
                     "(android:gwpAsanMode=\"always\" on <application>) for production-like runs.")
        if a["thread"] == "FinalizerDaemon":
            steps.append("The crash is in the finalizer: a Java object whose finalize()/Cleaner frees native memory "
                         "that was already freed by close(), or that other code still uses. Make release idempotent "
                         "(set the native handle to 0 after freeing) and do not free in both places.")
        if a["dealloc"]:
            d = a["dealloc"][0]
            steps.append("The memory was freed by %s %s: look at what still holds that pointer." % (
                d["lib"], d["func"] or "pc 0x" + d["pc"]))
    elif k == "jni_error":
        steps.append("Run a debug build with CheckJNI (adb shell setprop debug.checkjni 1, on by default for "
                     "debuggable apps) to catch the misuse at the call that makes it.")
    elif k == "stack_overflow":
        rep = Counter(f["func"].split("+")[0] for f in a["frames"] if f["func"]).most_common(1)
        if rep and rep[0][1] >= 3:
            steps.append("%s appears %d times in the first %d frames: that is the recursion. Add a depth limit "
                         "or turn it into a loop with an explicit stack." % (rep[0][0], rep[0][1], len(a["frames"])))
        else:
            steps.append("Find the repeating frames in the backtrace (the recursion) and add a depth limit, or "
                         "move large local arrays to the heap.")
    elif k in ("buffer_overflow", "stack_overflow_buffer"):
        steps.append("Check the buffer sizes in %s; replace strcpy/sprintf with bounded versions (strlcpy, "
                     "snprintf) and verify memcpy lengths." % (a["where"] or "the culprit function"))
    elif k == "cpp_exception":
        steps.append("Wrap the JNI entry point in try/catch (std::exception& e) and throw a Java exception with "
                     "env->ThrowNew instead of letting it escape.")
    elif k == "native_oom":
        steps.append("Check native memory with adb shell dumpsys meminfo <package> (Native Heap) before the "
                     "crash; downsample large bitmaps and release native buffers.")
    elif k == "fd_double_close":
        steps.append("Give each fd one owner (unique_fd or ParcelFileDescriptor.detachFd) and never close an fd "
                     "you passed to someone else.")
    elif k == "seccomp":
        steps.append("Update the library that makes the raw syscall (the culprit frame); recent NDK and library "
                     "versions use the allowed alternatives.")
    if cul.get("where") == "system":
        if "WebView" in comp:
            steps.insert(0, "The crash is inside WebView. Ask affected users to update Android System WebView and "
                         "Chrome; if it happens on one WebView version only, it is a WebView bug, not yours.")
        elif "GPU" in comp or "driver" in comp or "vendor" in comp:
            steps.insert(0, "The crash is in the device's GPU or vendor driver: check whether it is limited to one "
                         "chipset or device model; work around by avoiding the feature (a shader, texture format, "
                         "or hardware layer) on that device.")
        elif lib in ("libart.so",):
            steps.append("Crashes inside ART are usually caused earlier by app native code: JNI misuse or heap "
                         "corruption. Run a debug build with CheckJNI and HWASan.")
        elif lib in ("libhwui.so",):
            steps.append("A crash in HWUI on the RenderThread usually means a Bitmap or Canvas was used after "
                         "recycle(), or a custom View drew from a background thread.")
    if a["uptime"] is not None and a["uptime"] <= 5:
        steps.append("It crashed %d s after the process started: check what runs at startup (Application.onCreate, "
                     "System.loadLibrary, JNI_OnLoad)." % a["uptime"])
    if a["abi"] == "arm":
        steps.append("This was a 32-bit process. If the device is 64-bit, the app may be missing arm64-v8a "
                     "libraries for one of its native dependencies.")
    if not steps:
        steps.append("Read the top app frames with source code at hand.")
    return steps


def group(analyses):
    groups = OrderedDict()
    for a in analyses:
        g = groups.get(a["signature"])
        if g is None:
            g = groups[a["signature"]] = {"example": a, "count": 0, "devices": Counter(), "android": Counter(),
                                          "threads": Counter()}
        g["count"] += 1
        if a["device"]:
            g["devices"][a["device"]] += 1
        if a["android"]:
            g["android"][a["android"]] += 1
        if a["thread"]:
            g["threads"][a["thread"]] += 1
    out = []
    for g in groups.values():
        a = g["example"]
        out.append({"signature": a["signature"], "count": g["count"], "kind": a["kind"], "title": a["title"],
                    "signal": a["signal"], "where": a["where"], "culprit": a["culprit"],
                    "devices": g["devices"].most_common(5), "android": g["android"].most_common(5),
                    "threads": g["threads"].most_common(3), "crash": a, "next_steps": next_steps(a)})
    out.sort(key=lambda x: -x["count"])
    return out


def verdict(groups):
    if not groups:
        return "No native crash found."
    g = groups[0]
    a = g["crash"]
    where = a["where"] or "an unknown frame"
    comp = (a["culprit"] or {}).get("component", "")
    owner = {"app": "your app's native code", "engine": comp, "system": comp or "a system library",
             "java": "compiled Java/Kotlin code"}.get((a["culprit"] or {}).get("where", ""), "")
    sig = " (%s%s)" % (a["signal"], ", " + a["code"] if a["code"] else "") if a["signal"] else ""
    s = "%s%s in %s%s" % (g["title"], sig, where,
                               " - " + owner if owner and owner != a["culprit"]["lib"] else "")
    if a["thread"]:
        s += " on thread %s" % a["thread"]
    if g["count"] > 1:
        s += ", %d times" % g["count"]
    s += "."
    if len(groups) > 1:
        s += " %d other crash signature%s." % (len(groups) - 1, "" if len(groups) == 2 else "s")
    return s


# ------------------------------------------------------------------ output

def frame_line(f):
    if f["where"] == "app":
        owner = "your app"
    elif f["where"] == "java":
        owner = "Java/Kotlin (compiled)"
    elif f["where"] == "engine" or f["component"] != f["lib"]:
        owner = f["component"]
    else:
        owner = "Android system"
    return "| #%02d | %s | %s | %s |" % (f["n"], f["lib"], (f["func"] or "pc 0x" + f["pc"]).replace("|", "/"), owner)


def to_markdown(res):
    out = ["# Android native crash report", "", "**Verdict:** %s" % res["verdict"], ""]
    if res["java_crash"]:
        out += ["This log also has a Java crash (AndroidRuntime FATAL EXCEPTION): `%s`. That one is not a native "
                "crash; read its 'Caused by' lines." % res["java_crash"], ""]
    if not res["groups"]:
        return "\n".join(out)
    out += ["| # | Crash | Signal | Where | Thread | Count | Devices |", "|---|---|---|---|---|---:|---|"]
    for n, g in enumerate(res["groups"], 1):
        out.append("| %d | %s | %s | %s | %s | %d | %s |" % (
            n, g["title"], g["signal"] or "-", (g["where"] or "-").replace("|", "/"),
            ", ".join(t for t, _ in g["threads"]) or "-", g["count"],
            ", ".join("%s (Android %s)" % (d, g["crash"]["android"]) if len(g["devices"]) == 1 else d
                      for d, _ in g["devices"][:3]) or "-"))
    out.append("")
    for n, g in enumerate(res["groups"], 1):
        a = g["crash"]
        out += ["## %d. %s" % (n, g["title"]), ""]
        facts = []
        if a["signal"]:
            facts.append("%s (%s) %s, fault addr %s" % (a["signal"], a["signo"], a["code"], a["fault"]))
        if a["process"]:
            facts.append("process %s" % a["process"])
        if a["thread"]:
            facts.append("thread %s%s" % (a["thread"], " (" + a["thread_hint"] + ")" if a["thread_hint"] else ""))
        if a["abi"]:
            facts.append("ABI %s" % a["abi"])
        if a["uptime"] is not None:
            facts.append("%d s after start" % a["uptime"])
        if facts:
            out += ["; ".join(facts) + ".", ""]
        if a["abort"]:
            out += ["Abort message: `%s`" % a["abort"][:400], ""]
        for cause in a["causes"]:
            out += ["Cause line: `%s`" % cause, ""]
        out += [a["why"], ""]
        if a["frames"]:
            out += ["| Frame | Library | Function | Owner |", "|---|---|---|---|"]
            out += [frame_line(f) for f in a["frames"][:10]]
            if len(a["frames"]) > 10:
                out.append("| ... | %d more frames | | |" % (len(a["frames"]) - 10))
            out.append("")
        if a["unsymbolized"]:
            n_un = len(a["unsymbolized"])
            out += ["%d frame%s in libraries shipped with the app %s no function name (stripped library)." % (
                n_un, "" if n_un == 1 else "s", "has" if n_un == 1 else "have"), ""]
        out += ["**Next steps:**", ""] + ["%d. %s" % (i, s) for i, s in enumerate(g["next_steps"], 1)] + [""]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Explain Android native crashes (tombstones).")
    ap.add_argument("files", nargs="+", help="tombstone files, logcat with the DEBUG crash dump, or a pasted stack")
    ap.add_argument("--package", help="your app's package name, if the tombstone does not show it")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    crashes, java, recognised = [], [], False
    try:
        for path in args.files:
            lines = read_text(path)
            body, libc, jv, logcat = strip_logcat(lines)
            found = parse_tombstones(body)
            known = set((c["pid"], c["tid"]) for c in found)
            for text in libc:
                c = from_libc(text)
                if (c["pid"], c["tid"]) not in known:
                    found.append(c)
            crashes += found
            java += jv
            if found or logcat or jv:
                recognised = True
    except InputError as e:
        print(str(e))
        return 2
    if not recognised:
        print("No tombstone, logcat or native backtrace found in %s. Expected a tombstone (starts with '*** *** "
              "***' and 'Build fingerprint:'), logcat with 'F DEBUG' lines, or frames like '#00 pc 0004f9a8 "
              "/system/lib64/libc.so (abort+164)'." % ", ".join(os.path.basename(p) for p in args.files))
        return 2
    analyses = [analyse_crash(c, args.package) for c in crashes]
    groups = group(analyses)
    jc = ""
    for i, line in enumerate(java):
        m = JAVA_FATAL.search(line)
        if m:
            nxt = [l.strip() for l in java[i + 1:i + 4] if l.strip() and not l.strip().startswith("Process:")]
            jc = nxt[0] if nxt else m.group(1)
            break
    res = {"verdict": verdict(groups), "crashes": len(analyses), "groups": groups, "java_crash": jc}
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(to_markdown(res))
    return 1 if analyses else 0


if __name__ == "__main__":
    sys.exit(main())
