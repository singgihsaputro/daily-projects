#!/usr/bin/env python3
"""Explain why an Elasticsearch or OpenSearch cluster is red or yellow.

Reads saved API output - GET _cluster/health, _cluster/allocation/explain,
_cat/shards, _cat/allocation, _cat/indices, _cat/nodes, _cluster/settings and
<index>/_settings - from files (several outputs per file are fine when each one
starts with its request line, as Kibana Dev Tools shows them). Names the cause
of each unassigned shard and the fix. Standard library only; it never connects
to the cluster.
"""
import argparse
import json
import os
import re
import sys

DATA_ROLES = set("dhwcfs")          # data, hot, warm, cold, frozen, content
REASONS = {"INDEX_CREATED", "CLUSTER_RECOVERED", "INDEX_REOPENED", "DANGLING_INDEX_IMPORTED",
           "NEW_INDEX_RESTORED", "EXISTING_INDEX_RESTORED", "REPLICA_ADDED", "ALLOCATION_FAILED",
           "NODE_LEFT", "REROUTE_CANCELLED", "REINITIALIZED", "REALLOCATED_REPLICA", "PRIMARY_FAILED",
           "FORCED_EMPTY_PRIMARY", "MANUAL_ALLOCATION", "NODE_RESTARTING", "UNPROMOTABLE_REPLICA",
           "RESHARD_ADDED"}
STATES = {"STARTED", "UNASSIGNED", "INITIALIZING", "RELOCATING"}
REQUEST_LINE = re.compile(r"^\s*(?:#\s*)?(?:GET|POST|curl)\b.*$", re.M)
DEFAULT_WATERMARKS = {"low": 85.0, "high": 90.0, "flood_stage": 95.0}


# ---------------------------------------------------------------- input

def split_sections(text):
    """Split pasted output on request lines (GET ..., curl ...); keep the request as a hint."""
    marks = list(REQUEST_LINE.finditer(text))
    if not marks:
        return [("", text)]
    out = []
    if text[:marks[0].start()].strip():
        out.append(("", text[:marks[0].start()]))
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        out.append((m.group(0).strip(), text[m.end():end]))
    return out


def flatten(d, prefix=""):
    flat = {}
    for k, v in d.items():
        key = prefix + "." + k if prefix else k
        if isinstance(v, dict):
            flat.update(flatten(v, key))
        else:
            flat[key] = v
    return flat


def table(body):
    lines = [ln for ln in body.splitlines() if ln.strip()]
    if not lines:
        return [], []
    return lines[0].split(), [ln.split() for ln in lines[1:]]


def classify(hint, body):
    """Return (kind, parsed) for one section, or (None, None)."""
    s = body.strip()
    if not s:
        return None, None
    if s[0] in "{[":
        try:
            data = json.loads(s)
        except ValueError:
            return None, None
        if isinstance(data, list):
            if data and all(isinstance(x, dict) and "current_state" in x for x in data):
                return "explain", data
            return None, None
        if "current_state" in data and "index" in data:
            return "explain", [data]
        if "status" in data and "number_of_nodes" in data:
            return "health", data
        if "persistent" in data or "transient" in data:
            merged = {}
            for part in ("defaults", "persistent", "transient"):
                merged.update(flatten(data.get(part) or {}))
            return "settings", merged
        if data and all(isinstance(v, dict) and "settings" in v for v in data.values()):
            return "index_settings", {k: flatten(v["settings"]) for k, v in data.items()}
        return None, None
    head = s.splitlines()[0].split()
    low = [h.lower() for h in head]
    if "prirep" in low or "p/r" in low:
        return "cat_shards", table(s)
    if "disk.percent" in low:
        return "cat_allocation", table(s)
    if "pri" in low and "rep" in low and "index" in low:
        return "cat_indices", table(s)
    if "node.role" in low or ("name" in low and ("master" in low or "heap.percent" in low)):
        return "cat_nodes", table(s)
    rows = [ln.split() for ln in s.splitlines() if ln.strip()]
    if rows and all(len(r) >= 4 and r[2] in ("p", "r") and r[3] in STATES for r in rows):
        hdr = ["index", "shard", "prirep", "state", "docs", "store", "ip", "node"]
        return "cat_shards", (hdr, rows)
    if "_cat/shards" in hint:
        return "cat_shards", table(s)
    return None, None


def load(paths, texts=None):
    got = {"explain": [], "health": None, "settings": {}, "index_settings": {}, "cat_shards": None,
           "cat_allocation": None, "cat_indices": None, "cat_nodes": None, "unknown": 0}
    chunks = list(texts or [])
    for p in paths:
        files = [os.path.join(p, f) for f in sorted(os.listdir(p))] if os.path.isdir(p) else [p]
        for f in files:
            if os.path.isfile(f):
                with open(f, encoding="utf-8", errors="replace") as fh:
                    chunks.append(fh.read())
    for text in chunks:
        for hint, body in split_sections(text):
            kind, data = classify(hint, body)
            if kind is None:
                if body.strip():
                    got["unknown"] += 1
            elif kind == "explain":
                got["explain"].extend(data)
            elif kind in ("settings", "index_settings"):
                got[kind].update(data)
            else:
                got[kind] = data
    return got


# ---------------------------------------------------------------- facts

def cat_rows(tbl):
    hdr, rows = tbl
    low = [h.lower() for h in hdr]
    return low, rows


def shards_from_cat(tbl):
    low, rows = cat_rows(tbl)
    out = []
    for r in rows:
        if len(r) < 4 or r[3] not in STATES:
            continue
        reason = next((t for t in r[4:] if t in REASONS), "")
        node = ""
        if r[3] != "UNASSIGNED" and "node" in low:
            node = r[-1]
            if r[3] == "RELOCATING" and "->" in r:
                node = r[r.index("->") - 1]
        out.append({"index": r[0], "shard": r[1], "primary": r[2] == "p", "state": r[3],
                    "reason": reason, "node": node})
    return out


def nodes_from_allocation(tbl):
    low, rows = cat_rows(tbl)
    nodes = []
    for r in rows:
        if "UNASSIGNED" in r:
            continue
        if len(r) != len(low):
            continue
        row = dict(zip(low, r))
        try:
            pct = float(row.get("disk.percent", ""))
        except ValueError:
            continue
        nodes.append({"node": row.get("node", "?"), "disk_percent": pct, "avail": row.get("disk.avail", ""),
                      "shards": row.get("shards", ""), "roles": row.get("node.role", "")})
    return nodes


def indices_from_cat(tbl):
    low, rows = cat_rows(tbl)
    out = []
    for r in rows:
        if not r:
            continue
        if r[0] in ("green", "yellow", "red"):
            row = dict(zip(low, r))
        elif r[0] in ("open", "close"):
            row = dict(zip(low[1:], r))
        else:
            continue
        try:
            rep = int(row.get("rep", ""))
        except ValueError:
            rep = None
        out.append({"index": row.get("index", "?"), "health": row.get("health", ""),
                    "status": row.get("status", ""), "rep": rep})
    return out


def data_nodes_from_cat(tbl):
    low, rows = cat_rows(tbl)
    if "node.role" not in low:
        return None
    i = low.index("node.role")
    names = []
    for r in rows:
        if len(r) == len(low) and set(r[i]) & DATA_ROLES:
            names.append(r[low.index("name")] if "name" in low else r[-1])
    return names


def pct_setting(settings, key, default):
    v = str(settings.get(key, "")).strip()
    if v.endswith("%"):
        try:
            return float(v[:-1]), True
        except ValueError:
            pass
    if re.match(r"^0?\.\d+$", v):
        return float(v) * 100, True
    if v:
        return default, False          # absolute free-space value: not comparable to disk.percent
    return default, True


# ---------------------------------------------------------------- decider knowledge

def short(text, n=220):
    text = " ".join(str(text).split())
    if len(text) <= n:
        return text
    cut = text.rfind(". ", 0, n)
    return text[:cut + 1] if cut > n // 2 else text[:n - 1] + "\u2026"


FAILURE_HINTS = [
    (r"No space left on device|disk usage exceeded|flood[ -]stage", "the disk is full",
     "Free disk on the target node first (see the disk findings)."),
    (r"CircuitBreakingException|Data too large", "a memory circuit breaker tripped (heap pressure)",
     "Check heap use (GET _nodes/stats/breaker): slow recoveries down (indices.recovery.max_bytes_per_sec, "
     "cluster.routing.allocation.node_concurrent_recoveries), reduce heavy aggregations or field data, or give the "
     "data nodes more heap (at most half the RAM, under 31 GB)."),
    (r"ShardLockObtainFailedException|obtaining shard lock", "the old copy still held the shard lock",
     "Usually clears by itself; the retry alone is often enough."),
    (r"CorruptIndexException|TranslogCorruptedException|checksum failed|corrupted", "the shard copy is corrupted",
     "For a replica, retrying rebuilds it from the primary. For a primary, restore the index from a snapshot; "
     "check the disk (SMART, dmesg) on that node."),
    (r"Too many open files", "the node ran out of file descriptors",
     "Raise the open-files limit for Elasticsearch to 65535 (LimitNOFILE in systemd, ulimit -n) and restart the node."),
    (r"NodeDisconnectedException|NodeNotConnectedException|ConnectTransportException|ReceiveTimeoutTransportException",
     "the recovery source node dropped off the network",
     "Check the network and long GC pauses between the nodes named in the error."),
    (r"MapperParsingException|IllegalArgumentException\[.*mapping", "a mapping conflict",
     "Fix the mapping or the documents that don't fit it before retrying."),
]


def failure_reason(details):
    for pat, label, fix in FAILURE_HINTS:
        if re.search(pat, details or "", re.I):
            return label, fix
    return "", ""


def failure_summary(details):
    """The innermost cause of an allocation failure, and the recovery source/target when named."""
    nested = details.split("nested: ")
    core = nested[-1] if len(nested) > 1 else details
    m = re.search(r"Recovery failed from \{([^}]+)\}.*? into \{([^}]+)\}", details)
    route = " (recovery from %s to %s)" % (m.group(1), m.group(2)) if m else ""
    return short(core, 200) + route


def shard_label(e):
    return "[%s][%s] %s" % (e.get("index", "?"), e.get("shard", "?"), "primary" if e.get("primary") else "replica")


# ---------------------------------------------------------------- analysis

def analyze(got):
    res = {"status": None, "summary": {}, "unassigned": [], "findings": [], "verdict": "", "explained": []}
    find = res["findings"]

    def add(severity, kind, title, evidence, fix):
        if any(f["kind"] == kind and f["title"] == title for f in find):
            return
        find.append({"severity": severity, "kind": kind, "title": title, "evidence": evidence, "fix": fix})

    recognised = got["health"] or got["explain"] or got["cat_shards"] or got["cat_allocation"] or got["cat_indices"] \
        or got["settings"] or got["index_settings"] or got["cat_nodes"]
    if not recognised:
        res["verdict"] = "no Elasticsearch output recognised"
        return res

    settings = got["settings"]
    health = got["health"] or {}
    res["status"] = health.get("status")
    shards = shards_from_cat(got["cat_shards"]) if got["cat_shards"] else []
    alloc_nodes = nodes_from_allocation(got["cat_allocation"]) if got["cat_allocation"] else []
    indices = indices_from_cat(got["cat_indices"]) if got["cat_indices"] else []
    data_node_names = data_nodes_from_cat(got["cat_nodes"]) if got["cat_nodes"] else None

    n_data = health.get("number_of_data_nodes")
    if n_data is None and data_node_names is not None:
        n_data = len(data_node_names)
    if n_data is None and alloc_nodes:
        n_data = len(alloc_nodes)
    s = res["summary"]
    s["data_nodes"] = n_data
    for k in ("number_of_nodes", "active_primary_shards", "active_shards", "relocating_shards", "initializing_shards",
              "unassigned_shards", "delayed_unassigned_shards", "unassigned_primary_shards"):
        if k in health:
            s[k] = health[k]

    unassigned = [x for x in shards if x["state"] == "UNASSIGNED"]
    res["unassigned"] = unassigned
    if shards:
        s.setdefault("unassigned_shards", len(unassigned))   # health counts all; _cat output may be filtered
        s["unassigned_primaries"] = sum(1 for x in unassigned if x["primary"])
        if res["status"] is None:
            res["status"] = "red" if s["unassigned_primaries"] else ("yellow" if unassigned else "green")

    # ---- cluster-level settings
    enable = str(settings.get("cluster.routing.allocation.enable", "all")).lower()
    if enable != "all":
        add("problem", "allocation_disabled", "Shard allocation is limited to '%s' cluster-wide" % enable,
            "cluster.routing.allocation.enable = %s (often left over from a rolling restart)." % enable,
            "Re-enable it: PUT _cluster/settings {\"persistent\": {\"cluster.routing.allocation.enable\": null}} "
            "(and the same under \"transient\" if it was set there).")
    for key in ("cluster.routing.allocation.exclude._name", "cluster.routing.allocation.exclude._ip",
                "cluster.routing.allocation.exclude._host"):
        if settings.get(key):
            add("info", "cluster_exclude", "Nodes excluded from allocation",
                "%s = %s. Shards are moved off these nodes and never allocated to them." % (key, settings[key]),
                "Expected while draining a node. When it's done (or if it was left over), clear it: "
                "PUT _cluster/settings {\"persistent\": {\"%s\": null}}." % key)

    # ---- index-level settings
    for idx, st in sorted(got["index_settings"].items()):
        req = {k: v for k, v in st.items() if re.match(r"index\.routing\.allocation\.(require|include|exclude)\.", k)
               and k != "index.routing.allocation.include._tier_preference" and v not in ("", None)}
        if req:
            add("warning", "index_filter", "Index %s is pinned by allocation filters" % idx,
                ", ".join("%s = %s" % kv for kv in sorted(req.items())) + ".",
                "If no node matches these, its shards can't be allocated. Remove the filter with "
                "PUT %s/_settings {\"%s\": null}, or change it to an existing node or attribute." % (idx, sorted(req)[0]))
        ie = str(st.get("index.routing.allocation.enable", "all")).lower()
        if ie != "all":
            add("problem", "index_allocation_disabled", "Allocation is limited to '%s' for index %s" % (ie, idx),
                "index.routing.allocation.enable = %s." % ie,
                "PUT %s/_settings {\"index.routing.allocation.enable\": null}." % idx)
        if str(st.get("index.blocks.read_only_allow_delete", "false")).lower() == "true":
            add("problem", "read_only_block", "Index %s is read-only after hitting the flood-stage watermark" % idx,
                "index.blocks.read_only_allow_delete = true: writes fail with "
                "\"FORBIDDEN/12/index read-only / allow delete (api)\".",
                "Free disk space first. Since 7.4 the block is lifted automatically once the node is below the high "
                "watermark; on older versions run PUT %s/_settings {\"index.blocks.read_only_allow_delete\": null}." % idx)

    # ---- disk watermarks
    low_wm, low_ok = pct_setting(settings, "cluster.routing.allocation.disk.watermark.low", DEFAULT_WATERMARKS["low"])
    high_wm, high_ok = pct_setting(settings, "cluster.routing.allocation.disk.watermark.high", DEFAULT_WATERMARKS["high"])
    flood_wm, flood_ok = pct_setting(settings, "cluster.routing.allocation.disk.watermark.flood_stage",
                                     DEFAULT_WATERMARKS["flood_stage"])
    if str(settings.get("cluster.routing.allocation.disk.threshold_enabled", "true")).lower() == "false":
        add("warning", "disk_threshold_off", "Disk watermarks are switched off",
            "cluster.routing.allocation.disk.threshold_enabled = false: nothing stops a node from filling its disk.",
            "Turn it back on (set it to null) once disk usage is under control.")
    if alloc_nodes and low_ok and high_ok and flood_ok:
        res["disk"] = alloc_nodes
        flood = [n for n in alloc_nodes if n["disk_percent"] >= flood_wm]
        high = [n for n in alloc_nodes if high_wm <= n["disk_percent"] < flood_wm]
        low = [n for n in alloc_nodes if low_wm <= n["disk_percent"] < high_wm]

        def nodes_txt(ns):
            return ", ".join("%s %d%%" % (n["node"], n["disk_percent"]) for n in ns)
        if flood:
            add("problem", "disk_flood", "%s past the flood-stage watermark (%g%%)" % (plural(len(flood), "node"), flood_wm),
                "%s. Indices with a shard there are made read-only." % nodes_txt(flood), DISK_FIX)
        if high:
            add("problem", "disk_high", "%s past the high watermark (%g%%)" % (plural(len(high), "node"), high_wm),
                "%s. Elasticsearch moves shards away from them and allocates nothing new there." % nodes_txt(high), DISK_FIX)
        if low:
            add("warning", "disk_low", "%s past the low watermark (%g%%)" % (plural(len(low), "node"), low_wm),
                "%s. No replicas (or shards of existing indices) are allocated to them." % nodes_txt(low), DISK_FIX)

    # ---- replicas vs data nodes
    if n_data:
        too_many = [i for i in indices if i["rep"] is not None and i["rep"] >= n_data and i["status"] != "close"]
        if too_many:
            names = ", ".join("%s (%d)" % (i["index"], i["rep"]) for i in too_many[:6])
            more = " and %d more" % (len(too_many) - 6) if len(too_many) > 6 else ""
            target = ",".join(i["index"] for i in too_many) if len(too_many) <= 6 else "<index>"
            add("problem", "replicas_exceed_nodes",
                "%s with more replicas than the %s can hold" % (plural(len(too_many), "index", "indices"),
                                                               plural(n_data, "data node")),
                "Replicas per index: %s%s. A replica never goes on the node that holds its primary, so these stay "
                "unassigned and the cluster stays yellow." % (names, more),
                "%s: PUT %s/_settings {\"index.number_of_replicas\": %d}, and the same in the index templates so new "
                "indices don't repeat it (or \"index.auto_expand_replicas\": \"0-1\"). Or add data nodes."
                % ("On a single-node cluster, set replicas to 0" if n_data == 1 else
                   "Lower the replicas to %d" % (n_data - 1), target, n_data - 1))

    # ---- shard count limit
    limit = settings.get("cluster.max_shards_per_node")
    try:
        per_node = int(limit) if limit is not None else 1000
    except ValueError:
        per_node = 1000
    total = None
    if "active_shards" in health:
        total = health["active_shards"] + health.get("unassigned_shards", 0)
    elif shards:
        total = len(shards)
    if total and n_data:
        cap = per_node * n_data
        if total >= 0.9 * cap:
            add("warning" if total < cap else "problem", "shard_limit",
                "%d of %d shards allowed (cluster.max_shards_per_node=%d \u00d7 %s)"
                % (total, cap, per_node, plural(n_data, "data node")),
                "Creating more indices fails with \"this action would add [...] shards, but this cluster currently has "
                "[...] maximum normal shards open\".",
                "Delete or close old indices (ILM delete phase), shrink small daily indices to fewer shards, use "
                "rollover by size instead of by day, or add data nodes. Raising the limit only postpones it.")

    # ---- allocation explain
    for e in got["explain"]:
        res["explained"].append(explain_one(e, add, find))

    # ---- what the cat output says without an explain
    if unassigned and not got["explain"]:
        by_reason = {}
        for x in unassigned:
            by_reason[x["reason"] or "unknown"] = by_reason.get(x["reason"] or "unknown", 0) + 1
        prim = [x for x in unassigned if x["primary"]]
        first = prim[0] if prim else unassigned[0]
        add("info", "need_explain", "Ask Elasticsearch why: run the allocation explain API",
            "Unassigned by reason: %s." % ", ".join("%s %d" % kv for kv in sorted(by_reason.items(), key=lambda kv: -kv[1])),
            "GET _cluster/allocation/explain {\"index\": \"%s\", \"shard\": %s, \"primary\": %s} and run this "
            "script again with its output." % (first["index"], first["shard"], "true" if first["primary"] else "false"))
    reds = sorted({x["index"] for x in unassigned if x["primary"]})
    if reds:
        add("problem", "primary_unassigned", "%s missing a primary shard (red)" % plural(len(reds), "index", "indices"),
            "%s: searches miss that data and writes to those shards fail." % ", ".join(reds[:8]),
            "Find out why with the allocation explain API for one of these primaries. Don't use "
            "allocate_empty_primary until you know the data can't come back.")
    rel = health.get("relocating_shards") or sum(1 for x in shards if x["state"] == "RELOCATING")
    init = health.get("initializing_shards") or sum(1 for x in shards if x["state"] == "INITIALIZING")
    if rel or init:
        add("info", "recovering", "%d initializing and %d relocating shards" % (init, rel),
            "The cluster is already recovering; yellow can clear by itself.",
            "Follow it with GET _cat/recovery?v&active_only=true. Recovery speed is limited by "
            "indices.recovery.max_bytes_per_sec and cluster.routing.allocation.node_concurrent_recoveries.")

    order = {"problem": 0, "warning": 1, "info": 2}
    find.sort(key=lambda f: order[f["severity"]])
    if find:
        res["verdict"] = find[0]["title"]
    elif res["status"] in ("red", "yellow"):
        res["verdict"] = "Cluster is %s; see the findings" % res["status"]
    else:
        res["verdict"] = "No allocation problem found"
    return res


DISK_FIX = ("Free space: delete or shrink old indices (an ILM delete phase stops it recurring), force-merge "
            "read-only indices with many deleted docs, add disk or data nodes. As a short-term bridge you can raise "
            "the watermarks a little (PUT _cluster/settings {\"persistent\": {\"cluster.routing.allocation.disk.watermark.low\": "
            "\"88%\", \"cluster.routing.allocation.disk.watermark.high\": \"92%\"}}) and set them back afterwards.")


def plural(n, word, many=None):
    return "%d %s" % (n, word if n == 1 else (many or word + "s"))


def explain_one(e, add, find):
    label = shard_label(e)
    state = e.get("current_state", "")
    info = e.get("unassigned_info") or {}
    can = e.get("can_allocate", "")
    out = {"shard": label, "state": state, "can_allocate": can, "reason": info.get("reason", ""), "causes": []}
    details = info.get("details", "")
    if state != "unassigned":
        remain = e.get("can_remain_on_current_node")
        if remain == "no":
            nos = [d for d in e.get("can_remain_decisions", []) if d.get("decision") == "NO"]
            add("warning", "cannot_remain", "%s must move off %s" % (label, (e.get("current_node") or {}).get("name", "its node")),
                "; ".join(short(d.get("explanation", "")) for d in nos) or "can_remain_on_current_node = no.",
                "Fix the rule it breaks (usually disk or an allocation filter); the shard moves when another node accepts it.")
        return out

    if can == "no_valid_shard_copy":
        out["causes"].append("no_valid_copy")
        add("problem", "primary_no_copy", "%s has no valid copy on any node" % label,
            short(e.get("allocate_explanation", "")) + (" Last event: %s." % short(details, 160) if details else ""),
            "Bring back the node that held it (check the nodes that left: GET _cat/nodes, the node logs, disk). "
            "If it is gone for good: restore the index from a snapshot. Last resort, when an older copy exists: "
            "POST _cluster/reroute {\"commands\": [{\"allocate_stale_primary\": {\"index\": \"%s\", \"shard\": %s, "
            "\"node\": \"<node>\", \"accept_data_loss\": true}}]}; allocate_empty_primary creates an empty shard and "
            "loses every document in it." % (e.get("index"), e.get("shard")))
        return out
    if can == "allocation_delayed":
        out["causes"].append("delayed")
        remaining = e.get("remaining_delay_in_millis")
        add("info", "delayed", "%s is waiting for its node to come back" % label,
            "Reason %s; allocation delayed by index.unassigned.node_left.delayed_timeout%s."
            % (info.get("reason", "NODE_LEFT"), " (%.0f s left)" % (remaining / 1000.0) if remaining else ""),
            "Normal after a node restart. If the node won't return, the replica is rebuilt elsewhere when the delay ends.")
        return out
    if can in ("throttled", "awaiting_info"):
        out["causes"].append(can)
        add("info", can, "%s is %s" % (label, "waiting for a recovery slot" if can == "throttled" else
                                       "waiting for shard data from the nodes"),
            short(e.get("allocate_explanation", "")),
            "Usually resolves by itself; check progress with GET _cat/recovery?v&active_only=true.")
        return out

    decisions = e.get("node_allocation_decisions") or []
    by_decider = {}
    for nd in decisions:
        for d in nd.get("deciders") or []:
            if d.get("decision") == "NO":
                by_decider.setdefault(d.get("decider", "?"), []).append((nd.get("node_name", "?"), d.get("explanation", "")))
    n_nodes = len(decisions)
    only_same = set(by_decider) == {"same_shard"}
    if only_same or (by_decider.get("same_shard") and len(by_decider["same_shard"]) == n_nodes):
        out["causes"].append("too_few_nodes")
        add("problem", "too_few_nodes", "%s has no node left to go to" % label,
            "Every data node (%d) already holds a copy of shard %s." % (n_nodes, e.get("shard")),
            "Lower index.number_of_replicas for %s, or add a data node." % e.get("index"))
        if only_same:
            return out
    holders = [n for n, _ in by_decider.get("same_shard", [])]
    kinds_found = {f["kind"] for f in find}
    for decider, hits in sorted(by_decider.items(), key=lambda kv: -len(kv[1])):
        if decider == "same_shard":
            continue
        out["causes"].append(decider)
        if decider == "enable" and kinds_found & {"allocation_disabled", "index_allocation_disabled"}:
            continue                     # the settings finding already says it
        nodes = ", ".join(n for n, _ in hits[:5]) + ("\u2026" if len(hits) > 5 else "")
        evidence = "On %s: %s" % (plural(len(hits), "node") if len(hits) > 5 else nodes, short(hits[0][1]))
        kind, title, fix = DECIDERS.get(decider, ("decider_" + decider, "Decider '%s' says no" % decider,
                                                  "Read the explanation and change the setting it names."))
        title = "%s (%s)" % (title, label)
        if decider == "max_retry":
            text = details or hits[0][1]
            why, why_fix = failure_reason(text)
            title = "%s failed to allocate 5 times and Elasticsearch stopped retrying" % label
            evidence = "Last failure: %s.%s" % (failure_summary(text), " Cause: %s." % why if why else "")
            if why_fix:
                fix = why_fix + " Then retry: POST _cluster/reroute?retry_failed=true."
        elif decider == "disk_threshold":
            frees = []
            for n, x in hits[:5]:
                m = re.search(r"actual free: \[([\d.]+)%\]", x)
                if m:
                    frees.append("%s has %s%% free" % (n, m.group(1)))
            wm = re.search(r"above the (\w+(?: stage)?) watermark cluster setting \[([^\]]+)\], having less than the "
                           r"minimum required \[([^\]]+)\]", hits[0][1])
            if frees:
                evidence = ", ".join(frees) + (
                    "; the %s watermark (%s) requires %s free." % (wm.group(1), wm.group(2), wm.group(3)) if wm else ".")
            if kinds_found & {"disk_flood", "disk_high", "disk_low"}:
                fix = "Free disk on %s or add a data node (the disk finding has the steps)." % nodes
        if holders:
            evidence += " %s already %s a copy." % (", ".join(holders), "holds" if len(holders) == 1 else "hold")
        add("problem", kind, title, evidence, fix)
    if not by_decider and can == "no":
        add("warning", "explain_no_deciders", "%s cannot be allocated" % label,
            short(e.get("allocate_explanation", "")), "Re-run the explain API with ?include_yes_decisions=true.")
    return out


DECIDERS = {
    "disk_threshold": ("disk_threshold", "Disk watermark blocks allocation",
                       "Free disk on the data nodes or add capacity; see the disk finding. " + DISK_FIX),
    "filter": ("filter", "Allocation filters rule out the nodes",
               "Check index.routing.allocation.require/include/exclude on the index (GET <index>/_settings) and "
               "cluster.routing.allocation.exclude.* in the cluster settings; set the stale one to null."),
    "awareness": ("awareness", "Allocation awareness can't place the copy",
                  "Forced awareness needs a node in every listed zone. Add a node to the missing zone, lower the "
                  "replicas, or adjust cluster.routing.allocation.awareness.force.*."),
    "shards_limit": ("shards_limit", "Per-node shard limit reached",
                     "Raise or remove index.routing.allocation.total_shards_per_node (or the cluster-wide "
                     "cluster.routing.allocation.total_shards_per_node); it must allow (primaries + replicas) / nodes, "
                     "rounded up, plus headroom for a node going down."),
    "max_retry": ("max_retry", "",
                  "Fix the cause of the last failure first, then POST _cluster/reroute?retry_failed=true. Without "
                  "the fix it fails five more times."),
    "enable": ("enable", "Allocation is disabled by a setting",
               "PUT _cluster/settings {\"persistent\": {\"cluster.routing.allocation.enable\": null}} (or the index-level "
               "index.routing.allocation.enable)."),
    "node_version": ("node_version", "Replica can't go to a node on an older version",
                     "A replica can't be placed on a node older than its primary. Finish the rolling upgrade on the "
                     "remaining nodes."),
    "replica_after_primary_active": ("replica_waits_primary", "Replica waits for its primary",
                                     "Fix the primary first; the replica follows."),
    "throttling": ("throttling", "Recoveries are throttled",
                   "Wait, or raise cluster.routing.allocation.node_concurrent_recoveries a little on fast disks."),
    "data_tier": ("data_tier", "No node in the tier the index asks for",
                  "The index's _tier_preference names tiers no node has. Give a node that role (node.roles) or change "
                  "index.routing.allocation.include._tier_preference (ILM migrate actions set it)."),
    "node_shutdown": ("node_shutdown", "Node is being shut down",
                      "A shutdown record exists for this node (GET _nodes/shutdown). Finish the restart, or delete the record."),
    "resize": ("resize", "Shrink/split source is not on one node",
               "Move a copy of every source shard to one node first (index.routing.allocation.require._name) and "
               "make the source read-only."),
    "restore_in_progress": ("restore", "Shard waits for a snapshot restore",
                            "Follow GET _cat/recovery?v; if the restore failed, delete the index and restore again."),
    "snapshot_in_progress": ("snapshot", "A snapshot of this shard is running",
                             "Wait for the snapshot to finish (GET _snapshot/_status)."),
}


# ---------------------------------------------------------------- output

def to_markdown(r, name):
    out = ["# Elasticsearch allocation report: %s" % name, ""]
    if r["verdict"] == "no Elasticsearch output recognised":
        out.append("Nothing recognised. Save the output of GET _cluster/health, GET _cluster/allocation/explain, "
                   "GET _cat/shards?v, GET _cat/allocation?v and GET _cat/indices?v (keep the ?v header row).")
        return "\n".join(out) + "\n"
    s = r["summary"]
    bits = []
    if r["status"]:
        bits.append("Status: **%s**" % r["status"])
    if s.get("data_nodes") is not None:
        bits.append(plural(s["data_nodes"], "data node"))
    if "unassigned_shards" in s:
        u = "%s unassigned" % plural(s["unassigned_shards"], "shard")
        prim = s.get("unassigned_primaries", s.get("unassigned_primary_shards"))
        if prim is not None:
            u += " (%s)" % plural(prim, "primary", "primaries")
        bits.append(u)
    if bits:
        out.append(" \u00b7 ".join(bits))
        out.append("")
    out.append("**Verdict:** %s." % r["verdict"])
    out.append("")
    if r["unassigned"]:
        groups = {}
        for x in r["unassigned"]:
            key = (x["index"], "primary" if x["primary"] else "replica", x["reason"] or "-")
            groups.setdefault(key, []).append(x["shard"])
        out.append("| Index | Copy | Shards | Reason |")
        out.append("|---|---|---|---|")
        for (idx, kind, reason), sh in sorted(groups.items(), key=lambda kv: (kv[0][1] != "primary", kv[0][0])):
            shown = ", ".join(sh[:8]) + ("\u2026" if len(sh) > 8 else "")
            out.append("| %s | %s | %s | %s |" % (idx, kind, shown, reason))
        out.append("")
    if r.get("disk"):
        out.append("Disk used: " + ", ".join("%s %d%%" % (n["node"], n["disk_percent"]) for n in r["disk"]) + ".")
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
    ap = argparse.ArgumentParser(description="Explain why an Elasticsearch/OpenSearch cluster is red or yellow, "
                                             "from saved API output.")
    ap.add_argument("inputs", nargs="*", help="files or folders with the saved output; '-' or nothing reads stdin")
    ap.add_argument("--json", action="store_true", help="print JSON")
    args = ap.parse_args(argv)
    paths = [p for p in args.inputs if p != "-"]
    texts = [sys.stdin.read()] if (not args.inputs or "-" in args.inputs) else []
    for p in paths:
        if not os.path.exists(p):
            sys.stderr.write("es_shards: %s: no such file or folder\n" % p)
            return 2
    r = analyze(load(paths, texts))
    sys.stdout.write(json.dumps(r, indent=2) + "\n" if args.json else to_markdown(r, ", ".join(args.inputs) or "stdin"))
    if r["verdict"] == "no Elasticsearch output recognised":
        return 2
    return 1 if any(f["severity"] in ("problem", "warning") for f in r["findings"]) or r["status"] in ("red", "yellow") else 0


if __name__ == "__main__":
    sys.exit(main())
