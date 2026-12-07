#!/usr/bin/env python3
"""Diagnose a Redis server from saved command output, offline.

Pass any mix of files with the output of:
  redis-cli INFO all                         (memory, persistence, clients, errors, commands, replication)
  redis-cli --no-raw SLOWLOG GET 128         (or redis-cli --json SLOWLOG GET 128, or an interactive session)
  redis-cli --bigkeys   /   redis-cli --memkeys
  redis-cli CLIENT LIST
Each file's content is detected; one file may hold several outputs.

Usage:
  redis_doctor.py info.txt slowlog.txt bigkeys.txt clients.txt [--json]
Exit codes: 0 nothing to fix, 1 problems found, 2 nothing recognised.
"""
import argparse
import json
import os
import re
import sys
from collections import OrderedDict

MB = 1024 * 1024
GB = 1024 * MB

INFO_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_|.\-]*):(.*)$")
MARK = re.compile(r" *(\d+)[)~#] ")
CLIENT_LINE = re.compile(r"^id=\d+ addr=")
BIG_RE = re.compile(r"Biggest\s+(\w+)\s+found\s+(so far\s+)?(.+?)\s+(?:has|with)\s+(\d+)\s+(bytes|fields|members|items|"
                    r"entries|elements)", re.I)
TYPE_SUMMARY = re.compile(r"^(\d+)\s+(strings|lists|hashs|hashes|sets|zsets|streams)\s+with\s+(\d+)\s+(\w+)", re.I)

ERRORSTAT = OrderedDict([
    ("OOM", ("error", "Writes rejected: OOM command not allowed",
             "Redis refused writes because used memory is above maxmemory and the policy could not free any.",
             "Raise maxmemory, pick an eviction policy that can free memory (allkeys-lru for a cache), set TTLs, "
             "or remove big keys.")),
    ("MISCONF", ("error", "Writes rejected: MISCONF (snapshot failing)",
                 "The last RDB save failed and stop-writes-on-bgsave-error is on, so Redis refuses writes.",
                 "Read the Redis log for the BGSAVE error (disk full, permissions, fork failed), fix it, then run "
                 "BGSAVE. Turning stop-writes-on-bgsave-error off hides the problem.")),
    ("MASTERDOWN", ("error", "Replica refuses reads: MASTERDOWN",
                    "The link to the master is down and replica-serve-stale-data is no.",
                    "Restore the replication link (see the replication finding).")),
    ("CLUSTERDOWN", ("error", "Cluster is down (CLUSTERDOWN)",
                     "Some hash slots are not served, so the cluster rejects commands.",
                     "Run CLUSTER INFO and CLUSTER NODES; bring back or fail over the node that owns the missing "
                     "slots.")),
    ("READONLY", ("warning", "Writes sent to a replica (READONLY)",
                  "Clients wrote to a read-only replica. Usually after a failover the client still talks to the old "
                  "master, which is now a replica.",
                  "Connect through Sentinel or the cluster-aware client so writes follow the master; check the "
                  "client's address list.")),
    ("NOAUTH", ("warning", "Clients without authentication (NOAUTH)",
                "Clients sent commands before AUTH.", "Set the password in the client configuration or URL.")),
    ("WRONGPASS", ("warning", "Clients with a wrong password (WRONGPASS)",
                   "Authentication failed, often after a password rotation that missed one service.",
                   "Find the client (CLIENT LIST shows addr and name) and update its password.")),
    ("NOPERM", ("warning", "Commands denied by ACL (NOPERM)",
                "A user tried a command or key its ACL does not allow.",
                "Check ACL LOG for the user, command and key, then fix the ACL or the client.")),
    ("BUSY", ("warning", "A Lua script or function ran too long (BUSY)",
              "While a script runs, every other client waits; after busy-reply-threshold they get BUSY.",
              "Make the script do less per call (batch with SCAN), and stop a stuck one with SCRIPT KILL.")),
    ("WRONGTYPE", ("warning", "Commands on a key of the wrong type (WRONGTYPE)",
                   "A command expected one type (for example a hash) and the key holds another. Usually two "
                   "features use the same key name.", "Give each feature its own key prefix.")),
    ("CROSSSLOT", ("warning", "Multi-key commands across cluster slots (CROSSSLOT)",
                   "In a cluster, keys of one command must hash to the same slot.",
                   "Use hash tags, e.g. cart:{user42}:items and cart:{user42}:total.")),
    ("NOSCRIPT", ("info", "EVALSHA before the script was loaded (NOSCRIPT)",
                  "The script cache is empty after a restart or failover; clients usually retry with EVAL.",
                  "Fine if the client falls back to EVAL; otherwise load scripts on connect.")),
    ("LOADING", ("info", "Commands while the dataset was loading (LOADING)",
                 "Redis answers LOADING until the RDB or AOF is loaded after a restart.", "")),
    ("MOVED", ("info", "Cluster redirections (MOVED)",
               "Clients were sent to another node; a few after resharding are normal.",
               "Many of them mean the client is not cluster-aware or caches an old slot map.")),
    ("EXECABORT", ("info", "Transactions aborted (EXECABORT)",
                   "A command inside MULTI was invalid, so EXEC aborted the transaction.", "")),
])

SLOW_ADVICE = OrderedDict([
    ("KEYS", "KEYS walks every key and blocks the server meanwhile. Use SCAN with MATCH and COUNT."),
    ("FLUSHALL", "Without ASYNC this frees all memory in the main thread. Use FLUSHALL ASYNC."),
    ("FLUSHDB", "Without ASYNC this frees the database in the main thread. Use FLUSHDB ASYNC."),
    ("DEL", "Deleting a big key frees its memory in the main thread. Use UNLINK, which frees it in the background."),
    ("HGETALL", "Returns the whole hash. Read the fields you need (HMGET) or page with HSCAN; split huge hashes."),
    ("SMEMBERS", "Returns the whole set. Page with SSCAN, or check membership with SISMEMBER."),
    ("LRANGE", "A wide range on a long list is O(N). Page through it and cap the list with LTRIM."),
    ("ZRANGE", "A wide range on a big sorted set is O(N). Page with LIMIT or by score, and cap the set."),
    ("ZRANGEBYSCORE", "A wide score range returns many members. Add LIMIT and page."),
    ("ZREVRANGE", "A wide range on a big sorted set is O(N). Page and cap the set."),
    ("SINTER", "Set operations cost grows with the sets' sizes. Precompute, or keep the sets small."),
    ("SUNION", "Set operations cost grows with the sets' sizes. Precompute, or keep the sets small."),
    ("SDIFF", "Set operations cost grows with the sets' sizes. Precompute, or keep the sets small."),
    ("SINTERSTORE", "Set operations cost grows with the sets' sizes. Precompute, or keep the sets small."),
    ("SUNIONSTORE", "Set operations cost grows with the sets' sizes. Precompute, or keep the sets small."),
    ("ZUNIONSTORE", "Combining big sorted sets is expensive. Precompute or limit the inputs."),
    ("SORT", "SORT on a big collection is O(N log N) and blocks. Keep a sorted set instead."),
    ("EVAL", "A long Lua script blocks every other client while it runs. Do less per call."),
    ("EVALSHA", "A long Lua script blocks every other client while it runs. Do less per call."),
    ("FCALL", "A long function blocks every other client while it runs. Do less per call."),
    ("SAVE", "SAVE writes the snapshot in the main thread. Use BGSAVE."),
    ("MGET", "Many keys in one call. Split into batches of a few hundred."),
    ("MSET", "Many keys in one call. Split into batches of a few hundred."),
    ("UNLINK", "UNLINK of many keys at once still costs time per key. Batch it."),
    ("CLUSTER", "CLUSTER NODES/SLOTS on a big cluster is slow; clients should cache the slot map."),
    ("INFO", "INFO all or commandstats on a busy server takes time; poll it less often."),
])


def num(v, default=None):
    try:
        if v is None:
            return default
        f = float(str(v).strip().rstrip("%"))
        return int(f) if f.is_integer() else f
    except ValueError:
        return default


def kv_list(v):
    out = {}
    for part in v.split(","):
        if "=" in part:
            k, _, val = part.partition("=")
            out[k.strip()] = val.strip()
    return out


def human(n):
    n = float(n)
    for unit, size in (("GB", GB), ("MB", MB), ("KB", 1024)):
        if abs(n) >= size:
            return "%.1f %s" % (n / size, unit)
    return "%d B" % n


def dur(sec):
    sec = int(sec)
    if sec >= 86400:
        return "%dd %dh" % (sec // 86400, sec % 86400 // 3600)
    if sec >= 3600:
        return "%dh %dm" % (sec // 3600, sec % 3600 // 60)
    if sec >= 60:
        return "%dm" % (sec // 60)
    return "%ds" % sec


# ------------------------------------------------------------------ parsers

def parse_info(text):
    info = OrderedDict()
    sections = 0
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("# "):
            sections += 1
            continue
        m = INFO_LINE.match(line)
        if m:
            info[m.group(1)] = m.group(2).strip()
    if "redis_version" in info or "used_memory" in info or (sections and len(info) >= 5):
        return info
    return None


def unquote(s):
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] == '"':
        s = s[1:-1]
        s = re.sub(r'\\(.)', lambda m: {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}.get(m.group(1), m.group(1)), s)
    return s


def tty_value(v):
    v = v.strip()
    m = re.match(r"^\(integer\) (-?\d+)$", v)
    if m:
        return int(m.group(1))
    if v in ("(empty array)", "(empty list or set)"):
        return []
    if v == "(nil)":
        return None
    return unquote(v)


def parse_tty_tree(text):
    """Rebuild nested arrays from redis-cli's numbered output, using the column of each ')'."""
    root, stack = [], []
    for line in text.splitlines():
        pos, cols = 0, []
        while True:
            m = MARK.match(line, pos)
            if not m:
                break
            cols.append(m.end(1))
            pos = m.end()
        if not cols:
            continue
        col = cols[0]
        while stack and stack[-1][0] > col:
            stack.pop()
        if not stack:
            stack.append((col, root))
        elif stack[-1][0] < col:
            stack.append((col, stack[-1][1]))
        target = stack[-1][1]
        for c in cols[1:]:
            new = []
            target.append(new)
            stack.append((c, new))
            target = new
        target.append(tty_value(line[pos:]))
    return root


def slow_entry(e):
    if isinstance(e, list) and len(e) >= 4 and all(isinstance(x, int) for x in e[:3]) and isinstance(e[3], list):
        return {"id": e[0], "ts": e[1], "usec": e[2], "args": [str(a) for a in e[3]],
                "client": str(e[4]) if len(e) > 4 and e[4] is not None else "",
                "name": str(e[5]) if len(e) > 5 and e[5] is not None else ""}
    return None


def parse_slowlog(text):
    candidates = [text.strip()] + [ln.strip() for ln in text.splitlines() if ln.strip().startswith("[[")]
    for cand in candidates:
        if not re.match(r"^\[\s*\[", cand):
            continue
        try:
            data = json.loads(cand)
        except ValueError:
            continue
        out = [s for s in (slow_entry(e) for e in data) if s] if isinstance(data, list) else []
        if out:
            return out
    out = [s for s in (slow_entry(e) for e in parse_tty_tree(text)) if s]
    return out or None


def parse_bigkeys(text):
    final, sofar = OrderedDict(), OrderedDict()
    for line in text.splitlines():
        m = BIG_RE.search(line)
        if not m:
            continue
        key = m.group(3).strip()
        if len(key) >= 2 and key[0] == key[-1] == "'":
            key = key[1:-1]
        unit = m.group(5).lower()
        rec = {"type": m.group(1).lower(), "key": unquote(key), "size": int(m.group(4)),
               "unit": "bytes" if unit == "bytes" else "items"}
        target = sofar if m.group(2) else final
        cur = target.get(rec["type"])
        if cur is None or rec["size"] >= cur["size"]:
            target[rec["type"]] = rec
    if not (final or sofar):
        return None
    for t, rec in sofar.items():
        final.setdefault(t, rec)
    counts = OrderedDict()
    sampled = None
    for line in text.splitlines():
        m = TYPE_SUMMARY.match(line.strip())
        if m:
            counts[m.group(2).lower().replace("hashs", "hashes")] = int(m.group(1))
        m = re.match(r"^Sampled (\d+) keys", line.strip())
        if m:
            sampled = int(m.group(1))
    return {"biggest": list(final.values()), "counts": counts, "sampled": sampled,
            "memkeys": any(b["unit"] == "bytes" and b["type"] != "string" for b in final.values())}


def parse_clients(text):
    clients = []
    lines = []
    for line in text.splitlines():
        if line.strip().startswith('"id=') and "\\n" in line:
            lines.extend(unquote(line.strip()).splitlines())
        else:
            lines.append(line)
    for line in lines:
        line = line.strip()
        if not CLIENT_LINE.match(line):
            continue
        c = {}
        for tok in line.split(" "):
            if "=" in tok:
                k, _, v = tok.partition("=")
                c[k] = v
        clients.append(c)
    return clients or None


# ------------------------------------------------------------------ analysis

class Report(object):
    def __init__(self):
        self.items = []

    def add(self, kind, severity, title, detail, fix, evidence=None):
        self.items.append({"kind": kind, "severity": severity, "title": title, "detail": detail, "fix": fix,
                           "evidence": list(evidence or [])})

    def sorted(self):
        order = {"error": 0, "warning": 1, "info": 2}
        return sorted(self.items, key=lambda f: order[f["severity"]])


def analyze_info(info, rep):
    g = lambda k, d=None: num(info.get(k), d)  # noqa: E731
    summary = OrderedDict()
    summary["version"] = info.get("redis_version") or info.get("valkey_version") or "?"
    summary["mode"] = info.get("redis_mode", "standalone")
    summary["role"] = {"slave": "replica"}.get(info.get("role"), info.get("role", "?"))
    up = g("uptime_in_seconds", 0)
    summary["uptime"] = dur(up) if up else "?"
    used, rss, peak = g("used_memory", 0), g("used_memory_rss", 0), g("used_memory_peak", 0)
    maxmem, total = g("maxmemory", 0), g("total_system_memory", 0)
    policy = info.get("maxmemory_policy", "?")
    summary["used_memory"] = human(used) if used else "?"
    summary["maxmemory"] = human(maxmem) if maxmem else "not set"
    summary["policy"] = policy
    frag = g("mem_fragmentation_ratio")
    summary["fragmentation"] = frag if frag is not None else "?"

    # keyspace
    keys = expires = 0
    dbs = []
    for k, v in info.items():
        if re.match(r"^db\d+$", k):
            d = kv_list(v)
            keys += num(d.get("keys"), 0)
            expires += num(d.get("expires"), 0)
            dbs.append(k)
    summary["keys"] = keys
    summary["keys_with_ttl"] = expires

    # ---- memory
    if maxmem and used:
        ratio = float(used) / maxmem
        pct = min(int(ratio * 100), 999)
        if policy == "noeviction" and ratio >= 0.9:
            rep.add("noeviction_full", "error" if ratio >= 0.98 else "warning",
                    "Memory at %d%% of maxmemory with noeviction" % pct,
                    "With maxmemory-policy noeviction, every write that needs memory fails with OOM once used "
                    "memory reaches maxmemory (%s of %s used)." % (human(used), human(maxmem)),
                    "For a cache: CONFIG SET maxmemory-policy allkeys-lru (and persist it in redis.conf). For data "
                    "that must not be evicted: raise maxmemory or reduce the data.",
                    ["used_memory:%s" % info.get("used_memory"), "maxmemory:%s" % info.get("maxmemory"),
                     "maxmemory_policy:noeviction"])
        elif policy.startswith("volatile") and ratio >= 0.9:
            rep.add("volatile_full", "warning", "Memory at %d%% of maxmemory with %s" % (pct, policy),
                    "Only keys with a TTL can be evicted. When none are left, writes fail with OOM.",
                    "Make sure everything that may be evicted has a TTL, or switch to an allkeys-* policy for a "
                    "pure cache.", ["used_memory:%s" % info.get("used_memory"), "maxmemory:%s" % info.get(
                        "maxmemory")])
        elif ratio >= 0.9:
            rep.add("cache_full", "info", "Memory at %d%% of maxmemory (%s)" % (pct, policy),
                    "The cache is full and evicts the least useful keys, which is how %s is meant to work." % policy,
                    "Watch the hit rate; give it more memory if evictions push the hit rate down.")
        if total and maxmem > total:
            rep.add("maxmemory_above_ram", "warning", "maxmemory is larger than the machine's memory",
                    "maxmemory %s, total_system_memory %s: the OS will run out first." % (human(maxmem), human(total)),
                    "Set maxmemory to about 75% of the memory Redis may use (less with persistence, which forks).")
    if not maxmem and total and rss and float(rss) / total >= 0.75:
        rep.add("no_limit_high_rss", "warning", "No maxmemory and Redis uses %d%% of the machine's memory" %
                (float(rss) * 100 / total),
                "Without maxmemory Redis grows until the OS kills it, and BGSAVE or AOF rewrite forks need extra "
                "memory for copy-on-write. In a container total_system_memory shows the host, not the limit.",
                "CONFIG SET maxmemory to about 75% of the available memory and choose a maxmemory-policy.",
                ["used_memory_rss:%s" % info.get("used_memory_rss"), "total_system_memory:%s" % info.get(
                    "total_system_memory")])
    elif not maxmem and used:
        rep.add("no_maxmemory", "info", "maxmemory is not set",
                "Redis can grow until the OS or the container limit kills it.",
                "For a cache set maxmemory and allkeys-lru; for a database, monitor memory and alert at 75%.")
    if policy.startswith("volatile") and keys >= 1000 and expires < keys * 0.1:
        rep.add("volatile_without_ttl", "warning", "Policy %s but only %d of %d keys have a TTL" % (policy, expires,
                                                                                                    keys),
                "volatile-* policies evict only keys with a TTL. When those run out, writes fail with OOM even "
                "though memory is full of keys without TTL.",
                "Use allkeys-lru (or allkeys-lfu) for a cache, or set TTLs on the keys that may be evicted.")
    evicted = g("evicted_keys", 0)
    if evicted:
        if info.get("aof_enabled") == "1":
            rep.add("evicting_persistent", "warning", "%d keys evicted on a server with AOF on" % evicted,
                    "AOF suggests this Redis holds data that should survive a restart, yet it also evicts keys "
                    "under %s. If it is a database rather than a cache, evicted keys are lost data." % policy,
                    "For a database: maxmemory-policy noeviction plus enough memory. For a cache: fine, and AOF "
                    "may not be needed.", ["evicted_keys:%s" % info.get("evicted_keys"), "aof_enabled:1"])
        else:
            rep.add("evictions", "info", "%d keys evicted (%s)" % (evicted, policy),
                    "Normal for a cache at its memory limit; a high rate lowers the hit rate.",
                    "Compare with keyspace_misses; give the cache more memory if the hit rate suffers.")
    if frag is not None and used >= 100 * MB:
        if frag >= 1.5:
            fb = g("mem_fragmentation_bytes", rss - used)
            rep.add("fragmentation", "warning", "Memory fragmentation %.2f" % frag,
                    "The process holds %s of RSS for %s of data (%s wasted), typically after many keys were "
                    "deleted or values changed size." % (human(rss), human(used), human(fb)),
                    "CONFIG SET activedefrag yes (jemalloc builds). Restarting a replica and failing over also "
                    "returns the memory.", ["mem_fragmentation_ratio:%s" % info.get("mem_fragmentation_ratio"),
                                            "mem_allocator:%s" % info.get("mem_allocator", "?")])
        elif frag < 0.9:
            rep.add("swapping", "error", "Fragmentation ratio %.2f: Redis memory is probably swapped" % frag,
                    "RSS (%s) is below used memory (%s): the OS has most likely moved part of the dataset to "
                    "swap, and every access to it is a disk read." % (human(rss), human(used)),
                    "Give the machine more memory or lower maxmemory; set vm.swappiness low; check other processes.")
    lua = g("used_memory_scripts_eval", g("used_memory_lua", 0)) or 0
    if lua >= 50 * MB:
        rep.add("script_cache", "warning", "Lua script cache uses %s" % human(lua),
                "Scripts sent with EVAL and changing text (values built into the script) are cached one by one.",
                "Pass values as KEYS/ARGV so the script text stays the same; SCRIPT FLUSH frees the cache.")
    if peak and used and peak >= 2 * used and used >= 100 * MB:
        rep.add("peak", "info", "Peak memory %s, now %s" % (human(peak), human(used)),
                "Memory once reached twice today's use; RSS may stay high after the peak.",
                "Look for the batch job or big key that caused the peak.")

    # ---- persistence
    if info.get("loading") == "1":
        rep.add("loading", "warning", "Redis is loading its dataset",
                "Until loading finishes, commands get LOADING errors.", "Wait, or check why the server restarted.")
    if info.get("rdb_last_bgsave_status") == "err":
        rep.add("bgsave_err", "error", "The last RDB snapshot failed",
                "rdb_last_bgsave_status:err. With stop-writes-on-bgsave-error yes (the default) Redis now refuses "
                "writes with MISCONF.",
                "Read the Redis log for the reason: disk full, no write permission on dir, or fork failed "
                "(\"Can't save in background: fork: Cannot allocate memory\": set vm.overcommit_memory=1).",
                ["rdb_last_bgsave_status:err"])
    if info.get("aof_enabled") == "1":
        if info.get("aof_last_write_status") == "err":
            rep.add("aof_write_err", "error", "AOF writes are failing",
                    "aof_last_write_status:err: Redis cannot append to the AOF, usually a full disk.",
                    "Free disk space where the AOF lives, then check the Redis log.", ["aof_last_write_status:err"])
        if info.get("aof_last_bgrewrite_status") == "err":
            rep.add("aof_rewrite_err", "error", "The last AOF rewrite failed",
                    "The AOF keeps growing until a rewrite succeeds.",
                    "Check the Redis log and the free disk space (a rewrite needs room for a second copy).")
    if g("aof_delayed_fsync", 0):
        rep.add("aof_fsync", "warning", "%d delayed AOF fsyncs" % g("aof_delayed_fsync"),
                "The disk could not keep up with appendfsync everysec, and writes were delayed.",
                "Use a faster disk, or no-appendfsync-on-rewrite yes to avoid fsync during rewrites.")
    fork = g("latest_fork_usec", 0)
    if fork >= 500000:
        rep.add("slow_fork", "warning", "Fork took %.1f s" % (fork / 1e6),
                "BGSAVE, AOF rewrite and full resyncs fork the process; the server stalls during the fork. Large "
                "datasets and transparent huge pages make it slower.",
                "Disable transparent huge pages (echo never > /sys/kernel/mm/transparent_hugepage/enabled), "
                "snapshot from a replica instead, and keep the dataset smaller per instance.",
                ["latest_fork_usec:%s" % info.get("latest_fork_usec")])
    now = g("server_time_usec")
    last_save = g("rdb_last_save_time")
    changes = g("rdb_changes_since_last_save", 0)
    if info.get("aof_enabled") != "1" and g("rdb_last_bgsave_time_sec", -1) == -1 and up >= 86400 and \
            g("rdb_saves", 0) == 0 and changes:
        rep.add("no_persistence", "info", "No snapshot since start and AOF off",
                "%d changes since start would be lost on restart. Fine for a pure cache." % changes,
                "If the data matters, enable AOF (appendonly yes) or RDB save points.")
    elif now and last_save and changes and info.get("aof_enabled") != "1":
        age = now / 1e6 - last_save
        if age >= 86400:
            rep.add("stale_snapshot", "warning", "Last snapshot %s ago, %d changes not saved" % (dur(age), changes),
                    "A restart now loses everything since the last RDB snapshot.",
                    "Check the save points (CONFIG GET save) and the Redis log for failing BGSAVEs.")

    # ---- clients
    conn, maxc = g("connected_clients", 0), g("maxclients")
    summary["clients"] = conn
    if g("rejected_connections", 0):
        rep.add("rejected_connections", "error", "%d connections rejected" % g("rejected_connections"),
                "Clients were refused with \"max number of clients reached\"%s." % (
                    " (maxclients %d)" % maxc if maxc else ""),
                "Find who opens so many connections (CLIENT LIST): usually a pool that is too large per process or "
                "connections that are never closed. Raise maxclients only after that.")
    elif maxc and conn >= 0.8 * maxc:
        rep.add("clients_near_max", "warning", "%d of %d client connections used" % (conn, maxc),
                "New connections are refused at maxclients.", "Check connection pools and leaks with CLIENT LIST.")
    obuf = g("client_recent_max_output_buffer", 0)
    if obuf >= 32 * MB:
        rep.add("output_buffer", "warning", "A client output buffer reached %s" % human(obuf),
                "A client reads replies slower than Redis produces them: a slow Pub/Sub subscriber, a MONITOR, "
                "or a huge reply (HGETALL on a big hash).",
                "Find it with CLIENT LIST (omem); fix the consumer or the command. client-output-buffer-limit "
                "disconnects such clients.")

    # ---- stats
    hits, misses = g("keyspace_hits", 0), g("keyspace_misses", 0)
    if hits + misses:
        summary["hit_rate"] = "%.1f%%" % (100.0 * hits / (hits + misses))
    if hits + misses >= 10000 and hits < (hits + misses) * 0.5:
        rep.add("hit_rate", "info", "Cache hit rate %.1f%%" % (100.0 * hits / (hits + misses)),
                "More lookups miss than hit. For a cache that means it saves little work: keys expire too soon, "
                "are evicted, or are read before they are written.",
                "Compare evicted_keys and TTLs; check key names match between writer and reader.")
    if g("expired_time_cap_reached_count", 0) or (g("expired_stale_perc", 0) or 0) >= 25:
        rep.add("expire_backlog", "warning", "Expired keys pile up faster than Redis removes them",
                "The active expire cycle hit its time limit (expired_time_cap_reached_count %s, stale %s%%), so "
                "expired keys keep using memory until they are touched." % (
                    info.get("expired_time_cap_reached_count", "0"), info.get("expired_stale_perc", "?")),
                "Spread TTLs (add jitter) so many keys don't expire at once; raise active-expire-effort if needed.")
    summary["ops_per_sec"] = g("instantaneous_ops_per_sec", "?")

    # ---- errors
    for k, v in info.items():
        m = re.match(r"^errorstat_(\w+)$", k)
        if not m:
            continue
        count = num(kv_list(v).get("count"), 0)
        if not count:
            continue
        code = m.group(1)
        if code in ERRORSTAT:
            sev, title, detail, fix = ERRORSTAT[code]
            if code == "MOVED" and count >= 10000:
                sev = "warning"
            rep.add("err_" + code.lower(), sev, "%s: %d" % (title, count), detail, fix, [k + ":" + v])
    # ---- commands
    cmds = []
    for k, v in info.items():
        m = re.match(r"^cmdstat_(.+)$", k)
        if m:
            d = kv_list(v)
            cmds.append({"cmd": m.group(1), "calls": num(d.get("calls"), 0), "usec": num(d.get("usec"), 0),
                         "per_call": num(d.get("usec_per_call"), 0), "failed": num(d.get("failed_calls"), 0),
                         "rejected": num(d.get("rejected_calls"), 0)})
    by = {c["cmd"]: c for c in cmds}
    for name, sev, why, fix in (
            ("keys", "warning", "KEYS scans the whole keyspace and blocks every other client meanwhile.",
             "Replace it with SCAN (MATCH, COUNT) in the code that calls it; rename-command KEYS \"\" in "
             "production stops it for good."),
            ("flushall", "warning", "FLUSHALL deletes every key in every database.",
             "Check who runs it; ACLs can deny it (-flushall)."),
            ("flushdb", "warning", "FLUSHDB deletes every key in the database.", "Check who runs it."),
            ("save", "warning", "SAVE writes the snapshot in the main thread and blocks the server.",
             "Use BGSAVE."),
            ("monitor", "warning", "MONITOR streams every command and can halve throughput.",
             "Use it briefly, never from a permanent tool.")):
        c = by.get(name)
        if c and c["calls"]:
            title = "%s called %s times" % (name.upper(), "{:,}".format(c["calls"]))
            if c["per_call"] >= 1000:
                title += ", %.0f ms each on average" % (c["per_call"] / 1000.0)
            rep.add("cmd_" + name, sev, title, why, fix,
                    ["cmdstat_%s: calls=%d, usec_per_call=%s" % (name, c["calls"], c["per_call"])])
    slow = [c for c in cmds if c["calls"] >= 100 and c["per_call"] >= 1000 and c["cmd"] not in
            ("keys", "save", "flushall", "flushdb", "monitor", "bgsave", "bgrewriteaof", "sync", "psync") and
            not c["cmd"].startswith(("blpop", "brpop", "blmove", "bzpop", "xread", "wait", "subscribe"))]
    if slow:
        slow.sort(key=lambda c: -c["usec"])
        rep.add("slow_commands", "warning", "%d command%s average over 1 ms" % (len(slow), "s" if len(slow) > 1
                                                                                  else ""),
                "Redis runs one command at a time; a command that takes milliseconds delays everyone behind it.",
                "Check the SLOWLOG for their arguments: usually a whole-collection read (HGETALL, SMEMBERS, "
                "LRANGE 0 -1) on a big key, or a long script.",
                ["%s: %d calls, %.0f usec per call" % (c["cmd"].upper(), c["calls"], c["per_call"])
                 for c in slow[:6]])
    total_usec = sum(c["usec"] for c in cmds) or 1
    top = sorted(cmds, key=lambda c: -c["usec"])[:5]
    lat = []
    for k, v in info.items():
        m = re.match(r"^latency_percentiles_usec_(.+)$", k)
        if m:
            d = kv_list(v)
            lat.append((m.group(1), num(d.get("p99"), 0), num(d.get("p99.9"), 0)))

    # ---- replication
    role = info.get("role")
    if role == "master":
        reps = []
        for k, v in info.items():
            if re.match(r"^slave\d+$", k):
                d = kv_list(v)
                reps.append(d)
                if d.get("state") and d.get("state") != "online":
                    rep.add("replica_state", "warning", "Replica %s:%s is %s" % (d.get("ip"), d.get("port"),
                                                                                d.get("state")),
                            "It is not receiving the stream yet (full sync in progress or waiting).",
                            "Watch the master log; repeated full syncs point to a small repl-backlog-size.")
                lag = num(d.get("lag"), 0)
                if lag and lag >= 10:
                    rep.add("replica_lag", "warning", "Replica %s:%s lags %d s" % (d.get("ip"), d.get("port"), lag),
                            "The replica has not acknowledged for %d seconds: network, a busy replica, or a slow "
                            "disk on it." % lag, "Check the replica's load and the network between them.")
        summary["replicas"] = len(reps)
        full = g("sync_full", 0)
        backlog = g("repl_backlog_size", 0)
        if full and full > max(len(reps), 1) * 2:
            rep.add("full_resyncs", "warning", "%d full resynchronisations" % full,
                    "Replicas reconnect and cannot continue from the backlog, so the master forks and sends a "
                    "whole snapshot each time%s." % (" (repl_backlog_size %s)" % human(backlog) if backlog else ""),
                    "Raise repl-backlog-size (e.g. 256mb on a busy master) and check why replicas disconnect "
                    "(client-output-buffer-limit replica, network, timeouts).",
                    ["sync_full:%s" % info.get("sync_full"), "sync_partial_ok:%s" % info.get("sync_partial_ok", "?"),
                     "sync_partial_err:%s" % info.get("sync_partial_err", "?")])
    elif role in ("slave", "replica"):
        link = info.get("master_link_status")
        if link == "down":
            since = g("master_link_down_since_seconds")
            rep.add("master_link_down", "error", "Replication link to the master is down%s" % (
                " for %s" % dur(since) if since and since > 0 else ""),
                    "This replica is not receiving writes from %s:%s; its data is getting older." % (
                        info.get("master_host", "?"), info.get("master_port", "?")),
                    "Check the replica log: wrong masterauth, the master unreachable, or a full sync failing "
                    "because the output buffer limit is hit.")
        if info.get("master_sync_in_progress") == "1":
            rep.add("sync_in_progress", "info", "Full sync from the master in progress", "", "")
        io = g("master_last_io_seconds_ago", 0)
        if link == "up" and io and io >= 30:
            rep.add("master_io", "warning", "No data from the master for %d s" % io,
                    "The link is up but silent longer than usual (pings come every 10 s).",
                    "Check the network and the master's load.")
        if info.get("slave_read_only") == "0" or info.get("replica_read_only") == "0":
            rep.add("writable_replica", "warning", "The replica accepts writes",
                    "Writes on a replica are not sent to the master and are lost at the next resync.",
                    "CONFIG SET replica-read-only yes.")
    if len(dbs) > 1:
        rep.add("many_dbs", "info", "Keys in %d databases (%s)" % (len(dbs), ", ".join(dbs)),
                "Several logical databases share one server's memory and CPU; Redis Cluster supports only db0.",
                "Prefer separate instances or key prefixes.")
    if info.get("arch_bits") == "32":
        rep.add("arch32", "warning", "32-bit Redis", "A 32-bit build can use at most 4 GB.", "Use a 64-bit build.")
    p99 = dict((name, v) for name, v, _ in lat)
    return summary, {"top": [dict(c, share=round(100.0 * c["usec"] / total_usec, 1), p99=p99.get(c["cmd"]))
                             for c in top]}


def analyze_slowlog(entries, rep):
    groups = OrderedDict()
    for e in entries:
        name = (e["args"][0] if e["args"] else "?").upper()
        g = groups.setdefault(name, {"cmd": name, "count": 0, "max": 0, "total": 0, "example": None,
                                     "clients": set()})
        g["count"] += 1
        g["total"] += e["usec"]
        if g["example"] is None or e["usec"] >= g["max"]:
            g["max"] = e["usec"]
            g["example"] = e
        who = e["name"] or e["client"].rsplit(":", 1)[0]
        if who:
            g["clients"].add(who)
    rows = sorted(groups.values(), key=lambda g: -g["total"])
    for g in rows:
        ex = g["example"]
        nargs = arg_count(ex["args"]) - 1
        advice = SLOW_ADVICE.get(g["cmd"])
        if g["cmd"] in ("MGET", "MSET", "UNLINK", "DEL", "EXISTS") and nargs > 100:
            advice = "%d keys in one call. Split into batches of a few hundred." % nargs
        if g["cmd"] in ("FLUSHALL", "FLUSHDB") and any(a.upper() == "ASYNC" for a in ex["args"][1:]):
            advice = None
        if advice is None:
            advice = "It took %.1f ms. Check the size of the key it touched (MEMORY USAGE <key>, or " \
                     "redis-cli --bigkeys)." % (g["max"] / 1000.0)
        if g["max"] >= 1000000 or (g["cmd"] == "KEYS" and g["max"] >= 100000):
            sev = "error"
        elif g["max"] >= 10000:
            sev = "warning"
        else:
            sev = "info"
        rep.add("slow_" + g["cmd"].lower(), sev, "%s in the slow log %d time%s, up to %.1f ms" % (
            g["cmd"], g["count"], "s" if g["count"] > 1 else "", g["max"] / 1000.0), "", advice,
                ["%s (%.1f ms%s)" % (shorten(ex["args"]), ex["usec"] / 1000.0,
                                     ", from " + ", ".join(sorted(g["clients"])[:3]) if g["clients"] else "")])
    span = [e["ts"] for e in entries if e["ts"]]
    return {"entries": len(entries),
            "commands": [{"cmd": g["cmd"], "count": g["count"], "max_ms": g["max"] / 1000.0,
                          "avg_ms": g["total"] / 1000.0 / g["count"], "example": shorten(g["example"]["args"]),
                          "clients": sorted(g["clients"])} for g in rows],
            "span_sec": (max(span) - min(span)) if span else 0}


def arg_count(args):
    if args:
        m = re.match(r"^\.\.\. \((\d+) more arguments\)$", args[-1])
        if m:
            return len(args) - 1 + int(m.group(1))
    return len(args)


def shorten(args, width=90):
    s = " ".join(('"%s"' % a if (" " in a or not a) else a) for a in args[:12])
    if len(args) > 12:
        s += " ... (%d args)" % len(args)
    return s if len(s) <= width else s[:width - 3] + "..."


BIG_FIX = {
    "string": "Compress the value, or move large blobs to object storage and keep only a reference in Redis.",
    "hash": "Split it into buckets (for example by id % 1000) and read fields with HMGET or HSCAN, not HGETALL.",
    "list": "Cap it with LTRIM after each push (a list used as a log or queue), or consume it faster.",
    "set": "Read it with SSCAN, not SMEMBERS; split it by a prefix if it keeps growing.",
    "zset": "Cap it with ZREMRANGEBYRANK or by score (drop old entries), and page reads.",
    "stream": "Trim it: XADD ... MAXLEN ~ N, or XTRIM.",
}
BIG_ITEMS = (50000, 1000000)
BIG_BYTES = {"string": (MB, 100 * MB), "other": (10 * MB, 100 * MB)}


def big_label(b):
    return human(b["size"]) if b["unit"] == "bytes" else "{:,} {}".format(b["size"], "items")


def analyze_bigkeys(big, rep):
    for b in big["biggest"]:
        if b["unit"] == "bytes":
            warn, err = BIG_BYTES["string" if b["type"] == "string" else "other"]
        else:
            warn, err = BIG_ITEMS
        if b["size"] < warn:
            continue
        rep.add("bigkey_" + b["type"], "error" if b["size"] >= err else "warning",
                "Big %s key %s (%s)" % (b["type"], b["key"], big_label(b)),
                "Reading it whole, deleting it with DEL, expiring it or migrating it blocks the server for that "
                "long; in a cluster it also loads one shard more than the others.",
                BIG_FIX.get(b["type"], "Split it.") + " Delete it with UNLINK, not DEL.")


def analyze_clients(clients, rep):
    by_host = OrderedDict()
    idle_long = 0
    for c in clients:
        host = c.get("name") or c.get("addr", "?").rsplit(":", 1)[0]
        by_host[host] = by_host.get(host, 0) + 1
        flags = c.get("flags", "")
        if num(c.get("idle"), 0) >= 600 and not any(f in flags for f in "PbSM"):
            idle_long += 1
    total = len(clients)
    top = sorted(by_host.items(), key=lambda x: -x[1])[:8]
    if top and top[0][1] >= 200 and top[0][1] * 2 >= total:
        rep.add("client_flood", "warning", "%d of %d connections come from %s" % (top[0][1], total, top[0][0]),
                "One client host or name holds most connections: a pool sized per thread or per request, or "
                "connections that are opened and never closed.",
                "Use one shared pool per process with a sensible maximum; close connections in finally blocks.",
                ["%s: %d" % t for t in top[:5]])
    if total >= 50 and idle_long * 2 >= total:
        rep.add("idle_clients", "info", "%d of %d connections idle for over 10 minutes" % (idle_long, total),
                "Idle connections hold memory and count towards maxclients; often a pool without an idle limit "
                "or a leak.", "Set the pool's max idle and idle timeout. CONFIG SET timeout 300 closes idle "
                              "clients server-side (Pub/Sub and blocked clients are not affected).")
    for c in clients:
        omem = num(c.get("omem"), 0)
        flags = c.get("flags", "")
        if omem >= 16 * MB:
            if "S" in flags:
                why = "It is a replica: the master buffers the write stream while the replica loads a full sync."
                fix = "Raise client-output-buffer-limit replica so the sync can finish, or the replica keeps " \
                      "reconnecting and resyncing."
            elif "P" in flags:
                why = "It is a Pub/Sub subscriber that reads slower than messages arrive."
                fix = "Speed up the subscriber or split the channel; client-output-buffer-limit pubsub " \
                      "disconnects it when the limit is hit."
            else:
                why = "It reads replies slower than Redis writes them (last command %s)." % c.get("cmd", "?")
                fix = "Page large reads (SCAN family) and make sure the client reads its replies."
            rep.add("client_omem", "warning", "Client %s has %s waiting in its output buffer" % (
                c.get("name") or c.get("addr"), human(omem)), why, fix)
        if c.get("cmd") == "monitor":
            rep.add("client_monitor", "warning", "A MONITOR client is connected (%s)" % c.get("addr"),
                    "MONITOR copies every command to that client and slows the server.",
                    "Stop it: CLIENT KILL ID %s." % c.get("id"))
    blocked = sum(1 for c in clients if "b" in c.get("flags", ""))
    return {"total": total, "top": top, "idle_10m": idle_long, "blocked": blocked}


# ------------------------------------------------------------------ main

def analyze(texts):
    rep = Report()
    out = {"inputs": [], "summary": None, "commands": None, "slowlog": None, "bigkeys": None, "clients": None}
    infos, slow, bigs, clients = [], [], [], []
    for name, text in texts:
        kinds = []
        i = parse_info(text)
        if i:
            infos.append(i)
            kinds.append("INFO")
        s = parse_slowlog(text)
        if s:
            slow.extend(s)
            kinds.append("SLOWLOG")
        b = parse_bigkeys(text)
        if b:
            bigs.append(b)
            kinds.append("bigkeys" if not b["memkeys"] else "memkeys")
        c = parse_clients(text)
        if c:
            clients.extend(c)
            kinds.append("CLIENT LIST")
        out["inputs"].append({"file": name, "found": kinds})
    if not (infos or slow or bigs or clients):
        return None
    if infos:
        info = OrderedDict()
        for i in infos:
            info.update(i)
        out["summary"], out["commands"] = analyze_info(info, rep)
    if slow:
        seen, uniq = set(), []
        for e in slow:
            if e["id"] not in seen:
                seen.add(e["id"])
                uniq.append(e)
        out["slowlog"] = analyze_slowlog(uniq, rep)
    if bigs:
        merged = {"biggest": [], "counts": OrderedDict(), "memkeys": any(b["memkeys"] for b in bigs),
                  "sampled": max([b["sampled"] or 0 for b in bigs]) or None}
        for b in bigs:
            merged["biggest"].extend(b["biggest"])
            merged["counts"].update(b["counts"])
        out["bigkeys"] = merged
        analyze_bigkeys(merged, rep)
    if clients:
        out["clients"] = analyze_clients(clients, rep)
    if slow and bigs:
        touched = OrderedDict()
        for e in uniq:
            for a in e["args"][1:4]:
                t = touched.setdefault(a, {})
                name = e["args"][0].upper()
                c = t.setdefault(name, [0, 0])
                c[0] += 1
                c[1] = max(c[1], e["usec"])
        for f in rep.items:
            if f["kind"].startswith("bigkey_"):
                key = [b["key"] for b in out["bigkeys"]["biggest"] if f["title"].startswith(
                    "Big %s key %s " % (b["type"], b["key"]))]
                if key and key[0] in touched:
                    for name, (n, mx) in touched[key[0]].items():
                        f["evidence"].append("also in the slow log: %s %s, %d time%s, up to %.1f ms" % (
                            name, key[0], n, "s" if n > 1 else "", mx / 1000.0))
    findings = rep.sorted()
    errors = [f for f in findings if f["severity"] == "error"]
    warnings = [f for f in findings if f["severity"] == "warning"]
    if errors or warnings:
        first = (errors or warnings)[0]
        rest = len(errors) + len(warnings) - 1
        out["verdict"] = first["title"] + (" (and %d more problem%s)" % (rest, "s" if rest > 1 else "") if rest else "")
    else:
        out["verdict"] = "Nothing to fix in the output given"
    out["findings"] = findings
    return out


def to_markdown(res):
    out = ["# Redis report", "", "**Verdict:** %s" % res["verdict"], ""]
    out.append("Read: " + "; ".join("%s (%s)" % (i["file"], ", ".join(i["found"]) or "nothing recognised")
                                    for i in res["inputs"]) + ".")
    out.append("")
    s = res["summary"]
    if s:
        out += ["| Version | Role | Uptime | Memory | maxmemory | Policy | Frag. | Clients | Keys (TTL) | Hit rate |",
                "|---|---|---|---|---|---|---|---|---|---|",
                "| %s | %s | %s | %s | %s | %s | %s | %s | %s (%s) | %s |" % (
                    s["version"], s["role"], s["uptime"], s["used_memory"], s["maxmemory"], s["policy"],
                    s["fragmentation"], s.get("clients", "?"), "{:,}".format(s["keys"]),
                    "{:,}".format(s["keys_with_ttl"]), s.get("hit_rate", "-")), ""]
    if res["findings"]:
        out += ["## Findings", ""]
        for n, f in enumerate(res["findings"], 1):
            out += ["### %d. %s (%s)" % (n, f["title"], f["severity"]), ""]
            if f["detail"]:
                out += [f["detail"], ""]
            for e in f["evidence"]:
                out.append("- `%s`" % e.replace("`", "'"))
            if f["evidence"]:
                out.append("")
            if f["fix"]:
                out += ["**Fix:** " + f["fix"], ""]
    c = res["commands"]
    if c and c["top"]:
        has_p99 = any(t["p99"] is not None for t in c["top"])
        out += ["## Where the time goes (commandstats)", "",
                "| Command | Calls | usec/call | Share of time |" + (" p99 usec |" if has_p99 else ""),
                "|---|---:|---:|---:|" + ("---:|" if has_p99 else "")]
        for t in c["top"]:
            row = "| %s | %s | %.1f | %.1f%% |" % (t["cmd"].upper(), "{:,}".format(t["calls"]), t["per_call"],
                                                    t["share"])
            if has_p99:
                row += " %s |" % ("-" if t["p99"] is None else "%.1f" % t["p99"])
            out.append(row)
        out.append("")
    sl = res["slowlog"]
    if sl:
        out += ["## Slow log (%d entries%s)" % (sl["entries"], ", over %s" % dur(sl["span_sec"]) if sl["span_sec"]
                                               else ""), "",
                "| Command | Count | Max ms | Avg ms | Slowest call |", "|---|---:|---:|---:|---|"]
        for r in sl["commands"][:10]:
            out.append("| %s | %d | %.1f | %.1f | `%s` |" % (r["cmd"], r["count"], r["max_ms"], r["avg_ms"],
                                                             r["example"].replace("`", "'").replace("|", "\\|")))
        out.append("")
    bk = res["bigkeys"]
    if bk:
        out += ["## Biggest keys (%s)" % ("--memkeys" if bk["memkeys"] else "--bigkeys"), "",
                "| Type | Key | Size |", "|---|---|---:|"]
        for b in bk["biggest"]:
            out.append("| %s | `%s` | %s |" % (b["type"], b["key"].replace("`", "'").replace("|", "\\|"),
                                              big_label(b)))
        out.append("")
    cl = res["clients"]
    if cl:
        out += ["## Connections", "", "%d connections, %d idle over 10 minutes, %d blocked. Most from: %s." % (
            cl["total"], cl["idle_10m"], cl["blocked"], ", ".join("%s (%d)" % t for t in cl["top"][:5])), ""]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Diagnose Redis from INFO, SLOWLOG, --bigkeys and CLIENT LIST output.")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    texts = []
    for p in args.files:
        try:
            with open(p, "rb") as fh:
                data = fh.read()
        except (IOError, OSError) as e:
            print("Cannot read %s: %s" % (p, e))
            return 2
        texts.append((os.path.basename(p), data.decode("utf-8", "replace").replace("\r", "")))
    res = analyze(texts)
    if res is None:
        print("Nothing recognised in %s. Pass the output of redis-cli INFO all, redis-cli --no-raw SLOWLOG GET 128, "
              "redis-cli --bigkeys or redis-cli CLIENT LIST." % ", ".join(n for n, _ in texts))
        return 2
    if args.json:
        print(json.dumps(res, indent=2, default=list))
    else:
        print(to_markdown(res))
    return 1 if any(f["severity"] in ("error", "warning") for f in res["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
