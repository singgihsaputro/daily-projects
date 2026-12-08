#!/usr/bin/env python3
"""Find what makes MongoDB slow, from the mongod log or a profiler export.

Reads MongoDB 4.4+ structured (JSON) logs, plain or .gz, and system.profile exports (EJSON),
groups the slow operations by query shape and says what to change: a missing or wrong index
(with the createIndex command in Equality-Sort-Range order), in-memory sorts, unanchored
regexes, skip pagination, $lookup without an index, lock, disk and ticket waits, write
conflicts.

Usage:
  mongo_slow.py mongod.log [more logs or profile.json] [--indexes indexes.json] [--top 10] [--json]
Exit codes: 0 nothing to fix, 1 problems found, 2 input not recognised.
"""
import argparse
import gzip
import json
import os
import re
import sys
from collections import Counter, OrderedDict

EJSON_KEYS = {"$oid", "$date", "$numberLong", "$numberInt", "$numberDouble", "$numberDecimal", "$binary",
              "$uuid", "$timestamp", "$regularExpression", "$symbol", "$minKey", "$maxKey", "$undefined",
              "$code", "$dbPointer"}
RANGE_OPS = {"$gt", "$gte", "$lt", "$lte"}
NEG_OPS = {"$ne", "$nin", "$not"}
GEO_OPS = {"$near", "$nearSphere", "$geoWithin", "$geoIntersects"}
GROUPING = {"$group", "$count", "$bucket", "$bucketAuto", "$facet", "$sortByCount", "$unwind", "$lookup",
            "$graphLookup", "$unionWith"}
DATE_HINT = re.compile(r"(expir|created|updated|date|time|tanggal|waktu|_at$|At$|ts$)", re.I)
LEGACY_RE = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+[+-]\d{4}\s+[IWEFD]\s+\S+\s+\[[^\]]+\]")
SEV_ORDER = {"error": 0, "warning": 1, "info": 2}


# ------------------------------------------------------------------ small helpers

def num(v):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, dict) and len(v) == 1:
        k, x = list(v.items())[0]
        if k in ("$numberLong", "$numberInt", "$numberDouble", "$numberDecimal"):
            try:
                return float(x) if "." in str(x) else int(x)
            except ValueError:
                return None
    return None


def is_ejson(v):
    return isinstance(v, dict) and len(v) >= 1 and all(k in EJSON_KEYS for k in v)


def fmt_ms(ms):
    if ms >= 60000:
        return "%.1f min" % (ms / 60000.0)
    if ms >= 1000:
        return "%.1f s" % (ms / 1000.0)
    return "%d ms" % ms


def fmt_n(n):
    return "{:,}".format(int(round(n)))


def shape(v):
    if isinstance(v, dict):
        if is_ejson(v):
            return "?"
        out = OrderedDict()
        for k, x in v.items():
            if k in ("$in", "$nin", "$all") and isinstance(x, list):
                out[k] = "[?]"
            elif k in ("$and", "$or", "$nor") and isinstance(x, list):
                out[k] = [shape(i) for i in x]
            else:
                out[k] = shape(x)
        return out
    return "?"


def render(s):
    if isinstance(s, dict):
        return "{" + ", ".join("%s: %s" % (k, render(x)) for k, x in s.items()) + "}"
    if isinstance(s, list):
        return "[" + ", ".join(render(x) for x in s) + "]"
    return str(s)


def render_keys(keys):
    return "{ " + ", ".join("%s: %s" % (k, json.dumps(d) if isinstance(d, str) else d) for k, d in keys) + " }"


def regex_of(v):
    """Return (pattern, options) if v is a regex value or operator document."""
    if isinstance(v, dict):
        if "$regularExpression" in v and isinstance(v["$regularExpression"], dict):
            r = v["$regularExpression"]
            return r.get("pattern", ""), r.get("options", "")
        if "$regex" in v:
            p = v["$regex"]
            if isinstance(p, dict) and "$regularExpression" in p:
                return p["$regularExpression"].get("pattern", ""), (p["$regularExpression"].get("options", "")
                                                                   + str(v.get("$options", "")))
            return str(p), str(v.get("$options", ""))
    return None


def classify(filt):
    """Split a conjunctive filter into equality, range and problem fields."""
    eq, rng, bad_regex, neg, geo, flags = [], [], [], [], [], set()

    def walk(d):
        for k, v in d.items():
            if k == "$and" and isinstance(v, list):
                for x in v:
                    if isinstance(x, dict):
                        walk(x)
            elif k in ("$or", "$nor"):
                flags.add(k)
            elif k in ("$where", "$expr", "$text", "$jsonSchema", "$function"):
                flags.add(k)
            elif k.startswith("$"):
                continue
            else:
                rx = regex_of(v)
                if rx is not None:
                    pat, opts = rx
                    if (pat.startswith("^") or pat.startswith("\\A")) and "i" not in opts:
                        rng.append(k)
                    else:
                        bad_regex.append((k, pat, opts))
                elif isinstance(v, dict) and v and not is_ejson(v) and all(x.startswith("$") for x in v):
                    ops = set(v)
                    if ops & GEO_OPS:
                        geo.append(k)
                    elif ops & NEG_OPS:
                        neg.append(k)
                    elif ops <= {"$eq", "$in", "$all", "$elemMatch"}:
                        eq.append(k)
                    else:
                        rng.append(k)
                else:
                    eq.append(k)
    if isinstance(filt, dict):
        walk(filt)
    return {"eq": eq, "rng": rng, "bad_regex": bad_regex, "neg": neg, "geo": geo, "flags": flags}


def sort_keys(sort):
    out = []
    if isinstance(sort, dict):
        for k, v in sort.items():
            d = num(v)
            if d in (1, -1):
                out.append((k, int(d)))
    return out


def suggest_index(cls, sort):
    keys, seen = [], set()
    for f in cls["eq"]:
        if f not in seen:
            keys.append((f, 1))
            seen.add(f)
    for f, d in sort:
        if f not in seen:
            keys.append((f, d))
            seen.add(f)
    for f in cls["rng"] + cls["neg"]:
        if f not in seen:
            keys.append((f, 1))
            seen.add(f)
    return keys


def parse_plan_indexes(plan):
    out = []
    for m in re.finditer(r"(?:IXSCAN|COUNT_SCAN|DISTINCT_SCAN|EXPRESS_IXSCAN)\s*(\{[^}]*\})", plan or ""):
        keys = []
        for km in re.finditer(r'("[^"]+"|[^\s,{}:]+)\s*:\s*("[^"]*"|[^,}\s]+)', m.group(1)):
            name = km.group(1).strip('"')
            d = km.group(2).strip('"')
            try:
                d = int(d)
            except ValueError:
                pass
            keys.append((name, d))
        out.append(keys)
    return out


def same_fields(a, b):
    if [k for k, _ in a] != [k for k, _ in b]:
        return False
    da = [d for _, d in a]
    db = [d for _, d in b]
    return da == db or da == [-x if isinstance(x, int) else x for x in db]


def is_prefix(short, long_):
    return len(short) <= len(long_) and same_fields(short, long_[:len(short)])


# ------------------------------------------------------------------ reading

def open_text(path):
    with open(path, "rb") as fh:
        head = fh.read(2)
    if head == b"\x1f\x8b":
        return gzip.open(path, "rt", encoding="utf-8", errors="replace")
    return open(path, "r", encoding="utf-8", errors="replace")


def lock_wait_ms(locks):
    total = 0
    if isinstance(locks, dict):
        for v in locks.values():
            if isinstance(v, dict):
                t = v.get("timeAcquiringMicros")
                if isinstance(t, dict):
                    total += sum(num(x) or 0 for x in t.values())
    return total / 1000.0


def queue_ms(queues):
    total = 0
    if isinstance(queues, dict):
        for v in queues.values():
            if isinstance(v, dict):
                total += num(v.get("totalTimeQueuedMicros")) or 0
    return total / 1000.0


def normalize(cmd, typ, ns, a, t):
    """Turn one log attr / profile document into an op record."""
    if not isinstance(cmd, dict):
        cmd = {}
    op = {"ns": ns, "op": None, "filter": {}, "sort": {}, "projection": False, "limit": None, "skip": 0,
          "stages": [], "lookups": [], "getmore": False, "multi": False, "upsert": False, "t": t}
    if typ == "getMore" or "getMore" in cmd:
        orig = a.get("originatingCommand")
        if isinstance(orig, dict):
            cmd = orig
            op["getmore"] = True
    if typ == "update" and "q" in cmd:
        op["op"] = "update"
        op["filter"] = cmd.get("q") or {}
        op["multi"] = bool(cmd.get("multi"))
        op["upsert"] = bool(cmd.get("upsert"))
    elif typ in ("remove", "delete") and "q" in cmd:
        op["op"] = "delete"
        op["filter"] = cmd.get("q") or {}
        op["multi"] = num(cmd.get("limit")) in (0, None)
    else:
        name = next((k for k in cmd if not k.startswith("$")), None) if cmd else None
        coll = cmd.get(name) if name else None
        if name == "find":
            op["op"] = "find"
            op["filter"] = cmd.get("filter") or {}
            op["sort"] = cmd.get("sort") or {}
            op["projection"] = bool(cmd.get("projection"))
            op["limit"] = num(cmd.get("limit"))
            op["skip"] = num(cmd.get("skip")) or 0
        elif name == "aggregate":
            op["op"] = "aggregate"
            pipe = cmd.get("pipeline") or []
            for i, st in enumerate(pipe):
                if not isinstance(st, dict) or not st:
                    continue
                sname = list(st.keys())[0]
                op["stages"].append(sname)
                body = st[sname]
                if sname == "$match" and i == 0 and isinstance(body, dict):
                    op["filter"] = body
                elif sname == "$sort" and isinstance(body, dict) and op["stages"][:-1] in ([], ["$match"]):
                    op["sort"] = body
                elif sname == "$skip" and isinstance(num(body), (int, float)):
                    op["skip"] = max(op["skip"], num(body))
                elif sname == "$project" and i <= 2:
                    op["projection"] = True
                elif sname == "$lookup" and isinstance(body, dict):
                    op["lookups"].append({"from": body.get("from"), "localField": body.get("localField"),
                                          "foreignField": body.get("foreignField"),
                                          "pipeline": "pipeline" in body})
        elif name in ("count", "distinct"):
            op["op"] = name
            op["filter"] = cmd.get("query") or {}
        elif name and name.lower() == "findandmodify":
            op["op"] = "findAndModify"
            op["filter"] = cmd.get("query") or {}
            op["sort"] = cmd.get("sort") or {}
            op["upsert"] = bool(cmd.get("upsert"))
        elif name == "update" and isinstance(cmd.get("updates"), list) and cmd["updates"]:
            u = cmd["updates"][0]
            op["op"] = "update"
            op["filter"] = u.get("q") or {}
            op["multi"] = bool(u.get("multi"))
            op["upsert"] = bool(u.get("upsert"))
        elif name == "delete" and isinstance(cmd.get("deletes"), list) and cmd["deletes"]:
            op["op"] = "delete"
            op["filter"] = cmd["deletes"][0].get("q") or {}
            op["multi"] = num(cmd["deletes"][0].get("limit")) in (0, None)
        elif name == "insert":
            op["op"] = "insert"
        else:
            op["op"] = name or typ or "command"
        if (not ns or ns.endswith(".$cmd")) and isinstance(coll, str) and cmd.get("$db"):
            op["ns"] = "%s.%s" % (cmd.get("$db"), coll)
    op["plan"] = a.get("planSummary") or ""
    op["keys"] = num(a.get("keysExamined")) or 0
    op["docs"] = num(a.get("docsExamined")) or 0
    if op["op"] == "update":
        op["nret"] = num(a.get("nMatched"))
    elif op["op"] == "delete":
        op["nret"] = num(a.get("ndeleted"))
    else:
        op["nret"] = num(a.get("nreturned"))
    op["ms"] = num(a.get("durationMillis")) if a.get("durationMillis") is not None else (num(a.get("millis")) or 0)
    op["sort_stage"] = bool(a.get("hasSortStage"))
    op["used_disk"] = bool(a.get("usedDisk"))
    op["wconf"] = num(a.get("writeConflicts")) or 0
    op["plan_ms"] = (num(a.get("planningTimeMicros")) or 0) / 1000.0
    op["replanned"] = bool(a.get("replanned"))
    op["replan_reason"] = a.get("replanReason") or ""
    op["reslen"] = num(a.get("reslen")) or 0
    op["app"] = a.get("appName") or ""
    op["err"] = a.get("errName") or (a.get("errMsg") and str(a.get("errCode", "error"))) or ""
    op["lock_ms"] = lock_wait_ms(a.get("locks"))
    st = a.get("storage") or {}
    op["read_ms"] = (num(((st.get("data") or {}).get("timeReadingMicros"))) or 0) / 1000.0
    op["queue_ms"] = queue_ms(a.get("queues"))
    op["wc_ms"] = num(a.get("waitForWriteConcernDurationMillis")) or 0
    return op


def from_log(e):
    if e.get("msg") != "Slow query":
        return None
    a = e.get("attr") or {}
    t = (e.get("t") or {}).get("$date") if isinstance(e.get("t"), dict) else None
    return normalize(a.get("command"), a.get("type"), a.get("ns") or "", a, t)


PROFILE_TYPES = {"query": "command", "command": "command", "update": "update", "remove": "remove",
                 "getmore": "getMore", "insert": "command"}


def from_profile(d):
    t = d.get("ts")
    if isinstance(t, dict):
        t = t.get("$date")
        if isinstance(t, dict):
            t = t.get("$numberLong")
    return normalize(d.get("command"), PROFILE_TYPES.get(d.get("op"), "command"), d.get("ns") or "", d,
                     str(t) if t else None)


def read_inputs(paths):
    ops, notes, stats = [], [], {"log_lines": 0, "profile_docs": 0, "legacy": 0}
    for p in paths:
        try:
            fh = open_text(p)
        except (IOError, OSError) as e:
            raise SystemExit("Cannot read %s: %s" % (p, e))
        with fh:
            text = fh.read()
        s = text.lstrip()
        docs = None
        if s.startswith("["):
            try:
                docs = json.loads(s)
            except ValueError:
                docs = None
        if isinstance(docs, list):
            for d in docs:
                if isinstance(d, dict) and "op" in d and ("millis" in d or "durationMillis" in d):
                    stats["profile_docs"] += 1
                    ops.append(from_profile(d))
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("{"):
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(e, dict):
                    continue
                if "t" in e and "msg" in e:
                    stats["log_lines"] += 1
                    o = from_log(e)
                    if o:
                        ops.append(o)
                elif "op" in e and "ns" in e and ("millis" in e or "durationMillis" in e):
                    stats["profile_docs"] += 1
                    ops.append(from_profile(e))
            elif LEGACY_RE.match(line):
                stats["legacy"] += 1
    return ops, stats


# ------------------------------------------------------------------ indexes file

def read_indexes(path):
    try:
        with open_text(path) as fh:
            data = json.load(fh)
    except (IOError, OSError, ValueError) as e:
        raise SystemExit("Cannot read the indexes file %s: %s" % (path, e))
    out = {}

    def add(coll, idx):
        if not isinstance(idx, dict) or not isinstance(idx.get("key"), dict):
            return
        keys = []
        for k, v in idx["key"].items():
            d = num(v)
            keys.append((k, int(d) if d is not None else v))
        out.setdefault(coll, []).append({"name": idx.get("name") or render_keys(keys), "keys": keys,
                                         "special": any(x in idx for x in ("unique", "expireAfterSeconds",
                                                                          "partialFilterExpression", "sparse",
                                                                          "collation")),
                                         "ttl": "expireAfterSeconds" in idx})
    if isinstance(data, dict):
        for coll, lst in data.items():
            for idx in lst if isinstance(lst, list) else []:
                add(coll.split(".", 1)[-1], idx)
    elif isinstance(data, list):
        for idx in data:
            if isinstance(idx, dict) and idx.get("ns"):
                add(str(idx["ns"]).split(".", 1)[-1], idx)
    if not out:
        raise SystemExit("No indexes found in %s. Expected {\"collection\": [getIndexes() output], ...}." % path)
    return out


def coll_of(ns):
    return ns.split(".", 1)[-1] if ns else ns


def find_index(indexes, coll, keys):
    for idx in (indexes or {}).get(coll, []):
        if is_prefix(keys, idx["keys"]):
            return idx
    return None


# ------------------------------------------------------------------ grouping and analysis

def group_ops(ops):
    groups = OrderedDict()
    for o in ops:
        key = (o["ns"], o["op"], render(shape(o["filter"])), render(o["sort"]) if o["sort"] else "",
               " ".join(o["stages"]), o["skip"] >= 1000)
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"ns": o["ns"], "op": o["op"], "filter": render(shape(o["filter"])),
                               "sort": render(o["sort"]) if o["sort"] else "", "stages": o["stages"],
                               "runs": 0, "getmores": 0, "ms": 0, "max_ms": 0, "keys": 0, "docs": 0, "nret": 0,
                               "nret_known": True, "plans": Counter(), "sort_stage": 0, "used_disk": 0,
                               "wconf": 0, "plan_ms": 0.0, "replanned": 0, "reasons": Counter(), "reslen": 0,
                               "apps": Counter(), "errs": Counter(), "lock_ms": 0.0, "read_ms": 0.0,
                               "queue_ms": 0.0, "wc_ms": 0.0, "skip": 0, "projection": False, "limit": None,
                               "first": None, "last": None, "sample": o, "multi": False, "upsert": False}
        g["runs"] += 0 if o["getmore"] else 1
        g["getmores"] += 1 if o["getmore"] else 0
        g["ms"] += o["ms"]
        if o["ms"] >= g["max_ms"]:
            g["max_ms"] = o["ms"]
            g["sample"] = o
        g["keys"] += o["keys"]
        g["docs"] += o["docs"]
        if o["nret"] is None:
            g["nret_known"] = False
        else:
            g["nret"] += o["nret"]
        if o["plan"]:
            g["plans"][o["plan"]] += 1
        g["sort_stage"] += o["sort_stage"]
        g["used_disk"] += o["used_disk"]
        g["wconf"] += o["wconf"]
        g["plan_ms"] += o["plan_ms"]
        if o["replanned"]:
            g["replanned"] += 1
            g["reasons"][o["replan_reason"][:120]] += 1
        g["reslen"] += o["reslen"]
        if o["app"]:
            g["apps"][o["app"]] += 1
        if o["err"]:
            g["errs"][o["err"]] += 1
        for k in ("lock_ms", "read_ms", "queue_ms", "wc_ms"):
            g[k] += o[k]
        g["skip"] = max(g["skip"], o["skip"])
        g["projection"] = g["projection"] or o["projection"]
        g["limit"] = o["limit"] if o["limit"] is not None else g["limit"]
        g["multi"] = g["multi"] or o["multi"]
        g["upsert"] = g["upsert"] or o["upsert"]
        if o["t"]:
            g["first"] = min(g["first"], o["t"]) if g["first"] else o["t"]
            g["last"] = max(g["last"], o["t"]) if g["last"] else o["t"]
    for g in groups.values():
        g["execs"] = max(1, g["runs"] + g["getmores"])
        g["runs"] = max(g["runs"], 1 if g["getmores"] else 0)
    return sorted(groups.values(), key=lambda g: -g["ms"])


def label(g):
    s = "%s %s %s" % (g["ns"], g["op"], g["filter"] if g["filter"] != "{}" else "(no filter)")
    if g["sort"]:
        s += " sort %s" % g["sort"]
    if g["stages"]:
        s += " [%s]" % " ".join(g["stages"])
    return s


def stats_line(g):
    parts = ["%s run%s" % (fmt_n(g["runs"]), "" if g["runs"] == 1 else "s")]
    if g["getmores"]:
        parts.append("%s getMore" % fmt_n(g["getmores"]))
    parts.append("%s in total" % fmt_ms(g["ms"]))
    parts.append("avg %s, max %s" % (fmt_ms(g["ms"] / g["execs"]), fmt_ms(g["max_ms"])))
    ex = max(g["keys"], g["docs"])
    if ex:
        parts.append("%s keys / %s docs examined per run" % (fmt_n(g["keys"] / g["execs"]),
                                                            fmt_n(g["docs"] / g["execs"])))
    if g["nret_known"] and returned_comparable(g):
        parts.append("%s %s per run" % (fmt_n(g["nret"] / g["execs"]),
                                         "matched" if g["op"] in ("update", "delete") else "returned"))
    return ", ".join(parts)


def returned_comparable(g):
    if g["op"] in ("find", "update", "delete", "findAndModify"):
        return True
    if g["op"] == "aggregate":
        return not (set(g["stages"]) & GROUPING)
    return False


def create_index(ns, keys, opts=None):
    coll = coll_of(ns)
    return "db.getCollection(%s).createIndex(%s%s)" % (json.dumps(coll), render_keys(keys),
                                                        (", " + opts) if opts else "")


class Findings(object):
    def __init__(self):
        self.items = []

    def add(self, severity, kind, g, title, why, fix, cmds=None):
        self.items.append({"severity": severity, "kind": kind, "ns": g["ns"] if g else "",
                           "shape": label(g) if g else "", "stats": stats_line(g) if g else "",
                           "total_ms": g["ms"] if g else 0, "title": title, "why": why,
                           "fix": list(fix), "commands": list(cmds or [])})


def analyze_group(g, indexes, rep):
    o = g["sample"]
    cls = classify(o["filter"])
    sort = sort_keys(o["sort"])
    execs = g["execs"]
    docs_run = g["docs"] / execs
    keys_run = g["keys"] / execs
    examined_run = max(docs_run, keys_run)
    collscan = any("COLLSCAN" in p for p in g["plans"])
    used = []
    for p, _ in g["plans"].most_common():
        used = parse_plan_indexes(p)
        if used:
            break
    used_idx = used[0] if used else []
    sugg = suggest_index(cls, sort)
    coll = coll_of(g["ns"])
    covered_sort = False
    ratio = None
    if g["nret_known"] and returned_comparable(g):
        ratio = (g["docs"] if g["docs"] else g["keys"]) / max(g["nret"], 1)
    if g["op"] == "insert":
        sugg = []

    ttl_field = None
    if g["op"] == "delete" and g["multi"] and len(cls["rng"]) == 1 and not cls["eq"] and \
            DATE_HINT.search(cls["rng"][0]) and not [i for i in (indexes or {}).get(coll, []) if i["ttl"]]:
        ttl_field = cls["rng"][0]
    # 1. no index
    if collscan and docs_run >= 1000 and ttl_field:
        sev = "error" if docs_run >= 10000 or g["ms"] >= 60000 else "warning"
        rep.add(sev, "ttl", g, "Deleting expired %s documents scans the whole collection" % coll,
                "A job deletes by %s < now with no index: each run reads about %s documents to delete %s." % (
                    ttl_field, fmt_n(docs_run), fmt_n(g["nret"] / execs) if g["nret_known"] else "some"),
                ["Create a TTL index on %s: MongoDB then removes expired documents in the background, in small "
                 "batches, and the cleanup job can go. Use expireAfterSeconds: 0 if %s holds the expiry time, or "
                 "the lifetime in seconds if it holds the creation time." % (ttl_field, ttl_field),
                 "Until the job is removed, the same index also makes its query fast."],
                [create_index(g["ns"], [(ttl_field, 1)], "{ expireAfterSeconds: 0 }")])
    elif collscan and docs_run >= 1000 and g["op"] != "insert":
        sev = "error" if docs_run >= 10000 or g["ms"] >= 60000 else "warning"
        if not sugg and not cls["flags"] and not cls["bad_regex"] and not cls["geo"]:
            rep.add("warning", "full_scan", g, "%s.%s %s reads the whole collection (no filter)" % (
                g["ns"].split(".")[0], coll, g["op"]),
                "Every run reads about %s documents. No index can help a query that asks for everything." %
                fmt_n(docs_run),
                ["If an app screen runs it, add a filter and a limit, or a projection with only the fields needed.",
                 "If it is a report or export, run it on a secondary (readPreference secondaryPreferred) or "
                 "off-peak, or keep a summary collection updated as data arrives."])
        elif sugg:
            existing = find_index(indexes, coll, sugg)
            if existing:
                rep.add(sev, "index_not_used", g, "An index on these fields exists on %s but the query scanned "
                        "the collection" % coll,
                        "Index %s covers the query's fields, yet the plan was COLLSCAN (%s documents per run)." % (
                            existing["name"], fmt_n(docs_run)),
                        ["If the index was created after these log lines, check newer logs first.",
                         "Check the values' types match what is stored (a string \"123\" does not match the "
                         "number 123), and that the query uses the index's collation.",
                         "Run the query with .explain(\"executionStats\") to see the rejected plans; if the "
                         "planner picks badly, clear the plan cache or add .hint().",
                         "For $or, every branch needs its own index, or the whole query scans."],
                        ["db.getCollection(%s).getPlanCache().clear()" % json.dumps(coll)])
            else:
                why = "COLLSCAN: each run reads about %s documents%s%s." % (
                    fmt_n(docs_run), " to %s %s" % ("match" if g["op"] in ("update", "delete") else "return",
                                         fmt_n(g["nret"] / execs)) if ratio is not None else "",
                    ", then sorts them in memory" if g["sort_stage"] else "")
                fix = ["Create the index below: equality fields first, then the sort, then ranges (the ESR "
                       "rule). Build it at a quiet time; on a replica set it builds on every member."]
                if sort:
                    covered_sort = True
                if cls["neg"]:
                    fix.append("%s uses $ne/$nin/$not, which still matches most of the index; it is placed "
                               "last." % ", ".join(cls["neg"]))
                if g["upsert"]:
                    fix.append("This is an upsert: without a unique index on these fields, two concurrent "
                               "upserts can insert duplicates. Make the index unique if the fields identify "
                               "one document.")
                rep.add(sev, "no_index", g, "No index for %s %s on %s" % (g["op"], g["filter"], coll), why, fix,
                        [create_index(g["ns"], sugg)])
    # 2. index not selective / wrong order
    elif used_idx and sugg and examined_run >= 1000 and not same_fields(sugg, used_idx) and \
            not is_prefix(sugg, used_idx) and (
                (ratio is not None and ratio >= 10) or
                (ratio is None and examined_run >= 10000 and
                 [k for k in cls["eq"] if k not in [x for x, _ in used_idx]])):
        if ratio is None:
            sev = "error" if examined_run >= 100000 else "warning"
        else:
            sev = "error" if ratio >= 100 and examined_run >= 10000 else "warning"
        what = "keys" if keys_run > docs_run * 3 else "documents"
        existing = find_index(indexes, coll, sugg)
        fix = ["Create an index that matches the whole query (ESR order). Afterwards check with "
               "$indexStats whether %s is still used; drop it if nothing needs it." % render_keys(used_idx)]
        if existing:
            fix = ["Index %s already matches; the planner chose %s. Clear the plan cache or add "
                   ".hint(%s)." % (existing["name"], render_keys(used_idx), render_keys(existing["keys"]))]
        if what == "keys":
            fix.append("Many index keys are read for few documents: a range or sort field comes before an "
                       "equality field in the index.")
        if sort:
            covered_sort = True
        if ratio is None:
            title = "Index %s on %s leaves out %s; each run examines %s %s" % (
                render_keys(used_idx), coll, ", ".join(k for k in cls["eq"] if k not in [x for x, _ in used_idx]),
                fmt_n(examined_run), what)
        else:
            title = "Index %s reads %s %s per %s on %s" % (
                render_keys(used_idx), fmt_n(ratio), what,
                "document returned" if g["op"] not in ("update", "delete") else "document matched", coll)
        rep.add(sev, "weak_index", g, title,
                "The index narrows the search by %s only; the other filter fields (%s) are checked document "
                "by document." % (", ".join(k for k, _ in used_idx),
                                  ", ".join(k for k, _ in sugg if k not in [x for x, _ in used_idx]) or "-"),
                fix, [] if existing else [create_index(g["ns"], sugg)])
    # 3. in-memory sort
    if g["sort_stage"] and sort and not covered_sort:
        sev = "error" if g["used_disk"] or any("MemoryLimit" in e for e in g["errs"]) else "warning"
        keys = suggest_index(cls, sort)
        rep.add(sev, "memory_sort", g, "%s sorts %s in memory (%d of %d runs)" % (coll, g["sort"], g["sort_stage"],
                                                                                 g["runs"] or execs),
                "No index returns documents in %s order%s, so MongoDB loads every match and sorts it; "
                "the limit applies only afterwards." % (g["sort"], " after the equality filter" if cls["eq"] else ""),
                ["Index the equality fields, then the sort fields in the same direction (or all reversed)."],
                [create_index(g["ns"], keys)])
    elif g["used_disk"] and not sort:
        rep.add("warning", "spill", g, "Aggregation on %s spilled to disk (%d runs)" % (coll, g["used_disk"]),
                "A $group or $sort stage passed the 100 MB memory limit and wrote temporary files.",
                ["Start the pipeline with a selective $match on indexed fields and $project only the fields "
                 "needed, so fewer and smaller documents reach $group/$sort."])
    # 4. regex, $where, $expr, negation
    for f, pat, opts in cls["bad_regex"]:
        rep.add("warning", "regex", g, "Regex /%s/%s on %s.%s cannot use an index well" % (pat, opts, coll, f),
                "Only a case-sensitive regex anchored with ^ can use index bounds; this one reads every index "
                "key or document.",
                ["For prefix search, anchor it: /^%s/ (case-sensitive)." % pat.lstrip("^"),
                 "For case-insensitive search, store a lowercased copy of %s, index it, and query /^prefix/ on "
                 "it; or use an index with a case-insensitive collation and equality." % f,
                 "For word search inside text, use a text index or Atlas Search instead of a regex."])
    if "$where" in cls["flags"] or "$function" in cls["flags"]:
        rep.add("warning", "where", g, "JavaScript ($where/$function) in the filter on %s" % coll,
                "JavaScript runs for every candidate document and cannot use an index.",
                ["Rewrite it with query operators or $expr on indexed fields."])
    elif "$expr" in cls["flags"] and collscan:
        rep.add("warning", "expr", g, "$expr filter on %s scans the collection" % coll,
                "$expr comparing two fields of the same document cannot use an index.",
                ["Store the comparison result in a field when writing (e.g. isLowStock: true) and index it."])
    if cls["neg"] and not collscan:
        rep.add("info", "negation", g, "%s on %s uses $ne/$nin/$not" % (", ".join(cls["neg"]), coll),
                "Negations match most of an index, so they rarely narrow a query.",
                ["Query the values you want ($in) rather than the ones you don't, if the list is short."])
    # 5. skip pagination
    if g["skip"] >= 1000:
        rep.add("warning", "skip", g, "Pagination with skip(%s) on %s" % (fmt_n(g["skip"]), coll),
                "skip still reads and discards every skipped document; deep pages get slower page by page.",
                ["Page by range instead: sort by a unique key (e.g. {createdAt: -1, _id: -1}) and ask for the "
                 "next page with {createdAt: {$lt: last.createdAt}} (plus _id to break ties), with limit."])
    # 6. big results
    avg_len = g["reslen"] / execs
    if g["op"] == "find" and not g["projection"] and avg_len >= 1048576:
        rep.add("warning", "big_result", g, "%s find returns %.1f MB per run without a projection" % (
            coll, avg_len / 1048576.0), "Whole documents travel over the network and are decoded by the driver.",
                ["Add a projection with only the fields the caller uses, and a limit."])
    elif g["op"] == "find" and g["nret_known"] and g["nret"] / execs >= 5000 and not g["limit"]:
        rep.add("warning", "big_result", g, "%s find returns %s documents per run with no limit" % (
            coll, fmt_n(g["nret"] / execs)), "Large unbounded reads tie up the server and the client.",
                ["Add a limit and paginate, or process in batches on a secondary."])
    # 7. $lookup
    for lk in (o.get("lookups") or []):
        if lk["pipeline"] and not lk["foreignField"]:
            rep.add("info", "lookup", g, "$lookup into %s uses a sub-pipeline" % lk["from"],
                    "A sub-pipeline runs once per input document; it is fast only if its first $match uses an "
                    "index on %s." % lk["from"],
                    ["Make the sub-pipeline's first stage {$match: {$expr: {$eq: [\"$field\", \"$$var\"]}}} on "
                     "an indexed field, or use localField/foreignField."])
            continue
        if not lk["foreignField"] or not lk["from"]:
            continue
        idx = find_index(indexes, lk["from"], [(lk["foreignField"], 1)]) if indexes else None
        if indexes and not idx and lk["foreignField"] != "_id":
            rep.add("error" if g["ms"] >= 10000 else "warning", "lookup", g,
                    "$lookup on %s.%s has no index" % (lk["from"], lk["foreignField"]),
                    "For every input document, $lookup searches %s by %s; without an index each search scans "
                    "the collection." % (lk["from"], lk["foreignField"]),
                    ["Index the foreignField."], [create_index("x." + lk["from"], [(lk["foreignField"], 1)])])
        elif not indexes and lk["foreignField"] != "_id" and g["ms"] >= 1000:
            rep.add("info", "lookup", g, "Check that %s.%s is indexed ($lookup)" % (lk["from"], lk["foreignField"]),
                    "The log does not show the plan of the looked-up collection. Pass --indexes to check it.",
                    [], [create_index("x." + lk["from"], [(lk["foreignField"], 1)])])
    if g["op"] == "aggregate" and g["stages"] and g["stages"][0] not in ("$match", "$geoNear", "$search",
                                                                       "$sort", "$limit", "$vectorSearch",
                                                                       "$searchMeta") and collscan:
        rep.add("warning", "pipeline_order", g, "Pipeline on %s starts with %s" % (coll, g["stages"][0]),
                "The whole collection flows through %s before anything filters it." % g["stages"][0],
                ["Put a $match on indexed fields first, and filter on looked-up fields only after $lookup."])
    # 8. TTL candidate that is already indexed
    if ttl_field and not (collscan and docs_run >= 1000):
        rep.add("info", "ttl", g, "Deleting expired %s documents with a query" % coll,
                "A job deletes by %s < now. A TTL index removes expired documents in the background, in small "
                "batches." % ttl_field,
                ["If %s holds the expiry time, use expireAfterSeconds: 0; if it holds the creation time, use "
                 "the lifetime in seconds. Then remove the cleanup job." % ttl_field],
                [create_index(g["ns"], [(ttl_field, 1)], "{ expireAfterSeconds: 0 }")])
    # 9. waits
    if g["lock_ms"] >= 100 and g["lock_ms"] >= 0.5 * g["ms"]:
        rep.add("warning", "locks", g, "%s spent %d%% of its time waiting for locks" % (
            coll, 100 * g["lock_ms"] / max(g["ms"], 1)),
                "The operation itself was not slow; something else held a lock (%s waited in total)." %
                fmt_ms(g["lock_ms"]),
                ["Look at what ran at the same time: long multi-document updates or deletes, index builds, "
                 "collMod, compact, or a long transaction. Those are the fix, not this query."])
    if g["read_ms"] >= 100 and g["read_ms"] >= 0.5 * g["ms"]:
        rep.add("warning", "disk", g, "%s spent %d%% of its time reading from disk" % (
            coll, 100 * g["read_ms"] / max(g["ms"], 1)),
                "The data was not in the WiredTiger cache, so it was read from disk (%s in total)." %
                fmt_ms(g["read_ms"]),
                ["If the query reads many documents, fix its index first: fewer documents read means less disk.",
                 "Otherwise the working set is larger than the cache (about 50% of RAM minus 1 GB by default): "
                 "check db.serverStatus().wiredTiger.cache, and add RAM or archive old data."])
    if g["queue_ms"] >= 100 and g["queue_ms"] >= 0.3 * g["ms"]:
        rep.add("warning", "tickets", g, "%s waited %d%% of its time for an execution ticket" % (
            coll, 100 * g["queue_ms"] / max(g["ms"], 1)),
                "All read or write tickets were busy: the server was saturated by other operations.",
                ["Fix the heaviest query shapes in this report first; they hold the tickets."])
    if g["wc_ms"] >= 100 and g["wc_ms"] >= 0.5 * g["ms"]:
        rep.add("warning", "write_concern", g, "%s writes waited for write concern (%d%% of their time)" % (
            coll, 100 * g["wc_ms"] / max(g["ms"], 1)),
                "The write was done; acknowledging it waited for secondaries (w: \"majority\").",
                ["Check replication lag: rs.printSecondaryReplicationInfo(). Lagging secondaries (slow disk, "
                 "network, a secondary doing heavy reads) are the fix."])
    if g["wconf"] >= 100 or (g["wconf"] / execs >= 5 and g["wconf"] >= 10):
        rep.add("warning", "write_conflicts", g, "%s write conflicts on %s" % (fmt_n(g["wconf"]), coll),
                "Many operations updated the same documents at the same time and were retried.",
                ["Look for a hot document (a shared counter, a stock row updated by every order). Split it "
                 "(one counter document per day or per shard key value), or update with $inc instead of "
                 "read-modify-write.",
                 "Keep transactions short so they hold the documents for less time."])
    if g["plan_ms"] >= 50 and g["plan_ms"] >= 0.3 * g["ms"]:
        rep.add("info", "planning", g, "Query planning took %d%% of the time on %s" % (
            100 * g["plan_ms"] / max(g["ms"], 1), coll),
                "Many candidate indexes were tried before one was chosen.",
                ["Drop indexes that are prefixes of others, and consider .hint() for this shape."])
    if g["replanned"]:
        reason = g["reasons"].most_common(1)[0][0] if g["reasons"] else ""
        rep.add("info", "replanned", g, "Plan replanned %d times on %s" % (g["replanned"], coll),
                "The cached plan stopped being good for some values%s." % (": " + reason if reason else ""),
                ["Values with very different selectivity share one cached plan. An index matching the whole "
                 "query (ESR) usually makes the choice stable; otherwise .hint() it."])
    # 10. errors
    for err, n in g["errs"].items():
        if err in ("MaxTimeMSExpired", "ExceededTimeLimit"):
            rep.add("warning", "timeout", g, "%s operations hit maxTimeMS on %s" % (fmt_n(n), coll),
                    "They were cut off by their time limit; the user saw an error.",
                    ["Fix the cause listed for this shape; raising maxTimeMS only hides it."])
        elif "MemoryLimit" in err:
            rep.add("error", "memory_limit", g, "%s operations failed: sort or group over 100 MB on %s" % (
                fmt_n(n), coll), "%s: disk use was not allowed." % err,
                    ["Index the sort (see above), or pass allowDiskUse: true to the aggregate/find."])


def check_indexes(indexes, rep):
    for coll, lst in sorted((indexes or {}).items()):
        for a in lst:
            if a["keys"] == [("_id", 1)] or a["special"]:
                continue
            for b in lst:
                if b is a or len(b["keys"]) <= len(a["keys"]):
                    continue
                if is_prefix(a["keys"], b["keys"]):
                    rep.items.append({"severity": "info", "kind": "redundant_index", "ns": coll, "shape": "",
                                      "stats": "", "total_ms": 0,
                                      "title": "Index %s on %s is a prefix of %s" % (a["name"], coll, b["name"]),
                                      "why": "Every query that can use %s can use %s; the extra index costs "
                                             "memory and slows every write." % (a["name"], b["name"]),
                                      "fix": ["Check $indexStats first; then hide it "
                                              "(db.getCollection(%s).hideIndex(%s)) for a week and drop it if "
                                              "nothing slows down." % (json.dumps(coll), json.dumps(a["name"]))],
                                      "commands": []})
                    break
        if len(lst) > 15:
            rep.items.append({"severity": "info", "kind": "many_indexes", "ns": coll, "shape": "", "stats": "",
                              "total_ms": 0, "title": "%s has %d indexes" % (coll, len(lst)),
                              "why": "Every insert and update maintains every index.",
                              "fix": ["Use $indexStats to find indexes with no accesses and drop them."],
                              "commands": []})


def analyze(ops, stats, indexes=None):
    groups = group_ops(ops)
    rep = Findings()
    for g in groups:
        analyze_group(g, indexes, rep)
    if indexes:
        check_indexes(indexes, rep)
    rep.items.sort(key=lambda f: (SEV_ORDER[f["severity"]], -f["total_ms"]))
    total_ms = sum(o["ms"] for o in ops)
    ts = [o["t"] for o in ops if o["t"]]
    problems = [f for f in rep.items if f["severity"] in ("error", "warning")]
    if problems:
        f = problems[0]
        more = len(problems) - 1
        verdict = "%s - %s%s" % (f["title"], f["stats"].split(", avg")[0] if f["stats"] else "",
                                 " (and %d more problem%s)" % (more, "s" if more > 1 else "") if more else "")
    elif ops:
        verdict = "No index or query problem found in %s slow operations" % fmt_n(len(ops))
    else:
        verdict = "No slow operations in the input"
    return {"verdict": verdict,
            "summary": {"slow_ops": len(ops), "shapes": len(groups), "total_ms": total_ms,
                        "first": min(ts) if ts else None, "last": max(ts) if ts else None,
                        "log_lines": stats["log_lines"], "profile_docs": stats["profile_docs"],
                        "collections": len(set(o["ns"] for o in ops))},
            "groups": [{"shape": label(g), "ns": g["ns"], "op": g["op"], "filter": g["filter"], "sort": g["sort"],
                        "runs": g["runs"], "getmores": g["getmores"], "total_ms": g["ms"],
                        "avg_ms": round(g["ms"] / g["execs"], 1), "max_ms": g["max_ms"],
                        "keys_examined": g["keys"], "docs_examined": g["docs"],
                        "returned": g["nret"] if g["nret_known"] else None,
                        "plans": dict(g["plans"]), "apps": dict(g["apps"]), "first": g["first"],
                        "last": g["last"]} for g in groups],
            "findings": rep.items}


# ------------------------------------------------------------------ output

def to_markdown(res, top):
    s = res["summary"]
    out = ["# MongoDB slow query report", "", "**Verdict:** %s" % res["verdict"], ""]
    span = " from %s to %s" % (s["first"], s["last"]) if s["first"] else ""
    out.append("%s slow operation%s in %s query shape%s on %d collection%s, %s in total%s." % (
        fmt_n(s["slow_ops"]), "" if s["slow_ops"] == 1 else "s", fmt_n(s["shapes"]), "" if s["shapes"] == 1 else "s",
        s["collections"], "" if s["collections"] == 1 else "s", fmt_ms(s["total_ms"]), span))
    out.append("")
    if res["groups"]:
        out += ["## Slowest query shapes", "",
                "| # | Query shape | Runs | Total | Avg | Docs examined / returned | Plan |",
                "|---|---|---:|---:|---:|---:|---|"]
        for i, g in enumerate(res["groups"][:top], 1):
            ret = g["returned"]
            execs = max(1, g["runs"] + g["getmores"])
            ex = max(g["docs_examined"], g["keys_examined"])
            ratio = ("%s / %s" % (fmt_n(ex / execs), fmt_n(ret / execs))) if ret is not None else \
                fmt_n(ex / execs) + " / -"
            plan = max(g["plans"].items(), key=lambda x: x[1])[0] if g["plans"] else "-"
            out.append("| %d | `%s` | %s | %s | %s | %s | %s |" % (
                i, g["shape"].replace("|", "/"), fmt_n(g["runs"]), fmt_ms(g["total_ms"]), fmt_ms(g["avg_ms"]),
                ratio, plan.replace("|", "/")[:60]))
        if len(res["groups"]) > top:
            out.append("")
            out.append("%d more shapes in --json." % (len(res["groups"]) - top))
        out.append("")
    if res["findings"]:
        out += ["## Findings", ""]
        for n, f in enumerate(res["findings"], 1):
            out += ["### %d. %s (%s)" % (n, f["title"], f["severity"]), ""]
            if f["shape"]:
                out += ["`%s`" % f["shape"], "", f["stats"] + ".", ""]
            if f["why"]:
                out += [f["why"], ""]
            if f["fix"]:
                out.append("**Fix:**")
                out.append("")
                for i, x in enumerate(f["fix"], 1):
                    out.append("%d. %s" % (i, x))
                out.append("")
            if f["commands"]:
                out += ["```js"] + f["commands"] + ["```", ""]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Find what makes MongoDB slow from mongod logs or a profiler export.")
    ap.add_argument("files", nargs="+", help="mongod log (JSON, 4.4+, may be .gz) or system.profile export")
    ap.add_argument("--indexes", help="JSON of getIndexes() per collection, to check suggestions and $lookup")
    ap.add_argument("--top", type=int, default=10, help="shapes in the table (default 10)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        ops, stats = read_inputs(args.files)
        indexes = read_indexes(args.indexes) if args.indexes else None
    except SystemExit as e:
        print(e.code)
        return 2
    names = ", ".join(os.path.basename(p) for p in args.files)
    if not ops and not stats["log_lines"] and not stats["profile_docs"]:
        if stats["legacy"]:
            print("%s looks like a MongoDB 4.2 or older text log, which this tool does not read. Enable the "
                  "profiler and export it instead: db.setProfilingLevel(1, { slowms: 100 }) in the shell, then "
                  "mongoexport --db=<db> --collection=system.profile --out=profile.json" % names)
        else:
            print("Nothing recognised in %s. Pass a mongod log (MongoDB 4.4+, JSON lines, plain or .gz) or a "
                  "system.profile export as JSON." % names)
        return 2
    res = analyze(ops, stats, indexes)
    if args.json:
        print(json.dumps(res, indent=2, default=str))
    else:
        if not ops:
            print("# MongoDB slow query report\n\n**Verdict:** No slow operations in %s (%s log lines read). "
                  "Lower the threshold with db.setProfilingLevel(0, { slowms: 50 }) to log more." % (
                      names, fmt_n(stats["log_lines"])))
        else:
            print(to_markdown(res, args.top))
    return 1 if any(f["severity"] in ("error", "warning") for f in res["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
