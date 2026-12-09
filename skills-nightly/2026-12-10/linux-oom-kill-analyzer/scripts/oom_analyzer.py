#!/usr/bin/env python3
"""Explain Linux OOM kills from kernel logs and kubectl describe output.

Reads dmesg (plain or -T), journalctl -k, /var/log/syslog, /var/log/messages or kern.log, plain or
gzipped, plus systemd-oomd and earlyoom lines and `kubectl describe pod` output. For each kill it says
whether a container or service hit its own memory limit or the whole machine ran out, who was using
the memory, and what to change. Standard library only; no network access.
"""
import argparse
import gzip
import json
import os
import re
import sys
from collections import Counter, OrderedDict
from datetime import datetime

PAGE_KB = 4


class InputError(Exception):
    pass


# ------------------------------------------------------------------ line prefixes

P_UPTIME = re.compile(r"^\[\s*(\d+\.\d+)\]\s?")
P_DMESG_T = re.compile(r"^\[(\w{3} \w{3}\s+\d{1,2} \d\d:\d\d:\d\d \d{4})\]\s?")
P_SYSLOG = re.compile(r"^(\w{3}\s+\d{1,2} \d\d:\d\d:\d\d) (\S+) ([\w./@-]+?)(?:\[\d+\])?: ")
P_ISO = re.compile(r"^(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?)\s+"
                   r"(?:(\S+) ([\w./@-]+?)(?:\[\d+\])?: )?")

# ------------------------------------------------------------------ kernel OOM messages

INVOKED = re.compile(r"^(.+?) invoked oom-killer: gfp_mask=(0x[0-9a-f]+)(?:\(([^)]*)\))?,"
                     r"(?: nodemask=[^,]*,)? order=(-?\d+), oom_score_adj=(-?\d+)")
MEMCG_USAGE = re.compile(r"^memory: usage (\d+)kB, limit (\d+)kB, failcnt (\d+)")
SWAP_USAGE = re.compile(r"^(?:swap|memory\+swap): usage (\d+)kB, limit (\d+)kB")
STATS_FOR = re.compile(r"^Memory cgroup stats for (\S*?):(.*)$")
STAT_LINE = re.compile(r"^\s*([a-z_]+) (\d+)\s*$")
V1_PAIR = re.compile(r"([a-z_]+):(\d+)KB")
TASK_IN = re.compile(r"^Task in (\S+) killed as a result of limit of (\S+)")
MEMINFO_PAIR = re.compile(r"\b([a-z_]+):(\d+)\b")
MEMINFO_KEYS = {"active_anon", "inactive_anon", "isolated_anon", "active_file", "inactive_file",
                "isolated_file", "unevictable", "dirty", "writeback", "slab_reclaimable", "slab_unreclaimable",
                "mapped", "shmem", "pagetables", "sec_pagetables", "bounce", "free", "free_pcp", "free_cma",
                "kernel_misc_reclaimable"}
SWAP_LINE = re.compile(r"^(Free|Total) swap\s*=\s*(\d+)kB")
PAGES_RAM = re.compile(r"^(\d+) pages RAM")
PAGES_RESERVED = re.compile(r"^(\d+) pages reserved")
HUGE = re.compile(r"hugepages_total=(\d+) hugepages_free=(\d+) hugepages_surp=\d+ hugepages_size=(\d+)kB")
TASK_HDR = re.compile(r"^\[\s*pid\s*\]\s+(.*\bname)\s*$")
TASK_ROW = re.compile(r"^\[\s*(\d+)\]\s+(.*)$")
OOMKILL = re.compile(r"^oom-kill:(.*)$")
KILLED = re.compile(r"^(?:(Memory cgroup out of memory|Out of memory(?: \(oom_kill_allocating_task\))?): )?"
                    r"Killed process (\d+) \((.*?)\) total-vm:(\d+)kB, anon-rss:(\d+)kB, file-rss:(\d+)kB"
                    r"(?:, shmem-rss:(\d+)kB)?(?:, UID:(\d+))?(?:,? pgtables:(\d+)kB)?(?:,? oom_score_adj:(-?\d+))?")
KILL_OLD = re.compile(r"^(Memory cgroup out of memory|Out of memory): Kill process (\d+) \((.*?)\) score (\d+)")
REAPED = re.compile(r"^oom_reaper: reaped process (\d+) \((.*?)\)")
ALLOC_FAIL = re.compile(r"^(.+?): page allocation failure: order:(\d+), mode:(0x[0-9a-f]+)(?:\(([^)]*)\))?")
PANIC = re.compile(r"Kernel panic - not syncing: (.*(?:[Oo]ut of memory|deadlocked on memory).*)$")
NO_KILLABLE = re.compile(r"Out of memory and no killable processes")

# ------------------------------------------------------------------ user-space killers and systemd

OOMD_KILL = re.compile(r"^Killed (\S+) due to (.*)$")
EARLY_KILL = re.compile(r'^sending (SIG\w+) to process (\d+) uid (\d+) "(.*?)": (?:oom_score|badness) (-?\d+), '
                        r'VmRSS (\d+) MiB')
SYSTEMD_OOM = re.compile(r"^(\S+\.(?:service|scope)): (?:A process of this unit has been killed by the OOM killer"
                         r"|Failed with result 'oom-kill')")

# ------------------------------------------------------------------ cgroup paths

K8S_POD = re.compile(r"pod([0-9a-f]{8}[-_][0-9a-f]{4}[-_][0-9a-f]{4}[-_][0-9a-f]{4}[-_][0-9a-f]{12})")
K8S_QOS = re.compile(r"kubepods[-/.](burstable|besteffort)")
CONTAINER_ID = re.compile(r"(?:cri-containerd-|crio-|docker-|libpod-)?([0-9a-f]{64})(?:\.scope)?$")
DOCKER = re.compile(r"(?:/docker/|docker-)([0-9a-f]{64})")
SERVICE = re.compile(r"([\w@.:-]+\.service)$")
SCOPE = re.compile(r"([\w@.:-]+\.scope)$")

IMPORTANT = {
    "sshd": "the SSH server: when it dies you lose remote access",
    "systemd-journald": "the system logger",
    "systemd": "the init system",
    "dockerd": "the Docker daemon: all containers lose their manager",
    "containerd": "the container runtime",
    "kubelet": "the Kubernetes node agent: the node goes NotReady",
    "postgres": "the PostgreSQL server: all connections drop and it runs crash recovery",
    "mysqld": "the MySQL server: all connections drop and InnoDB runs crash recovery",
    "mariadbd": "the MariaDB server: all connections drop and InnoDB runs crash recovery",
    "mongod": "the MongoDB server",
    "redis-server": "Redis: data since the last save is lost unless persistence is on",
    "nginx": "the web server",
    "haproxy": "the load balancer",
}

POOLS = {
    "php-fpm": "PHP-FPM: set pm.max_children to (memory you can give PHP) / (average worker RSS, here {avg}); "
               "pm.max_requests = 500 recycles workers that grow.",
    "apache2": "Apache prefork: lower MaxRequestWorkers to (memory for Apache) / (average process RSS, here {avg}).",
    "httpd": "Apache prefork: lower MaxRequestWorkers to (memory for Apache) / (average process RSS, here {avg}).",
    "gunicorn": "gunicorn: fewer --workers, and --max-requests 1000 --max-requests-jitter 100 to recycle workers.",
    "uwsgi": "uWSGI: fewer processes, and max-requests / reload-on-rss to recycle workers.",
    "celery": "Celery: lower --concurrency and set --max-tasks-per-child / --max-memory-per-child.",
    "postgres": "PostgreSQL: each connection is a process; lower max_connections or put a pooler (PgBouncer) in "
                "front, and keep work_mem x connections well under RAM.",
    "chrome": "Headless Chrome: run fewer browsers in parallel and close pages after use.",
    "chromium": "Headless Chromium: run fewer browsers in parallel and close pages after use.",
    "node": "Node.js: fewer cluster workers or PM2 instances, and --max-old-space-size per worker.",
    "python3": "Python workers: fewer processes, or recycle them after N jobs.",
    "python": "Python workers: fewer processes, or recycle them after N jobs.",
    "ruby": "Ruby (Puma/Unicorn/Sidekiq): fewer workers, and a worker killer that recycles processes over a size.",
    "java": "Several JVMs: give each an explicit -Xmx so their sum fits in RAM.",
}

RUNTIME = [
    (re.compile(r"^java$"), "Java: the heap is only part of the process. Set -XX:MaxRAMPercentage=70 (or an "
                            "-Xmx about 70% of the limit) so heap, metaspace, threads and direct buffers fit, "
                            "and check -Xmx is not equal to the limit."),
    (re.compile(r"^(node|nodejs)$"), "Node.js: set NODE_OPTIONS=--max-old-space-size=<about 75% of the limit in MB> "
                                     "so V8 collects garbage before the limit; a heap that still grows is a leak "
                                     "(take heap snapshots)."),
    (re.compile(r"^(python[\d.]*|gunicorn|uwsgi|celery)$"), "Python: watch for caches and lists that only grow; "
                                                             "recycle workers (gunicorn --max-requests, celery "
                                                             "--max-tasks-per-child)."),
    (re.compile(r"^php-fpm"), "PHP-FPM: memory_limit applies per request; the pool size (pm.max_children) times "
                              "the worker size must fit in the limit."),
    (re.compile(r"^(postgres|postmaster)$"), "PostgreSQL: shared_buffers plus work_mem x active queries must fit; "
                                             "lower work_mem or max_connections, and check for one huge query."),
    (re.compile(r"^(mysqld|mariadbd)$"), "MySQL/MariaDB: innodb_buffer_pool_size about 50-60% of the memory "
                                         "available to it, and per-connection buffers x max_connections on top."),
    (re.compile(r"^redis-server$"), "Redis: set maxmemory below the limit with an eviction policy "
                                    "(maxmemory-policy allkeys-lru for a cache)."),
    (re.compile(r"^mongod$"), "MongoDB: set storage.wiredTiger.engineConfig.cacheSizeGB below half the limit."),
    (re.compile(r"^(dotnet|.*\.dll)$"), ".NET: set DOTNET_GCHeapHardLimitPercent (for example 0x46 = 70%) below "
                                        "the container limit."),
    (re.compile(r"^(chrome|chromium|headless_shell)"), "Chrome: run fewer tabs or browsers per container, and pass "
                                                       "--disable-dev-shm-usage when /dev/shm is small."),
    (re.compile(r"^(ffmpeg|convert|magick)$"), "Media processing: limit parallel jobs; for ImageMagick set memory "
                                               "and map limits in policy.xml."),
]


# ------------------------------------------------------------------ helpers

def fmt_kb(kb):
    if kb is None:
        return "-"
    kb = float(kb)
    if kb >= 1024 * 1024:
        return "%.1f GiB" % (kb / 1024 / 1024)
    if kb >= 1024:
        return "%d MiB" % round(kb / 1024)
    return "%d KiB" % kb


def fmt_dur(s):
    s = int(round(s))
    if s < 120:
        return "%d s" % s
    if s < 7200:
        return "%d min" % round(s / 60.0)
    if s < 172800:
        return "%.1f h" % (s / 3600.0)
    return "%.1f days" % (s / 86400.0)


def read_lines(path):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as e:
        raise InputError("Cannot read %s: %s" % (path, e.strerror or e))
    if data[:2] == b"\x1f\x8b":
        try:
            data = gzip.decompress(data)
        except (OSError, EOFError) as e:
            raise InputError("%s looks gzipped but cannot be decompressed: %s" % (path, e))
    if b"\x00" in data[:4096]:
        raise InputError("%s is a binary file, not a text log. For the journal, export text with "
                         "journalctl -k -o short-iso > kernel.log." % os.path.basename(path))
    return data.decode("utf-8", "replace").splitlines()


def parse_time(kind, s):
    try:
        if kind == "uptime":
            v = float(s)
            d, rem = divmod(int(v), 86400)
            return v, "boot+%s%02d:%02d:%02d" % ("%dd " % d if d else "", rem // 3600, rem % 3600 // 60, rem % 60)
        if kind == "dmesgT":
            dt = datetime.strptime(" ".join(s.split()), "%a %b %d %H:%M:%S %Y")
            disp = dt.strftime("%Y-%m-%d %H:%M:%S")
        elif kind == "syslog":
            dt = datetime.strptime("2000 " + " ".join(s.split()), "%Y %b %d %H:%M:%S")
            disp = dt.strftime("%b %d %H:%M:%S")
        else:
            dt = datetime.strptime(s[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")
            disp = dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None, s
    return (dt - datetime(1970, 1, 1)).total_seconds(), disp


def split_prefix(line):
    """Return (content, time_kind, time_text, host, tag) or None when the line has no log prefix."""
    m = P_DMESG_T.match(line)
    if m:
        return line[m.end():], "dmesgT", m.group(1), "", "kernel"
    m = P_UPTIME.match(line)
    if m:
        return line[m.end():], "uptime", m.group(1), "", "kernel"
    for kind, rx in (("syslog", P_SYSLOG), ("iso", P_ISO)):
        m = rx.match(line)
        if m:
            rest = line[m.end():]
            tag = (m.group(3) or "kernel") if kind == "iso" else m.group(3)
            host = (m.group(2) or "") if kind == "iso" else m.group(2)
            u = P_UPTIME.match(rest)
            if u:
                rest = rest[u.end():]
            return rest, kind, m.group(1), host, tag
    return None


def quantity_kb(q):
    """Kubernetes quantity (1Gi, 512Mi, 1G, 500M, 1073741824) to kB."""
    m = re.match(r"^(\d+(?:\.\d+)?)([KMGTE]i?|k|m)?$", q.strip())
    if not m:
        return None
    n, unit = float(m.group(1)), m.group(2) or ""
    mult = {"": 1, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "Ki": 1024, "Mi": 1024 ** 2,
            "Gi": 1024 ** 3, "Ti": 1024 ** 4, "m": 1e-3}.get(unit, 1)
    return n * mult / 1024.0


def cgroup_unit(path):
    """Describe a cgroup path: Kubernetes container, Docker container, systemd service or the machine."""
    if not path:
        return {"type": "unknown", "label": "", "path": ""}
    if path == "/":
        return {"type": "root", "label": "the whole machine (root cgroup)", "path": path}
    m = K8S_POD.search(path)
    if "kubepods" in path and m:
        uid = m.group(1).replace("_", "-")
        q = K8S_QOS.search(path)
        qos = q.group(1) if q else "guaranteed"
        last = path.rstrip("/").split("/")[-1]
        c = CONTAINER_ID.search(last)
        cid = c.group(1)[:12] if c and not last.startswith(("kubepods", "pod")) else ""
        return {"type": "k8s", "label": "k8s pod %s (%s)%s" % (uid, qos, ", container " + cid if cid else ""),
                "pod_uid": uid, "qos": qos, "container": cid, "path": path}
    if "kubepods" in path:
        return {"type": "k8s-node", "label": "all pods on the node (%s)" % path, "path": path}
    m = DOCKER.search(path)
    if m:
        return {"type": "docker", "label": "docker container %s" % m.group(1)[:12], "container": m.group(1)[:12],
                "path": path}
    last = path.rstrip("/").split("/")[-1]
    m = SERVICE.search(last)
    if m:
        return {"type": "service", "label": "systemd service %s" % m.group(1), "service": m.group(1), "path": path}
    m = SCOPE.search(last)
    if m:
        what = "user session" if last.startswith("session-") else "systemd scope"
        return {"type": "scope", "label": "%s %s" % (what, m.group(1)), "path": path}
    if last.endswith(".slice"):
        return {"type": "slice", "label": "systemd slice %s" % last, "path": path}
    return {"type": "other", "label": "cgroup %s" % path, "path": path}


# ------------------------------------------------------------------ kernel log parser

def new_event(t, when, host):
    return {"t": t, "when": when, "host": host, "source": "kernel", "invoker": "", "gfp": "", "order": None,
            "invoker_adj": None, "kind": "", "constraint": "", "memcg_usage": None, "memcg_limit": None,
            "failcnt": None, "oom_memcg": "", "task_memcg": "", "stats_kb": {}, "meminfo": {}, "free_swap": None,
            "total_swap": None, "ram_pages": None, "huge_kb": 0, "huge_free_kb": 0, "tasks": [], "victim": None,
            "reaped": False, "detail": ""}


def parse_log(lines):
    events, allocs, panics, units, recognised = [], [], [], [], 0
    cur = None
    mode = ""
    task_cols = []
    last_t, last_when, last_host = None, "", ""
    old_kind = ""
    for raw in lines:
        sp = split_prefix(raw)
        if sp:
            recognised += 1
            text, tkind, ttext, host, tag = sp
            last_t, last_when = parse_time(tkind, ttext)
            last_host = host
        else:
            text, tag, host = raw, "kernel", last_host
        t, when = last_t, last_when
        s = text.strip()
        if not s:
            continue
        tagb = tag.split("[")[0]
        if tagb == "systemd-oomd" or tagb.startswith("systemd-oomd"):
            m = OOMD_KILL.match(s)
            if m:
                ev = new_event(t, when, host)
                ev.update(source="systemd-oomd", kind="oomd", oom_memcg=m.group(1), task_memcg=m.group(1),
                          detail=m.group(2))
                ev["victim"] = {"pid": None, "name": m.group(1).rstrip("/").split("/")[-1], "anon": None,
                                "file": None, "shmem": None, "total_vm": None, "uid": None, "adj": None}
                events.append(ev)
            continue
        if tagb == "earlyoom" or tagb == "nohang":
            m = EARLY_KILL.match(s)
            if m:
                ev = new_event(t, when, host)
                ev.update(source=tagb, kind="earlyoom", detail="%s, score %s" % (m.group(1), m.group(5)))
                ev["victim"] = {"pid": int(m.group(2)), "name": m.group(4), "anon": int(m.group(6)) * 1024,
                                "file": None, "shmem": None, "total_vm": None, "uid": int(m.group(3)), "adj": None}
                events.append(ev)
            continue
        if tagb == "systemd" or tagb.startswith("systemd"):
            m = SYSTEMD_OOM.match(s)
            if m and m.group(1) not in units:
                units.append(m.group(1))
            continue
        if tag not in ("kernel", "") and sp:
            continue
        m = INVOKED.match(s)
        if m:
            cur = new_event(t, when, host)
            cur.update(invoker=m.group(1), gfp=m.group(3) or m.group(2), order=int(m.group(4)),
                       invoker_adj=int(m.group(5)))
            events.append(cur)
            mode = ""
            continue
        m = ALLOC_FAIL.match(s)
        if m:
            allocs.append({"t": t, "when": when, "host": host, "comm": m.group(1), "order": int(m.group(2)),
                           "gfp": m.group(4) or m.group(3)})
            continue
        m = PANIC.search(s)
        if m:
            panics.append({"when": when, "host": host, "text": m.group(1)})
            continue
        if NO_KILLABLE.search(s):
            panics.append({"when": when, "host": host, "text": s})
            continue
        m = REAPED.match(s)
        if m:
            for ev in reversed(events):
                if ev["victim"] and ev["victim"]["pid"] == int(m.group(1)):
                    ev["reaped"] = True
                    break
            continue
        m = KILL_OLD.match(s)
        if m:
            old_kind = m.group(1)
            if cur is None or cur["victim"]:
                cur = new_event(t, when, host)
                events.append(cur)
            cur["score"] = int(m.group(4))
            continue
        m = KILLED.match(s)
        if m:
            if cur is None or cur["victim"]:
                cur = new_event(t, when, host)
                events.append(cur)
            prefix = m.group(1) or old_kind
            old_kind = ""
            if prefix.startswith("Memory cgroup"):
                cur["kind"] = "memcg"
            elif prefix and not cur["kind"]:
                cur["kind"] = "global"
            cur["victim"] = {"pid": int(m.group(2)), "name": m.group(3), "total_vm": int(m.group(4)),
                             "anon": int(m.group(5)), "file": int(m.group(6)),
                             "shmem": int(m.group(7)) if m.group(7) else 0,
                             "uid": int(m.group(8)) if m.group(8) else None,
                             "adj": int(m.group(10)) if m.group(10) else None}
            mode = ""
            continue
        if cur is None:
            continue
        m = OOMKILL.match(s)
        if m:
            kv = {}
            for part in m.group(1).split(","):
                k, _, v = part.partition("=")
                kv[k.strip()] = v.strip()
            cur["constraint"] = kv.get("constraint", "")
            cur["oom_memcg"] = kv.get("oom_memcg", cur["oom_memcg"])
            cur["task_memcg"] = kv.get("task_memcg", cur["task_memcg"])
            c = cur["constraint"]
            cur["kind"] = {"CONSTRAINT_MEMCG": "memcg", "CONSTRAINT_NONE": "global", "CONSTRAINT_CPUSET": "cpuset",
                           "CONSTRAINT_MEMORY_POLICY": "mempolicy"}.get(c, cur["kind"])
            mode = ""
            continue
        m = TASK_IN.match(s)
        if m:
            cur["task_memcg"], cur["oom_memcg"] = m.group(1), m.group(2)
            cur["kind"] = cur["kind"] or "memcg"
            continue
        m = MEMCG_USAGE.match(s)
        if m:
            cur["memcg_usage"], cur["memcg_limit"], cur["failcnt"] = (int(m.group(1)), int(m.group(2)),
                                                                      int(m.group(3)))
            continue
        if SWAP_USAGE.match(s):
            continue
        m = STATS_FOR.match(s)
        if m:
            if not cur["oom_memcg"]:
                cur["oom_memcg"] = m.group(1)
            for k, v in V1_PAIR.findall(m.group(2)):
                cur["stats_kb"][k] = int(v)
            mode = "stats"
            continue
        if mode == "stats":
            m = STAT_LINE.match(s)
            if m:
                cur["stats_kb"][m.group(1)] = int(m.group(2)) // 1024
                continue
            mode = ""
        if s.startswith("Mem-Info:"):
            mode = "meminfo"
            continue
        if mode == "meminfo":
            if s.startswith(("Node ", "lowmem_reserve", "Tasks state")) or TASK_HDR.match(s):
                mode = ""
            else:
                for k, v in MEMINFO_PAIR.findall(s):
                    if k in MEMINFO_KEYS:
                        cur["meminfo"][k] = int(v)
                continue
        m = HUGE.search(s)
        if m:
            cur["huge_kb"] += int(m.group(1)) * int(m.group(3))
            cur["huge_free_kb"] += int(m.group(2)) * int(m.group(3))
            continue
        m = SWAP_LINE.match(s)
        if m:
            cur["free_swap" if m.group(1) == "Free" else "total_swap"] = int(m.group(2))
            continue
        m = PAGES_RAM.match(s)
        if m:
            cur["ram_pages"] = int(m.group(1))
            continue
        m = TASK_HDR.match(s)
        if m:
            task_cols = m.group(1).split()
            mode = "tasks"
            continue
        if mode == "tasks":
            m = TASK_ROW.match(s)
            if m and task_cols:
                vals = m.group(2).split(None, len(task_cols) - 1)
                if len(vals) == len(task_cols):
                    row = dict(zip(task_cols, vals))
                    try:
                        cur["tasks"].append({"pid": int(m.group(1)), "name": row["name"],
                                             "rss_kb": int(row["rss"]) * PAGE_KB,
                                             "swap_kb": int(row.get("swapents", 0)) * PAGE_KB,
                                             "adj": int(row.get("oom_score_adj", 0)),
                                             "uid": int(row.get("uid", 0))})
                    except (KeyError, ValueError):
                        pass
                continue
            mode = ""
    for ev in events:
        if not ev["kind"]:
            ev["kind"] = "memcg" if ev["memcg_limit"] is not None else "global"
    return events, allocs, panics, units, recognised


# ------------------------------------------------------------------ kubectl describe pod

def parse_describe(lines):
    """Containers from `kubectl describe pod` output with OOMKilled or exit code 137."""
    if not any(l.startswith("Containers:") for l in lines) or not any("Restart Count:" in l for l in lines):
        return [], False
    pods, pod, cont, section = [], None, None, ""
    for line in lines:
        if not line.strip():
            continue
        ind = len(line) - len(line.lstrip(" "))
        s = line.strip()
        if ind == 0:
            k, _, v = s.partition(":")
            v = v.strip()
            if k == "Name":
                pod = {"pod": v, "namespace": "", "qos": "", "containers": []}
                pods.append(pod)
            elif pod is not None and k == "Namespace":
                pod["namespace"] = v
            elif pod is not None and k == "QoS Class":
                pod["qos"] = v
            section = k if k in ("Containers", "Init Containers") else ""
            cont = None
            continue
        if pod is None or section not in ("Containers", "Init Containers"):
            continue
        if ind == 2 and s.endswith(":"):
            cont = {"name": s[:-1], "state": "", "state_reason": "", "last_reason": "", "exit_code": None,
                    "restarts": 0, "limit_kb": None, "request_kb": None, "xmx_kb": None, "node_heap_kb": None,
                    "started": "", "finished": "", "image": "", "_sub": ""}
            pod["containers"].append(cont)
            continue
        if cont is None:
            continue
        k, _, v = s.partition(":")
        v = v.strip()
        if ind == 4:
            cont["_sub"] = k
            if k == "State":
                cont["state"] = v
            elif k == "Last State":
                cont["last_state"] = v
            elif k == "Restart Count":
                cont["restarts"] = int(v) if v.isdigit() else 0
            elif k == "Image":
                cont["image"] = v
        else:
            sub = cont["_sub"]
            if k == "Reason" and sub == "State":
                cont["state_reason"] = v
            elif k == "Reason" and sub == "Last State":
                cont["last_reason"] = v
            elif k == "Exit Code" and sub in ("State", "Last State") and v.lstrip("-").isdigit():
                if sub == "Last State" or cont["exit_code"] is None:
                    cont["exit_code"] = int(v)
            elif k in ("Started", "Finished") and sub == "Last State":
                cont[k.lower()] = v
            elif k == "memory" and sub == "Limits":
                cont["limit_kb"] = quantity_kb(v)
            elif k == "memory" and sub == "Requests":
                cont["request_kb"] = quantity_kb(v)
            if sub == "Environment":
                x = re.search(r"-Xmx(\d+)([kKmMgG])\b", v)
                if x:
                    cont["xmx_kb"] = int(x.group(1)) * {"k": 1, "m": 1024, "g": 1024 * 1024}[x.group(2).lower()]
                n = re.search(r"--max-old-space-size=(\d+)", v)
                if n:
                    cont["node_heap_kb"] = int(n.group(1)) * 1024
    out = []
    for p in pods:
        for c in p["containers"]:
            c.pop("_sub", None)
            oom = "OOMKilled" in (c["state_reason"], c["last_reason"])
            if oom or c["exit_code"] == 137:
                c.update(pod=p["pod"], namespace=p["namespace"], qos=p["qos"], oomkilled=oom)
                out.append(c)
    return out, True


# ------------------------------------------------------------------ analysis

def pool_key(name):
    for k in sorted(POOLS, key=len, reverse=True):
        if name == k or (name.startswith(k) and re.match(r"^[\d.:-]*$", name[len(k):])):
            return k
    return ""


def runtime_advice(name):
    for rx, text in RUNTIME:
        if rx.search(name or ""):
            return text
    return ""


def victim_rss(v):
    if not v:
        return None
    if v.get("anon") is None:
        return None
    return (v.get("anon") or 0) + (v.get("file") or 0) + (v.get("shmem") or 0)


def limit_fix(unit, limit_kb):
    t = unit["type"]
    lim = fmt_kb(limit_kb) if limit_kb else "the limit"
    if t == "k8s":
        return ("Kubernetes: raise resources.limits.memory for this container above its real peak, or lower "
                "the app's memory use; the pod restarts with reason OOMKilled (exit code 137). Find the pod with "
                "kubectl get pods -A -o custom-columns=NS:.metadata.namespace,NAME:.metadata.name,"
                "UID:.metadata.uid | grep %s." % unit.get("pod_uid", "")[:8])
    if t == "docker":
        return ("Docker: raise the container limit (docker run --memory, or mem_limit / deploy.resources.limits."
                "memory in compose; now %s) or lower the app's use. docker ps --no-trunc | grep %s finds it, and "
                "docker inspect shows State.OOMKilled=true." % (lim, unit.get("container", "")))
    if t == "service":
        return ("systemd: the unit's MemoryMax= (now %s) was hit. Raise it with systemctl edit %s, or set "
                "MemoryHigh= a little lower so the kernel reclaims and slows the service before it kills it."
                % (lim, unit.get("service", "")))
    return "Raise the cgroup's memory limit (now %s) or lower the use of the processes in it." % lim


def analyse(events, allocs, panics, units, k8s):
    findings = []
    kills = [e for e in events if e["victim"]]
    # --- container / service limits
    by_memcg = OrderedDict()
    for e in kills:
        if e["kind"] == "memcg":
            unit = cgroup_unit(e["oom_memcg"] or e["task_memcg"])
            e["unit"] = unit
            by_memcg.setdefault(unit["label"] or "(unknown cgroup)", []).append(e)
        elif e["kind"] in ("oomd",):
            e["unit"] = cgroup_unit(e["oom_memcg"])
        else:
            e["unit"] = cgroup_unit(e["task_memcg"])
    for label, evs in by_memcg.items():
        e = evs[-1]
        names = Counter(x["victim"]["name"] for x in evs)
        lim = e["memcg_limit"]
        st = e["stats_kb"]
        detail = ["%d kill%s inside %s, which has a memory limit of %s%s." % (
            len(evs), "" if len(evs) == 1 else "s", label, fmt_kb(lim),
            " (usage was at the limit, failcnt %d)" % e["failcnt"] if e["failcnt"] else "")]
        detail.append("Killed: %s." % ", ".join("%s x%d" % (n, c) if c > 1 else n for n, c in names.most_common()))
        if st:
            anon = st.get("anon", st.get("rss"))
            parts = []
            if anon is not None:
                parts.append("anon %s" % fmt_kb(anon))
            if st.get("file", st.get("cache")):
                parts.append("page cache %s" % fmt_kb(st.get("file", st.get("cache"))))
            if st.get("shmem"):
                parts.append("shmem/tmpfs %s" % fmt_kb(st["shmem"]))
            if st.get("kernel") or st.get("slab"):
                parts.append("kernel %s" % fmt_kb(st.get("kernel") or st.get("slab")))
            if parts:
                detail.append("Inside the limit: %s." % ", ".join(parts))
            if lim and st.get("shmem", 0) > 0.25 * lim:
                detail.append("Shared memory (tmpfs such as /dev/shm or an emptyDir with medium: Memory) counts "
                              "against the limit and is not freed by killing processes.")
        fixes = [limit_fix(e["unit"], lim)]
        adv = runtime_advice(names.most_common(1)[0][0])
        if adv:
            fixes.append(adv)
        findings.append({"kind": "memcg_limit", "severity": "error", "count": len(evs),
                         "title": "Memory limit (%s) of %s was hit" % (fmt_kb(lim), label),
                         "detail": " ".join(detail), "fix": fixes, "events": [events.index(x) for x in evs]})
    # --- whole machine
    glob = [e for e in kills if e["kind"] in ("global", "cpuset", "mempolicy")]
    for e in glob:
        e["consumers"] = consumers(e)
        e["breakdown"] = breakdown(e)
    if glob:
        e = max(glob, key=lambda x: len(x["tasks"]))
        ram = (e["ram_pages"] or 0) * PAGE_KB
        top = e.get("consumers") or []
        detail = ["%d kill%s because the whole machine%s ran out of memory." % (
            len(glob), "" if len(glob) == 1 else "s", " (%s RAM)" % fmt_kb(ram) if ram else "")]
        if top:
            detail.append("Biggest users at the time: %s." % ", ".join(
                "%s%s %s" % (c["name"], " x%d" % c["count"] if c["count"] > 1 else "", fmt_kb(c["rss_kb"]))
                for c in top[:4]))
        if e["total_swap"] == 0:
            detail.append("There is no swap.")
        elif e["total_swap"] and e["free_swap"] is not None and e["free_swap"] < 0.02 * e["total_swap"]:
            detail.append("Swap (%s) was full as well." % fmt_kb(e["total_swap"]))
        fixes = []
        bd = e.get("breakdown") or {}
        outside = bd.get("slab_unreclaimable", 0) + bd.get("shmem", 0) + e["huge_kb"]
        if ram and outside > 0.3 * ram:
            detail.append("Only %s was in process memory; %s was outside processes (kernel slab, shared memory "
                          "or tmpfs, huge pages)." % (fmt_kb(bd.get("anon", 0)), fmt_kb(outside)))
            fixes.append("Start with the memory outside processes (the findings below): killing processes cannot "
                         "free it.")
        if top:
            c = top[0]
            fixes.append("Cap the biggest user so it cannot take the machine down: MemoryMax= for its systemd "
                         "service, or a container memory limit. Then the kernel kills inside that limit instead "
                         "of picking from the whole machine.")
            if not (pool_key(c["name"]) and c["count"] >= 4):
                adv = runtime_advice(c["name"])
                if adv:
                    fixes.append(adv)
        fixes.append("Add RAM, or swap / zram as a buffer for short peaks (swap does not fix a leak).")
        findings.append({"kind": "global_oom", "severity": "error", "count": len(glob),
                         "title": "The machine%s ran out of memory%s" % (
                             " (%s RAM)" % fmt_kb(ram) if ram else "",
                             "; biggest user %s%s with %s" % (top[0]["name"], " x%d" % top[0]["count"] if
                                                              top[0]["count"] > 1 else "", fmt_kb(top[0]["rss_kb"]))
                             if top else ""), "detail": " ".join(detail), "fix": fixes,
                         "events": [events.index(x) for x in glob]})
        if ram:
            if bd.get("slab_unreclaimable", 0) > 0.2 * ram:
                findings.append({"kind": "slab", "severity": "warning", "count": 1,
                                 "title": "Kernel memory (unreclaimable slab) is %s, %d%% of RAM" % (
                                     fmt_kb(bd["slab_unreclaimable"]), 100 * bd["slab_unreclaimable"] / ram),
                                 "detail": "This memory belongs to the kernel, not to any process, so killing "
                                           "processes does not free it. Usually a kernel or driver leak, or "
                                           "millions of sockets, dentries or inodes.",
                                 "fix": ["Run sudo slabtop -o -s c | head -20 and watch which cache grows; check "
                                         "/proc/meminfo SUnreclaim over time. A growing kmalloc-* cache points at "
                                         "a driver or kernel bug: update the kernel or the module."],
                                 "events": [events.index(e)]})
            if bd.get("shmem", 0) > 0.2 * ram:
                findings.append({"kind": "shmem", "severity": "warning", "count": 1,
                                 "title": "Shared memory and tmpfs hold %s, %d%% of RAM" % (
                                     fmt_kb(bd["shmem"]), 100 * bd["shmem"] / ram),
                                 "detail": "Files in tmpfs (/dev/shm, /run, /tmp when it is tmpfs) and shared "
                                           "memory segments stay in RAM until deleted; killing a process does not "
                                           "free them. A database's shared buffers (PostgreSQL shared_buffers) "
                                           "also count here.",
                                 "fix": ["Check df -h -t tmpfs and ipcs -m; delete old files there, give tmpfs "
                                         "mounts a size= limit, or move big temporary files to disk."],
                                 "events": [events.index(e)]})
            if e["huge_kb"] > 0.1 * ram:
                findings.append({"kind": "hugepages", "severity": "warning", "count": 1,
                                 "title": "%s is reserved for huge pages (%s of it unused)" % (
                                     fmt_kb(e["huge_kb"]), fmt_kb(e["huge_free_kb"])),
                                 "detail": "Memory reserved with vm.nr_hugepages is not available to normal "
                                           "processes, even when nothing uses the huge pages.",
                                 "fix": ["Lower vm.nr_hugepages (sysctl and /etc/sysctl.d) to what the database "
                                         "or VM actually maps; check HugePages_Free in /proc/meminfo."],
                                 "events": [events.index(e)]})
        # many processes of one program
        for c in top[:3]:
            if c["count"] >= 8 and ram and c["rss_kb"] > 0.3 * ram:
                avg = c["rss_kb"] / c["count"]
                tip = POOLS.get(pool_key(c["name"]), "Lower the number of %s processes or their size." % c["name"])
                findings.append({"kind": "process_pool", "severity": "warning", "count": c["count"],
                                 "title": "%d %s processes use %s together (%d%% of RAM)" % (
                                     c["count"], c["name"], fmt_kb(c["rss_kb"]), 100 * c["rss_kb"] / ram),
                                 "detail": "No single process is the problem: the pool is too big for the "
                                           "machine. Average %s per process." % fmt_kb(avg),
                                 "fix": [tip.format(avg=fmt_kb(avg))], "events": [events.index(e)]})
    # --- victim choice
    for e in kills:
        v = e["victim"]
        if e["source"] != "kernel" or not e["tasks"]:
            continue
        big = max(e["tasks"], key=lambda x: x["rss_kb"])
        vr = victim_rss(v) or 0
        vadj = v["adj"] if v["adj"] is not None else next((t["adj"] for t in e["tasks"] if t["pid"] == v["pid"]), 0)
        if big["pid"] != v["pid"] and big["rss_kb"] > 1.2 * vr and big["adj"] < vadj:
            findings.append({"kind": "victim_choice", "severity": "info", "count": 1,
                             "title": "%s was killed although %s used more memory" % (v["name"], big["name"]),
                             "detail": "%s (pid %d) used %s but has oom_score_adj %d; %s used %s with oom_score_adj "
                                       "%d. A lower oom_score_adj protects a process, so the kernel picked a "
                                       "smaller one." % (big["name"], big["pid"], fmt_kb(big["rss_kb"]),
                                                         big["adj"], v["name"], fmt_kb(vr), vadj),
                             "fix": ["Check whether %s really needs that protection (OOMScoreAdjust= in its unit, "
                                     "or a Kubernetes Guaranteed pod). If it is the one growing, cap it with a "
                                     "memory limit instead." % big["name"]], "events": [events.index(e)]})
            break
    # --- important processes killed
    hit = Counter()
    for e in kills:
        n = e["victim"]["name"]
        if n in IMPORTANT and e["kind"] != "memcg":
            hit[n] += 1
    for n, cnt in hit.items():
        findings.append({"kind": "important_victim", "severity": "warning", "count": cnt,
                         "title": "%s was killed (%s)" % (n, IMPORTANT[n]),
                         "detail": "The kernel kills the process with the highest score, which is mostly its size. "
                                   "A big database is often the biggest process, even when something else caused "
                                   "the shortage.",
                         "fix": ["Protect it: OOMScoreAdjust=-500 in systemctl edit <its service>, and keep its "
                                 "own cache sizes (buffer pool, shared_buffers) within what the machine can spare.",
                                 "Put a memory limit on the processes that actually grow (see the biggest users "
                                 "above), so they are killed first."],
                         "events": [i for i, e in enumerate(events) if e["victim"] and e["victim"]["name"] == n]})
    # --- repeated kills
    reps = OrderedDict()
    for e in kills:
        key = (e["victim"]["name"], (e.get("unit") or {}).get("label", ""))
        reps.setdefault(key, []).append(e)
    for (name, label), evs in reps.items():
        if len(evs) < 2:
            continue
        ts = [x["t"] for x in evs if x["t"] is not None]
        gaps = sorted(b - a for a, b in zip(ts, ts[1:]) if b >= a)
        every = " about every %s" % fmt_dur(gaps[len(gaps) // 2]) if gaps else ""
        findings.append({"kind": "repeat", "severity": "warning", "count": len(evs),
                         "title": "%s was killed %d times%s" % (name, len(evs), every),
                         "detail": "It is restarted (systemd Restart=, Docker restart policy or Kubernetes) and "
                                   "grows back to the same size. Memory that rises steadily between kills is a "
                                   "leak; a sudden jump is one large request or job.",
                         "fix": ["Graph its memory between restarts (kubectl top pod, docker stats, or "
                                 "systemctl status <unit> for Memory:). Steady growth: find the leak. Flat then "
                                 "spike: find the request or job that runs at the time of the kills."],
                         "events": [events.index(x) for x in evs]})
    # --- fragmentation and allocation failures
    frag = [e for e in kills if e["order"] is not None and e["order"] >= 3]
    for e in frag:
        free = (e["meminfo"].get("free") or 0) * PAGE_KB
        ram = (e["ram_pages"] or 0) * PAGE_KB
        if not ram or free > 0.05 * ram:
            findings.append({"kind": "fragmentation", "severity": "warning", "count": 1,
                             "title": "OOM for a large contiguous block (order %d = %s) with %s free" % (
                                 e["order"], fmt_kb(PAGE_KB * 2 ** e["order"]), fmt_kb(free)),
                             "detail": "Free memory was split into small pieces, so a request for physically "
                                       "contiguous pages failed. This is fragmentation, not lack of memory.",
                             "fix": ["Raise vm.min_free_kbytes, and check cat /proc/buddyinfo for few free "
                                     "high-order blocks; echo 1 > /proc/sys/vm/compact_memory compacts now. Drivers "
                                     "or jumbo-frame network buffers are a common source of such requests."],
                             "events": [events.index(e)]})
            break
    if allocs:
        orders = Counter(a["order"] for a in allocs)
        comms = Counter(a["comm"] for a in allocs)
        findings.append({"kind": "alloc_failure", "severity": "warning", "count": len(allocs),
                         "title": "%d page allocation failure%s (order %s)" % (
                             len(allocs), "" if len(allocs) == 1 else "s",
                             ", ".join(str(o) for o, _ in sorted(orders.items()))),
                         "detail": "The kernel could not allocate memory for %s without killing anything. Order "
                                   "3 and above means a large contiguous block: usually fragmentation." % ", ".join(
                                       c for c, _ in comms.most_common(3)),
                         "fix": ["Check /proc/buddyinfo and raise vm.min_free_kbytes if high orders are empty; "
                                 "order 0 failures mean memory really ran out."], "events": []})
    # --- user-space killers
    for src in ("systemd-oomd", "earlyoom", "nohang"):
        evs = [e for e in kills if e["source"] == src]
        if not evs:
            continue
        if src == "systemd-oomd":
            fix = ["systemd-oomd acts on memory pressure (PSI) or swap use before the kernel would. To make it "
                   "less eager for a slice, set ManagedOOMMemoryPressureLimit= higher in systemctl edit "
                   "<slice>, or ManagedOOMMemoryPressure=auto to stop it acting there."]
            what = "systemd-oomd killed %d cgroup%s" % (len(evs), "" if len(evs) == 1 else "s")
        else:
            fix = ["%s kills when free RAM and swap fall below its thresholds (-m and -s). Raise RAM or swap, "
                   "or use --avoid / --prefer to steer which process it picks." % src]
            what = "%s killed %d process%s" % (src, len(evs), "" if len(evs) == 1 else "es")
        findings.append({"kind": "userspace_killer", "severity": "warning", "count": len(evs), "title": what,
                         "detail": "These kills come from a user-space daemon, not the kernel OOM killer: %s." %
                                   "; ".join("%s (%s)" % (e["victim"]["name"], e["detail"]) for e in evs[:3]),
                         "fix": fix, "events": [events.index(e) for e in evs]})
    # --- panics
    for p in panics:
        findings.append({"kind": "panic", "severity": "error", "count": 1, "title": "Kernel: %s" % p["text"][:120],
                         "detail": "The kernel had no process it could kill, or vm.panic_on_oom is set, so the "
                                   "machine stopped or rebooted.",
                         "fix": ["Check sysctl vm.panic_on_oom (0 = kill a process instead of panicking) and "
                                 "whether every process has oom_score_adj -1000."], "events": []})
    # --- kubectl describe
    for c in k8s:
        lim = c["limit_kb"]
        detail = ["Pod %s%s, container %s: %s, exit code %s, %d restart%s, memory limit %s%s." % (
            c["pod"], " in namespace " + c["namespace"] if c["namespace"] else "", c["name"],
            "OOMKilled" if c["oomkilled"] else "killed by SIGKILL", c["exit_code"], c["restarts"],
            "" if c["restarts"] == 1 else "s", fmt_kb(lim) if lim else "not set",
            ", request %s" % fmt_kb(c["request_kb"]) if c["request_kb"] else "")]
        fixes = []
        if not c["oomkilled"]:
            detail.append("Exit code 137 without OOMKilled means something else sent SIGKILL: a failed liveness "
                          "probe, a node eviction, or the kernel OOM killer acting for the whole node.")
            fixes.append("Check kubectl get events --field-selector involvedObject.name=%s and the node's "
                         "kernel log (journalctl -k | grep -i oom) for that time." % c["pod"])
        if lim and c["xmx_kb"] and c["xmx_kb"] >= 0.75 * lim:
            detail.append("The JVM heap alone (-Xmx %s) is %d%% of the limit, so heap plus metaspace, threads and "
                          "buffers cannot fit." % (fmt_kb(c["xmx_kb"]), 100 * c["xmx_kb"] / lim))
            fixes.append("Set -Xmx to about 70%% of the limit (%s) or replace it with -XX:MaxRAMPercentage=70." %
                         fmt_kb(0.7 * lim))
        if lim and c["node_heap_kb"] and c["node_heap_kb"] >= 0.85 * lim:
            detail.append("--max-old-space-size (%s) is %d%% of the limit." % (
                fmt_kb(c["node_heap_kb"]), 100 * c["node_heap_kb"] / lim))
            fixes.append("Set --max-old-space-size to about 75%% of the limit (%d)." % (0.75 * lim / 1024))
        if c["oomkilled"]:
            if not lim:
                fixes.append("The container has no memory limit, so it was killed for the node's sake: set "
                             "resources.requests.memory and limits.memory to its real peak.")
            else:
                fixes.append("Raise resources.limits.memory above the real peak (kubectl top pod %s --containers "
                             "while it runs), or lower the app's memory use." % c["pod"])
        if c["qos"] and c["qos"] != "Guaranteed" and c["oomkilled"]:
            fixes.append("QoS class is %s: under node memory pressure, BestEffort and Burstable pods are killed "
                         "first. Requests equal to limits make it Guaranteed." % c["qos"])
        findings.append({"kind": "k8s_oomkilled" if c["oomkilled"] else "k8s_sigkill",
                         "severity": "error" if c["oomkilled"] else "warning", "count": max(1, c["restarts"]),
                         "title": "Kubernetes container %s/%s %s" % (
                             c["pod"], c["name"], "OOMKilled" if c["oomkilled"] else "exited with code 137"),
                         "detail": " ".join(detail), "fix": fixes, "events": []})
    if units:
        for f in findings:
            if f["kind"] in ("global_oom", "important_victim"):
                f["detail"] += " systemd recorded OOM kills in: %s." % ", ".join(units[:5])
                break
    order = {"error": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: (order[f["severity"]], -f["count"]))
    return findings


def consumers(e):
    agg = OrderedDict()
    for t in e["tasks"]:
        a = agg.setdefault(t["name"], {"name": t["name"], "count": 0, "rss_kb": 0, "swap_kb": 0})
        a["count"] += 1
        a["rss_kb"] += t["rss_kb"]
        a["swap_kb"] += t["swap_kb"]
    return sorted(agg.values(), key=lambda a: -a["rss_kb"])


def breakdown(e):
    mi = e["meminfo"]
    if not mi:
        return {}
    kb = lambda *ks: sum(mi.get(k, 0) for k in ks) * PAGE_KB  # noqa: E731
    out = OrderedDict()
    out["anon"] = kb("active_anon", "inactive_anon")
    out["file_cache"] = kb("active_file", "inactive_file")
    out["shmem"] = kb("shmem")
    out["slab_reclaimable"] = kb("slab_reclaimable")
    out["slab_unreclaimable"] = kb("slab_unreclaimable")
    out["pagetables"] = kb("pagetables")
    out["free"] = kb("free")
    out["processes_rss"] = sum(t["rss_kb"] for t in e["tasks"])
    return out


def verdict(events, findings, k8s, nlines=0):
    kills = [e for e in events if e["victim"]]
    if not kills and not k8s:
        if findings:
            return "No process was killed. %s." % findings[0]["title"]
        return "No OOM kills found%s." % (" in %d lines" % nlines if nlines else "")
    parts = []
    memcg = [e for e in kills if e["kind"] == "memcg"]
    glob = [e for e in kills if e["kind"] in ("global", "cpuset", "mempolicy")]
    user = [e for e in kills if e["source"] != "kernel"]
    if memcg:
        parts.append("%d inside a container or service memory limit" % len(memcg))
    if glob:
        parts.append("%d because the whole machine ran out" % len(glob))
    if user:
        parts.append("%d by a user-space OOM daemon" % len(user))
    s = ""
    if kills:
        s = "%d OOM kill%s: %s. " % (len(kills), "" if len(kills) == 1 else "s", ", ".join(parts))
    if k8s:
        s += "%d Kubernetes container%s killed with exit code 137. " % (len(k8s), "" if len(k8s) == 1 else "s")
    if findings:
        s += "Main finding: %s." % findings[0]["title"]
    return s.strip()


# ------------------------------------------------------------------ output

def victim_text(e):
    v = e["victim"]
    r = victim_rss(v)
    return "%s%s" % (v["name"], " (pid %d)" % v["pid"] if v.get("pid") else ""), fmt_kb(r) if r else "-"


def to_markdown(res):
    out = ["# Linux OOM kill report", "", "**Verdict:** %s" % res["verdict"], ""]
    evs = [e for e in res["events"] if e["victim"]]
    hosts = sorted(set(e["host"] for e in evs if e["host"]))
    if evs:
        out += ["| # | When | Type | Killed | Its memory | Limit / RAM | Cgroup | Triggered by |",
                "|---|---|---|---|---|---|---|---|"]
        for i, e in enumerate(evs, 1):
            name, rss = victim_text(e)
            lim = fmt_kb(e["memcg_limit"]) if e["kind"] == "memcg" else (
                fmt_kb(e["ram_pages"] * PAGE_KB) + " RAM" if e["ram_pages"] else "-")
            typ = {"memcg": "limit", "global": "machine", "cpuset": "cpuset", "mempolicy": "NUMA policy",
                   "oomd": "systemd-oomd", "earlyoom": e["source"]}.get(e["kind"], e["kind"])
            when = (e["when"] or "-") + (" " + e["host"] if len(hosts) > 1 else "")
            unit = (e.get("unit") or {}).get("label", "") or "-"
            trig = "%s (order %d)" % (e["invoker"], e["order"]) if e["invoker"] else "-"
            out.append("| %d | %s | %s | %s | %s | %s | %s | %s |" % (i, when, typ, name, rss, lim, unit, trig))
        out.append("")
    if res["findings"]:
        out += ["## Findings", ""]
        for i, f in enumerate(res["findings"], 1):
            out += ["### %d. [%s] %s" % (i, f["severity"], f["title"]), "", f["detail"], ""]
            if f["fix"]:
                out += ["**Fix:**", ""] + ["- %s" % x for x in f["fix"]] + [""]
    det = [e for e in evs if e.get("consumers") or e.get("breakdown")]
    if det:
        e = max(det, key=lambda x: len(x["tasks"]))
        out += ["## Memory at the largest whole-machine OOM (%s)" % (e["when"] or "?"), ""]
        bd = e.get("breakdown") or {}
        if bd:
            names = {"anon": "Process memory (anon)", "file_cache": "Page cache", "shmem": "Shared memory / tmpfs",
                     "slab_reclaimable": "Kernel slab (reclaimable)", "slab_unreclaimable": "Kernel slab "
                     "(unreclaimable)", "pagetables": "Page tables", "free": "Free",
                     "processes_rss": "Sum of process RSS (task list)"}
            out += ["| Memory | Size |", "|---|---:|"] + ["| %s | %s |" % (names[k], fmt_kb(v)) for k, v in
                                                            bd.items()]
            if e["huge_kb"]:
                out.append("| Huge pages reserved | %s |" % fmt_kb(e["huge_kb"]))
            if e["total_swap"] == 0:
                out.append("| Swap | none |")
            elif e["total_swap"] is not None:
                out.append("| Swap free / total | %s / %s |" % (fmt_kb(e["free_swap"]), fmt_kb(e["total_swap"])))
            out.append("")
        if e.get("consumers"):
            out += ["| Program | Processes | RSS | Swap |", "|---|---:|---:|---:|"]
            for c in e["consumers"][:8]:
                out.append("| %s | %d | %s | %s |" % (c["name"], c["count"], fmt_kb(c["rss_kb"]),
                                                     fmt_kb(c["swap_kb"])))
            out.append("")
    return "\n".join(out)


def strip_internal(e):
    return {k: v for k, v in e.items() if k not in ("t",)}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Explain Linux OOM kills from kernel logs.")
    ap.add_argument("files", nargs="+", help="dmesg, journalctl -k, syslog/messages/kern.log, kubectl describe pod")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    events, allocs, panics, units, k8s, recognised, nlines = [], [], [], [], [], 0, 0
    try:
        for path in args.files:
            lines = read_lines(path)
            nlines += len(lines)
            conts, is_desc = parse_describe(lines)
            if is_desc:
                k8s += conts
                recognised += 1
                continue
            ev, al, pa, un, rec = parse_log(lines)
            events += ev
            allocs += al
            panics += pa
            units += [u for u in un if u not in units]
            recognised += rec + len(ev)
    except InputError as e:
        print(str(e))
        return 2
    if not recognised:
        print("No kernel log lines found in %s. Expected dmesg, journalctl -k, /var/log/syslog, "
              "/var/log/messages or kubectl describe pod output." % ", ".join(
                  os.path.basename(p) for p in args.files))
        return 2
    events.sort(key=lambda e: (e["t"] is None, e["t"] or 0))
    findings = analyse(events, allocs, panics, units, k8s)
    res = {"verdict": verdict(events, findings, k8s, nlines), "lines": nlines,
           "kills": sum(1 for e in events if e["victim"]), "events": events, "findings": findings,
           "allocation_failures": allocs, "k8s_containers": k8s, "systemd_units": units}
    if args.json:
        res["events"] = [strip_internal(e) for e in events]
        print(json.dumps(res, indent=2))
    else:
        print(to_markdown(res))
    return 1 if res["kills"] or k8s or panics else 0


if __name__ == "__main__":
    sys.exit(main())
