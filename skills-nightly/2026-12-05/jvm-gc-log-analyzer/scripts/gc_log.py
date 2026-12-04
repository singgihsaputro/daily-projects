#!/usr/bin/env python3
"""Find why a JVM spends time in garbage collection, from its GC log.

Reads JDK 9+ unified logs (-Xlog:gc*) for G1, Parallel, Serial, ZGC and
Shenandoah, and JDK 8 logs (-XX:+PrintGCDetails, -verbose:gc) for Parallel, CMS
and G1. Reports pause statistics, throughput, heap after GC over time, and the
causes behind long pauses: Full GCs, evacuation failures, humongous allocations,
metaspace, System.gc(), allocation stalls, CPU starvation. Standard library only;
it only reads the files.
"""
import argparse
import json
import math
import re
import sys

UNIT = {"B": 1.0 / (1024 * 1024), "K": 1.0 / 1024, "M": 1.0, "G": 1024.0}

U_LINE = re.compile(r"^((?:\[[^\]]*\])+)\s?(.*)$")
U_PAUSE = re.compile(
    r"GC\((\d+)\)\s+(?:[yo]: )?(Pause .+?)\s+"
    r"(?:(\d+(?:\.\d+)?)([BKMG])->(\d+(?:\.\d+)?)([BKMG])\((\d+(?:\.\d+)?)([BKMG])\)\s+)?"
    r"(\d+(?:\.\d+)?)ms\s*$")
U_CYCLE = re.compile(
    r"GC\((\d+)\)\s+(Garbage Collection|Minor Collection|Major Collection) \(([^)]*)\)\s+"
    r"(\d+)([BKMG])\(\d+%\)->(\d+)([BKMG])\(\d+%\)")
U_CPU = re.compile(r"GC\((\d+)\) User=([\d.]+)s Sys=([\d.]+)s Real=([\d.]+)s")
U_STALL = re.compile(r"Allocation Stall \(([^)]*)\) ([\d.]+)ms")
U_HUMONGOUS = re.compile(r"GC\((\d+)\) Humongous regions: (\d+)->(\d+)")
U_REGION = re.compile(r"(?:Heap [Rr]egion [Ss]ize|region size):?\s*(\d+)([KMG])")
U_MAXHEAP = re.compile(r"(?:Heap )?Max Capacity: (\d+)([KMG])")
U_USING = re.compile(r"\bUsing (G1|Parallel|Serial|The Z Garbage Collector|Z Garbage Collector|Shenandoah|Concurrent Mark Sweep)")

L_EVENT = re.compile(r"\[(Full GC|GC)\b")
L_HEAP = re.compile(r"(\d+(?:\.\d+)?)([BKMG])->(\d+(?:\.\d+)?)([BKMG])\((\d+(?:\.\d+)?)([BKMG])\)(?:,|\])")
L_G1HEAP = re.compile(r"Heap: (\d+(?:\.\d+)?)([BKMG])\((\d+(?:\.\d+)?)([BKMG])\)->(\d+(?:\.\d+)?)([BKMG])\((\d+(?:\.\d+)?)([BKMG])\)")
L_TIMES = re.compile(r"\[Times: user=([\d.]+) sys=([\d.]+), real=([\d.]+) secs\]")
L_SECS = re.compile(r"(\d+\.\d+) secs\]")
L_UPTIME = re.compile(r"(?:^|\s)(\d+\.\d{3}): \[")
ISO = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?)")
PARENS = re.compile(r"\((System\.gc\(\)|[^()]*)\)")


def mb(num, unit):
    return float(num) * UNIT[unit]


def pctl(values, p):
    if not values:
        return 0.0
    s = sorted(values)
    k = max(0, min(len(s) - 1, int(math.ceil(p / 100.0 * len(s))) - 1))  # nearest rank
    return s[k]


def fmt_ms(ms):
    if ms >= 1000:
        return "%.2f s" % (ms / 1000.0)
    if ms < 1:
        return "%.3f ms" % ms
    return "%.1f ms" % ms


def plural(n, word, many=None):
    return "%d %s" % (n, word if n == 1 else (many or word + "s"))


def fmt_span(sec):
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return "%dh %02dm" % (h, m)
    if m:
        return "%dm %02ds" % (m, s)
    return "%ds" % s


# ---------------------------------------------------------------- parsing

def new_event(gc_id, name, causes, ms, uptime, ts):
    return {"id": gc_id, "name": name, "causes": causes, "ms": ms, "uptime": uptime, "time": ts,
            "before": None, "after": None, "capacity": None, "user": None, "sys": None, "real": None,
            "evac_failure": False}


def parse_unified(lines, st):
    events = []
    by_id = {}
    pending_evac = set()
    for raw in lines:
        m = U_LINE.match(raw.strip())
        if not m:
            continue
        decos, msg = m.group(1), m.group(2)
        up = re.search(r"\[(\d+(?:\.\d+)?)s\]", decos)
        upms = re.search(r"\[(\d+)ms\]", decos)
        uptime = float(up.group(1)) if up else (int(upms.group(1)) / 1000.0 if upms else None)
        tsm = ISO.search(decos)
        ts = tsm.group(1) if tsm else ""
        u = U_USING.search(msg)
        if u:
            st["collector"] = {"The Z Garbage Collector": "ZGC", "Z Garbage Collector": "ZGC",
                               "Concurrent Mark Sweep": "CMS"}.get(u.group(1), u.group(1))
        r = U_REGION.search(msg)
        if r:
            st["region_mb"] = mb(r.group(1), r.group(2))
        r = U_MAXHEAP.search(msg)
        if r:
            st["max_heap_mb"] = mb(r.group(1), r.group(2))
        p = U_PAUSE.search(msg)
        if p:
            full = p.group(2)
            name = full.split(" (")[0].strip()
            causes = [c for c in PARENS.findall(full[len(name):])]
            ev = new_event(int(p.group(1)), name, causes, float(p.group(9)), uptime, ts)
            if p.group(3):
                ev["before"] = mb(p.group(3), p.group(4))
                ev["after"] = mb(p.group(5), p.group(6))
                ev["capacity"] = mb(p.group(7), p.group(8))
            if any(c.startswith("Evacuation Failure") for c in causes) or ev["id"] in pending_evac:
                ev["evac_failure"] = True
            events.append(ev)
            by_id.setdefault(ev["id"], []).append(ev)
            continue
        if re.search(r"GC\((\d+)\) To-space exhausted", msg):
            pending_evac.add(int(re.search(r"GC\((\d+)\)", msg).group(1)))
            continue
        c = U_CYCLE.search(msg)
        if c:
            st["cycles"].append({"id": int(c.group(1)), "kind": c.group(2), "cause": c.group(3), "uptime": uptime,
                                 "before": mb(c.group(4), c.group(5)), "after": mb(c.group(6), c.group(7))})
            continue
        c = U_CPU.search(msg)
        if c:
            for ev in by_id.get(int(c.group(1)), [])[-1:]:
                ev["user"], ev["sys"], ev["real"] = float(c.group(2)), float(c.group(3)), float(c.group(4))
            continue
        s = U_STALL.search(msg)
        if s:
            st["stalls"].append({"thread": s.group(1), "ms": float(s.group(2)), "uptime": uptime})
            continue
        h = U_HUMONGOUS.search(msg)
        if h:
            st["humongous_regions"] = max(st["humongous_regions"], int(h.group(2)))
            continue
        if "Concurrent Mark Abort" in msg:
            st["mark_aborts"] += 1
    return events


def parse_legacy(lines, st):
    events = []
    for line in lines:
        if L_EVENT.search(line) is None:
            g = L_G1HEAP.search(line)
            if g and events and events[-1]["after"] is None:
                ev = events[-1]
                ev["before"], ev["after"] = mb(g.group(1), g.group(2)), mb(g.group(5), g.group(6))
                ev["capacity"] = mb(g.group(7), g.group(8))
            t = L_TIMES.search(line)
            if t and events and events[-1]["real"] is None:
                events[-1]["user"], events[-1]["sys"], events[-1]["real"] = map(float, t.groups())
            continue
        low = line.lower()
        if "concurrent" in low and "concurrent mode failure" not in low:
            continue
        times = L_TIMES.search(line)
        body = line[:times.start()] if times else line
        secs = L_SECS.findall(body)
        if not secs:
            continue
        start = L_EVENT.search(body)
        head = body[start.start():]
        full = start.group(1) == "Full GC"
        causes = [c for c in PARENS.findall(head[1:].split("[")[0])
                  if not re.match(r"^\d+(?:\.\d+)?[BKMG]$", c)]
        lowhead = head.lower()
        if full:
            name = "Pause Full"
        elif "remark" in lowhead:
            name = "Pause Remark"
        elif "cleanup" in lowhead:
            name = "Pause Cleanup"
        elif "initial mark" in lowhead:
            name = "Pause Initial Mark"
        elif "(mixed)" in lowhead:
            name = "Pause Mixed"
        else:
            name = "Pause Young"
        up = L_UPTIME.search(line)
        tsm = ISO.search(line)
        ev = new_event(None, name, [c for c in causes if c not in ("young", "mixed")],
                       float(secs[-1]) * 1000.0, float(up.group(1)) if up else None, tsm.group(1) if tsm else "")
        heaps = L_HEAP.findall(re.sub(r"\[(?:Metaspace|PSPermGen|CMS Perm )[^\]]*\]", "", body))
        if heaps:
            hb = heaps[-1]
            ev["before"], ev["after"], ev["capacity"] = mb(hb[0], hb[1]), mb(hb[2], hb[3]), mb(hb[4], hb[5])
        if times:
            ev["user"], ev["sys"], ev["real"] = map(float, times.groups())
        if "to-space exhausted" in low or "promotion failed" in low:
            ev["evac_failure"] = True
        if "concurrent mode failure" in low:
            st["cms_failures"] += 1
        if "PSYoungGen" in line or "ParOldGen" in line:
            st["collector"] = st["collector"] or "Parallel"
        elif "ParNew" in line or "CMS" in line:
            st["collector"] = st["collector"] or "CMS"
        elif "G1" in line or "GC pause" in line:
            st["collector"] = st["collector"] or "G1"
        elif "DefNew" in line:
            st["collector"] = st["collector"] or "Serial"
        events.append(ev)
    return events


def parse(text):
    st = {"collector": "", "region_mb": None, "max_heap_mb": None, "cycles": [], "stalls": [],
          "humongous_regions": 0, "mark_aborts": 0, "cms_failures": 0, "format": ""}
    lines = text.splitlines()
    unified = sum(1 for ln in lines[:400] if ln.startswith("[") and "][" in ln and ("gc" in ln))
    if unified:
        st["format"] = "unified (JDK 9+)"
        events = parse_unified(lines, st)
    else:
        st["format"] = "JDK 8"
        events = parse_legacy(lines, st)
    if not st["collector"]:
        names = " ".join(e["name"] + " " + " ".join(e["causes"]) for e in events)
        if "G1" in names or "Mixed" in names or "Remark" in names:
            st["collector"] = "G1"
        elif "Mark Start" in names or st["cycles"]:
            st["collector"] = "ZGC"
        elif "Init Mark" in names or "Degenerated" in names:
            st["collector"] = "Shenandoah"
    return events, st


# ---------------------------------------------------------------- analysis

def analyze(text, pause_goal_ms=None):
    events, st = parse(text)
    stw = events
    res = {"format": st["format"], "collector": st["collector"] or "unknown", "events": len(stw),
           "findings": [], "pauses": [], "verdict": "", "span_sec": None, "throughput_pct": None,
           "heap": {}, "stalls": {}}
    if not stw and not st["stalls"] and not st["cycles"]:
        res["verdict"] = "not a GC log"
        return res
    ups = [e["uptime"] for e in stw if e["uptime"] is not None] + [s["uptime"] for s in st["stalls"] if s["uptime"] is not None]
    span = (max(ups) - min(ups)) if len(ups) > 1 else None
    total_ms = sum(e["ms"] for e in stw)
    res["span_sec"] = span
    if span and span > 0:
        res["throughput_pct"] = round(100.0 * (1 - (total_ms / 1000.0) / span), 2)
    groups = {}
    for e in stw:
        groups.setdefault(e["name"], []).append(e["ms"])
    for name, ms in sorted(groups.items(), key=lambda kv: -sum(kv[1])):
        res["pauses"].append({"type": name, "count": len(ms), "total_ms": round(sum(ms), 3),
                              "avg_ms": round(sum(ms) / len(ms), 3), "p95_ms": round(pctl(ms, 95), 3),
                              "max_ms": round(max(ms), 3)})
    all_ms = [e["ms"] for e in stw]
    res["all"] = {"count": len(all_ms), "total_ms": round(total_ms, 3), "p50_ms": round(pctl(all_ms, 50), 3),
                  "p99_ms": round(pctl(all_ms, 99), 3), "max_ms": round(max(all_ms), 3) if all_ms else 0}

    caps = [e["capacity"] for e in stw if e["capacity"]]
    max_heap = st["max_heap_mb"] or (max(caps) if caps else None)
    res["heap"]["max_mb"] = round(max_heap, 1) if max_heap else None
    afters = [e for e in stw if e["after"] is not None and e["uptime"] is not None]
    if not afters and st["cycles"]:
        afters = [c for c in st["cycles"] if c["uptime"] is not None]
    fulls = [e for e in stw if e["name"] == "Pause Full"]
    find = res["findings"]

    def add(severity, kind, title, evidence, fix):
        find.append({"severity": severity, "kind": kind, "title": title, "evidence": evidence, "fix": fix})

    # heap after GC: thirds of the log
    if len(afters) >= 6 and max_heap:
        n = len(afters)
        thirds = [afters[: n // 3], afters[n // 3: 2 * n // 3], afters[2 * n // 3:]]
        lows = [min(e["after"] for e in t) for t in thirds]
        res["heap"]["after_gc_low_mb"] = [round(x, 1) for x in lows]
        full_after = [e["after"] for e in fulls if e["after"] is not None]
        res["heap"]["after_full_gc_mb"] = [round(x, 1) for x in full_after]
        rising = lows[2] - lows[0] > 0.15 * max_heap and lows[1] >= lows[0] and lows[2] >= lows[1]
        full_high = full_after and full_after[-1] > 0.8 * max_heap
        if rising or full_high:
            ev = ("Lowest heap after GC rose %s \u2192 %s \u2192 %s MB across the log (max heap %s MB)"
                  % (round(lows[0]), round(lows[1]), round(lows[2]), round(max_heap)))
            if full_after:
                ev += "; heap after the last Full GC: %s MB (%d%%)" % (round(full_after[-1]), 100 * full_after[-1] / max_heap)
            add("problem", "leak", "Live data keeps growing: memory leak or heap too small", ev,
                "Take a heap dump when the heap is high (jcmd <pid> GC.heap_dump /tmp/heap.hprof, or "
                "-XX:+HeapDumpOnOutOfMemoryError) and look at the dominators (Eclipse MAT). Usual causes: unbounded "
                "caches and maps, sessions, ThreadLocals, listeners never removed. If the live set is legitimately "
                "this large, raise -Xmx (and the container memory limit).")

    if fulls:
        causes = {}
        for e in fulls:
            for c in e["causes"] or ["unknown"]:
                causes[c] = causes.get(c, 0) + 1
        cause_txt = ", ".join("%s \u00d7%d" % kv for kv in sorted(causes.items(), key=lambda kv: -kv[1]))
        longest = max(e["ms"] for e in fulls)
        coll = res["collector"]
        sev = "problem" if coll in ("G1", "ZGC", "Shenandoah", "CMS") or longest >= 1000 else "warning"
        fix = {"G1": "In G1 a Full GC is a fallback: the concurrent cycle didn't finish in time. Fix the cause "
                     "shown in the other findings (humongous objects, evacuation failure, a leak). Starting marking "
                     "earlier helps: -XX:InitiatingHeapOccupancyPercent=35 or more headroom (-Xmx).",
               "Parallel": "Parallel collects the old generation with a stop-the-world Full GC by design. If these "
                           "pauses hurt response times, move to G1 (-XX:+UseG1GC), or give the old generation more "
                           "room so they happen less often."}.get(
            coll, "Find the cause in the other findings; give the heap more room or move to G1/ZGC.")
        add(sev, "full_gc", "%s, longest %s" % (plural(len(fulls), "Full GC"), fmt_ms(longest)),
            "Causes: %s." % cause_txt, fix)

    evac = [e for e in stw if e["evac_failure"]]
    if evac:
        add("problem", "evac_failure",
            "%s (to-space exhausted)" % plural(len(evac), "evacuation failure"),
            "%s %s uptime: no free space to copy live objects into; these pauses took %s."
            % ("GC(%s) at" % ", ".join(str(e["id"]) for e in evac[:5]) if all(e["id"] is not None for e in evac) else "At",
               ", ".join("%.0fs" % e["uptime"] for e in evac[:5] if e["uptime"] is not None) or "unknown",
               ", ".join(fmt_ms(e["ms"]) for e in evac[:5])),
            "The heap ran out of space during a young GC. Give it headroom (-Xmx, or -XX:G1ReservePercent=15), "
            "reduce humongous allocations, and start marking earlier (-XX:InitiatingHeapOccupancyPercent).")

    hum = [e for e in stw if any("Humongous" in c for c in e["causes"])]
    if hum or st["humongous_regions"] >= 50:
        region = st["region_mb"]
        ev = "%s triggered by humongous allocations" % plural(len(hum), "GC")
        if st["humongous_regions"]:
            ev += "; up to %d humongous regions in use" % st["humongous_regions"]
        if region:
            ev += "; region size %s MB, so any object of %s MB or more is humongous" % (
                ("%g" % region), ("%g" % (region / 2)))
        add("warning" if len(hum) < 20 else "problem", "humongous", "Large (humongous) object allocations", ev,
            "Objects of at least half a G1 region (byte arrays for uploads, big JSON/Strings, large collections) "
            "skip the young generation. Stream large payloads instead of buffering them, reuse big buffers, or "
            "raise -XX:G1HeapRegionSize (a power of 2) so they fit in normal regions.")

    meta = [e for e in stw if any("Metadata GC Threshold" in c or "Metaspace" in c for c in e["causes"])]
    if meta:
        add("warning", "metaspace", "%s triggered by metaspace" % plural(len(meta), "GC"),
            "Cause 'Metadata GC Threshold' or 'Metaspace' on %s." % plural(len(meta), "GC"),
            "Classes are being loaded faster than metaspace grows. At startup, set -XX:MetaspaceSize=256m to "
            "avoid the early GCs. If it keeps happening later, look for a class loader leak (redeploys, "
            "dynamic proxies or scripting engines generating classes).")

    sysgc = [e for e in stw if any(c in ("System.gc()", "Diagnostic Command", "Heap Inspection Initiated GC") or "System.gc" in c for c in e["causes"])]
    if sysgc:
        add("warning", "system_gc", "%s (System.gc() or jcmd/jmap)" % plural(len(sysgc), "explicit GC"),
            "Longest %s." % fmt_ms(max(e["ms"] for e in sysgc)),
            "Find who calls it: application code, RMI (sun.rmi.dgc.*.gcInterval, hourly by default), or "
            "monitoring running jmap -histo / GC.class_histogram. With G1 use -XX:+ExplicitGCInvokesConcurrent; "
            "-XX:+DisableExplicitGC ignores the calls (but direct ByteBuffer allocation relies on them).")

    gclocker = [e for e in stw if any("GCLocker" in c for c in e["causes"])]
    if len(gclocker) >= 5:
        add("info", "gclocker", "%s delayed by JNI critical sections (GCLocker)" % plural(len(gclocker), "GC"),
            "Cause 'GCLocker Initiated GC'.",
            "Native code (compression, crypto, some drivers) holds JNI critical regions. Usually harmless; if they "
            "come with Full GCs, update the native library.")

    if st["stalls"]:
        total = sum(s["ms"] for s in st["stalls"])
        longest = max(s["ms"] for s in st["stalls"])
        threads = sorted({s["thread"] for s in st["stalls"]})
        res["stalls"] = {"count": len(st["stalls"]), "total_ms": round(total, 1), "max_ms": round(longest, 1)}
        add("problem", "alloc_stall", "%s (%s in total, longest %s)" % (plural(len(st["stalls"]), "allocation stall"), fmt_ms(total), fmt_ms(longest)),
            "Application threads waited for memory because the concurrent collector fell behind: %s%s."
            % (", ".join(threads[:4]), "\u2026" if len(threads) > 4 else ""),
            "ZGC/Shenandoah need headroom: raise -Xmx (ZGC wants room for the allocation rate times the GC cycle "
            "time), check the live set isn't growing, and on JDK 21+ use Generational ZGC (-XX:+ZGenerational).")

    degen = [e for e in stw if "Degenerated" in e["name"]]
    if degen:
        add("problem", "degenerated", "%s" % plural(len(degen), "Shenandoah degenerated GC"),
            "Longest %s." % fmt_ms(max(e["ms"] for e in degen)),
            "The concurrent cycle ran out of memory and finished stop-the-world. Raise -Xmx or start cycles "
            "earlier (-XX:ShenandoahMinFreeThreshold).")

    if st["cms_failures"]:
        add("problem", "cms_failure", plural(st["cms_failures"], "CMS concurrent mode failure"), "The old generation filled "
            "before CMS finished.", "CMS is removed in JDK 14+. Move to G1; meanwhile lower "
            "-XX:CMSInitiatingOccupancyFraction (with -XX:+UseCMSInitiatingOccupancyOnly) or raise the heap.")

    starved = [e for e in stw if e["real"] is not None and e["real"] >= 0.1 and e["real"] > 1.5 * (e["user"] + e["sys"])
               and e["user"] is not None]
    if starved:
        worst = max(starved, key=lambda e: e["real"])
        add("problem", "cpu_starved", "%s where GC threads waited for CPU" % plural(len(starved), "pause"),
            "Worst: real %.2fs while user+sys was %.2fs." % (worst["real"], worst["user"] + worst["sys"]),
            "The wall-clock time is much longer than the CPU time the GC used: the GC threads were not running. "
            "Usual causes: a container CPU limit (cgroup throttling) with more GC threads than CPUs "
            "(set -XX:ParallelGCThreads / -XX:ActiveProcessorCount to the limit), swapping, or a noisy host.")
    high_sys = [e for e in stw if e["sys"] is not None and e["user"] is not None and e["sys"] >= 0.05 and e["sys"] > 0.5 * e["user"]]
    if high_sys:
        add("warning", "high_sys", "%s with high system time" % plural(len(high_sys), "pause"),
            "Example: user %.2fs, sys %.2fs." % (high_sys[0]["user"], high_sys[0]["sys"]),
            "The kernel was busy during GC: swapping, transparent huge pages compaction "
            "(set THP to madvise), or memory being zeroed on first touch (-XX:+AlwaysPreTouch at startup).")

    goal = pause_goal_ms or (200.0 if res["collector"] == "G1" else None)
    young = [e for e in stw if e["name"] in ("Pause Young", "Pause Mixed")]
    if goal and young:
        over = [e for e in young if e["ms"] > goal]
        if len(over) >= max(3, len(young) // 20):
            add("warning", "pause_goal", "%d of %d young/mixed pauses over the %d ms goal" % (len(over), len(young), goal),
                "p95 young/mixed pause %s." % fmt_ms(pctl([e["ms"] for e in young], 95)),
                "Long young pauses come from a large young generation with many survivors, or many references "
                "between regions. Check -Xmn or NewRatio isn't fixed (it disables G1's pause tuning), and look at "
                "the evacuation phases in the log (-Xlog:gc+phases=debug).")
    young_up = [e["uptime"] for e in young if e["uptime"] is not None]
    if len(young_up) >= 20 and span:
        gaps = [b - a for a, b in zip(young_up, young_up[1:]) if b >= a]
        mean_gap = sum(gaps) / len(gaps) if gaps else None
        if mean_gap is not None and mean_gap < 1.0:
            add("warning", "frequent_young", "Young GC every %.2f s on average" % mean_gap,
                "%d young pauses in %s." % (len(young), fmt_span(span)),
                "The application allocates fast relative to the young generation. Reduce allocation (object "
                "churn in hot loops, logging, boxing) or give the heap more room so the young generation grows.")
    if res["throughput_pct"] is not None and res["throughput_pct"] < 95:
        add("problem", "throughput", "Only %.1f%% of the time outside GC pauses" % res["throughput_pct"],
            "%s of pauses in %s." % (fmt_ms(total_ms), fmt_span(span)),
            "The JVM spends too much time collecting: see the other findings; usually the heap is too small "
            "for the live data.")

    order = {"problem": 0, "warning": 1, "info": 2}
    find.sort(key=lambda f: order[f["severity"]])
    if find:
        res["verdict"] = find[0]["title"]
    else:
        res["verdict"] = "GC looks healthy"
    return res


# ---------------------------------------------------------------- output

def to_markdown(r, name):
    out = ["# GC log report: %s" % name, ""]
    if r["verdict"] == "not a GC log":
        out.append("No GC events found. Expected a log from -Xlog:gc* (JDK 9+) or -XX:+PrintGCDetails / -verbose:gc (JDK 8).")
        return "\n".join(out) + "\n"
    meta = ["Collector: %s" % r["collector"], "format: %s" % r["format"]]
    if r["span_sec"]:
        meta.append("covers %s" % fmt_span(r["span_sec"]))
    if r["heap"].get("max_mb"):
        meta.append("max heap %s MB" % int(round(r["heap"]["max_mb"])))
    out.append(" \u00b7 ".join(meta))
    out.append("")
    out.append("**Verdict:** %s." % r["verdict"])
    out.append("")
    if r["pauses"]:
        tp = " Throughput (time outside pauses): **%.2f%%**." % r["throughput_pct"] if r["throughput_pct"] is not None else ""
        out.append("%d pauses, %s in total, p50 %s, p99 %s, max %s.%s" % (
            r["all"]["count"], fmt_ms(r["all"]["total_ms"]), fmt_ms(r["all"]["p50_ms"]), fmt_ms(r["all"]["p99_ms"]),
            fmt_ms(r["all"]["max_ms"]), tp))
        out.append("")
        out.append("| Pause | Count | Total | Average | p95 | Max |")
        out.append("|---|---|---|---|---|---|")
        for p in r["pauses"]:
            out.append("| %s | %d | %s | %s | %s | %s |" % (p["type"], p["count"], fmt_ms(p["total_ms"]), fmt_ms(p["avg_ms"]),
                                                       fmt_ms(p["p95_ms"]), fmt_ms(p["max_ms"])))
        out.append("")
    lows = r["heap"].get("after_gc_low_mb")
    if lows:
        out.append("Lowest heap after GC by third of the log: %s MB." % " \u2192 ".join(str(int(round(x))) for x in lows))
        out.append("")
    if r["findings"]:
        out.append("## Findings")
        out.append("")
        for i, f in enumerate(r["findings"], 1):
            out.append("### %d. %s (%s)" % (i, f["title"], f["severity"]))
            out.append("")
            out.append(f["evidence"])
            out.append("")
            out.append("**Fix:** " + f["fix"])
            out.append("")
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Find why a JVM spends time in GC, from its GC log.")
    ap.add_argument("logs", nargs="+", help="GC log files (-Xlog:gc* or -XX:+PrintGCDetails); rotated files in order")
    ap.add_argument("--pause-goal", type=float, help="pause goal in ms (default 200 for G1, from MaxGCPauseMillis)")
    ap.add_argument("--json", action="store_true", help="print JSON")
    args = ap.parse_args(argv)
    texts = []
    for path in args.logs:
        with open(path, encoding="utf-8", errors="replace") as f:
            texts.append(f.read())
    r = analyze("\n".join(texts), args.pause_goal)
    name = ", ".join(args.logs)
    sys.stdout.write(json.dumps(r, indent=2) + "\n" if args.json else to_markdown(r, name))
    if r["verdict"] == "not a GC log":
        return 2
    return 1 if any(f["severity"] in ("problem", "warning") for f in r["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
