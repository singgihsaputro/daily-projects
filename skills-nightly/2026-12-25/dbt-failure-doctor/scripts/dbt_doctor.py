#!/usr/bin/env python3
"""Explain why a dbt run, build or test failed, from its artifacts or its log.

Python 3.8+, standard library only. No network calls, dbt is not run, nothing is changed.
"""
import argparse
import csv
import difflib
import gzip
import json
import os
import re
import sys

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
CI_PREFIX = re.compile(r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z (?:\d\d[OE][ +]?)?|\[\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z\] ?"
                       r"|\[\d{4}-\d\d-\d\d,? \d\d:\d\d:\d\d[^\]]*\] \{[^}]*\} INFO - )")
CONSOLE_PREFIX = re.compile(r"^\d\d:\d\d:\d\d(?:  |$)")
FILE_PREFIX = re.compile(r"^\d\d:\d\d:\d\d\.\d+ \[(\w+) *\] \[[^\]]*\]: ?")
INVOCATION = re.compile(r"^=+ \S+(?: \S+)? \| ([0-9a-f-]{36}) =+$")
KINDS = r"model|test|unit_test|seed|snapshot|source|function|operation|analysis"
HEADER = re.compile(r"^(?:\[(ERROR|WARNING)\]: in|(?:(\w[\w ]*?) (?:Error|error)|(Failure|Warning)) in) (%s) (\S+)(?: \((.+?)\))?\s*$" % KINDS)
INNER = re.compile(r"^\s*(\w+(?: \w+)?) Error in (%s) (\S+)(?: \((.+?)\))?\s*$" % KINDS)
FATAL = re.compile(r"^(?:\[ERROR\]: )?Encountered an error:\s*(.*)$")
SKIP = re.compile(r"^\d+ of \d+ SKIP (?:(relation|test|exposure|seed|snapshot) )?(\S+)")
PROGRESS = re.compile(r"^\d+ of \d+ (ERROR|FAIL \d+) (?:creating .*?(?:model|snapshot) |loading seed file |snapshotting )?(\S+)")
FRESH = re.compile(r"^\d+ of \d+ (ERROR STALE|WARN|ERROR) freshness of (\S+)")
NOMATCH = re.compile(r"The selection criterion '(.+?)' does not match any")
SECRETS = [
    (re.compile(r"(\w+://[^\s:/@]*:)([^\s/@]+)@"), r"\1***@"),
    (re.compile(r"(?i)\b((?:password|passwd|token|secret|private_key|api_key)\w*[\"']?\s*[=:]\s*[\"']?)([^\s\"',;&}]{3,})"), r"\1***"),
]
WORD = re.compile(r"[A-Za-z_]\w*")


class InputError(Exception):
    pass


def mask(text):
    for rx, repl in SECRETS:
        text = rx.sub(repl, text)
    return text


def read_text(path):
    try:
        if path == "-":
            return sys.stdin.read()
        opener = gzip.open if path.endswith(".gz") else open
        with opener(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        raise InputError("Cannot read %s: %s" % (path, exc.strerror or exc))
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    return raw.decode("utf-8-sig", "replace")


def read_json(path):
    try:
        data = json.loads(read_text(path))
    except ValueError:
        raise InputError("%s is not valid JSON. If the run was cut off, run dbt again and pass the new file." % path)
    if not isinstance(data, dict):
        raise InputError("%s is not a dbt artifact." % path)
    return data


# ---------------------------------------------------------------- project and manifest

class Project:
    """What is known about the nodes: from manifest.json, else from the files on disk."""

    def __init__(self, manifest=None, root=None):
        self.root = root
        self.nodes = {}
        self.exposures = {}
        self.macros = []
        self.adapter = ""
        self.has_manifest = bool(manifest)
        if manifest:
            for part in ("nodes", "sources", "unit_tests"):
                self.nodes.update(manifest.get(part) or {})
            self.exposures = manifest.get("exposures") or {}
            self.adapter = (manifest.get("metadata") or {}).get("adapter_type") or ""
            self.macros = sorted({m.get("name", "") for m in (manifest.get("macros") or {}).values()})
        elif root:
            self._scan(root)
        self.by_name = {}
        for uid, node in self.nodes.items():
            self.by_name.setdefault(node.get("name"), uid)
        self.children = {}
        for uid, node in list(self.nodes.items()) + list(self.exposures.items()):
            for parent in self.parents(uid):
                self.children.setdefault(parent, set()).add(uid)

    def _scan(self, root):
        for base, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d not in ("target", "dbt_packages", "logs", "node_modules") and not d.startswith("."))
            top = os.path.relpath(base, root).split(os.sep)[0]
            for name in sorted(files):
                stem, ext = os.path.splitext(name)
                kind = {("models", ".sql"): "model", ("models", ".py"): "model", ("seeds", ".csv"): "seed"}.get((top, ext))
                path = os.path.join(base, name)
                if kind:
                    rel = os.path.relpath(path, root).replace(os.sep, "/")
                    node = {"name": stem, "resource_type": kind, "original_file_path": rel}
                    if ext == ".sql":
                        node["raw_code"] = read_text(path)
                        refs = re.findall(r"\bref\(\s*['\"](\w+)['\"]\s*\)", node["raw_code"])
                        node["depends_on"] = {"nodes": ["name:" + r for r in refs]}
                        found = re.search(r"materialized\s*=\s*['\"](\w+)", node["raw_code"])
                        node["config"] = {"materialized": found.group(1) if found else None}
                    self.nodes["%s.%s" % (kind, stem)] = node
                if ext == ".sql" and top in ("macros", "snapshots"):
                    text = read_text(path)
                    self.macros += re.findall(r"{%-?\s*macro\s+(\w+)", text)
                    for snap in re.findall(r"{%-?\s*snapshot\s+(\w+)", text):
                        self.nodes["snapshot." + snap] = {"name": snap, "resource_type": "snapshot", "raw_code": text,
                                                          "original_file_path": os.path.relpath(path, root).replace(os.sep, "/")}
        names = {n["name"]: uid for uid, n in self.nodes.items()}
        for node in self.nodes.values():
            deps = (node.get("depends_on") or {}).get("nodes") or []
            node["depends_on"] = {"nodes": [names[d[5:]] for d in deps if d[5:] in names]}

    def parents(self, uid):
        node = self.nodes.get(uid) or self.exposures.get(uid) or {}
        return list((node.get("depends_on") or {}).get("nodes") or [])

    def descendants(self, uids):
        seen, todo = set(), list(uids)
        while todo:
            for child in self.children.get(todo.pop(), ()):
                if child not in seen:
                    seen.add(child)
                    todo.append(child)
        return seen

    def ancestors(self, uid):
        seen, todo = set(), [uid]
        while todo:
            for parent in self.parents(todo.pop()):
                if parent not in seen:
                    seen.add(parent)
                    todo.append(parent)
        return seen

    def names(self, *kinds):
        return sorted({n["name"] for n in self.nodes.values() if n.get("resource_type") in kinds and n.get("name")})

    def file(self, rel):
        if self.root and rel:
            path = os.path.join(self.root, rel)
            if os.path.isfile(path):
                return read_text(path)
        return None

    def outputs(self, uid, depth=0):
        """Column names a node returns, as far as its SQL shows them. None when unknown."""
        node = self.nodes.get(uid) or {}
        if node.get("resource_type") == "seed":
            text = self.file(node.get("original_file_path"))
            if text and text.strip():
                return [c.strip() for c in next(csv.reader(text.splitlines()))]
            return None
        documented = list((node.get("columns") or {}).keys())
        if node.get("resource_type") == "source":
            return documented or None
        raw = strip_comments(node.get("raw_code") or "")
        raw = re.sub(r"{{.*?}}", lambda m: "x" if "ref" in m.group(0) or "source" in m.group(0) else "jinja_x", raw, flags=re.S)
        raw = re.sub(r"{%.*?%}", " ", raw, flags=re.S)
        items = last_select(raw)
        if not items or depth > 5:
            return documented or None
        cols = []
        for item in items:
            if item.endswith("*"):
                known = [self.outputs(p, depth + 1) for p in self.parents(uid)]
                if not known or any(k is None for k in known):
                    return None
                for k in known:
                    cols += k
            else:
                words = WORD.findall(item)
                if words:
                    cols.append(words[-1])
        return cols


def strip_comments(sql):
    return re.sub(r"--[^\n]*|/\*.*?\*/|{#.*?#}", " ", sql, flags=re.S)


def last_select(sql):
    """Items of the last top-level SELECT list."""
    depth, start, end = 0, None, None
    for m in re.finditer(r"[()]|\b(?:select|from)\b", sql, re.I):
        tok = m.group(0).lower()
        if tok == "(":
            depth += 1
        elif tok == ")":
            depth -= 1
        elif depth == 0 and tok == "select":
            start, end = m.end(), None
        elif depth == 0 and tok == "from" and start is not None and end is None:
            end = m.start()
    if start is None:
        return []
    body, items, depth, cur = sql[start:end], [], 0, ""
    body = re.sub(r"^\s*distinct\b", "", body, flags=re.I)
    for ch in body:
        depth += (ch == "(") - (ch == ")")
        if ch == "," and depth == 0:
            items.append(cur.strip())
            cur = ""
        else:
            cur += ch
    return [i for i in items + [cur.strip()] if i]


# ---------------------------------------------------------------- input

class Failure:
    def __init__(self, name, kind="", path="", status="error", message="", uid=None, count=None, compiled=""):
        self.name, self.kind, self.path, self.status = name, kind, path or "", status
        self.uid, self.count, self.compiled = uid, count, compiled or ""
        self.raw_message = message or ""
        self.message = clean_message(self.raw_message)


class Run:
    def __init__(self):
        self.failures, self.warnings, self.skipped = [], [], []
        self.ok = 0
        self.succeeded = set()
        self.fatal = None
        self.nothing = None
        self.version = self.command = self.target = self.when = self.which = ""
        self.args = {}
        self.notes = []


def clean_message(text):
    keep = []
    text = ANSI.sub("", text)
    for line in text.splitlines():
        if INNER.match(line) or HEADER.match(line.strip()) or re.match(r"^\s*(?:compiled code at |Status: error$)", line, re.I):
            continue
        if re.match(r"^\s*> (?:in|called by) (?:macro|model|test|snapshot)", line):
            continue
        keep.append(line)
    while keep and not keep[0].strip():
        keep.pop(0)
    while keep and not keep[-1].strip():
        keep.pop()
    if not keep:
        return ""
    pad = min(len(x) - len(x.lstrip()) for x in keep if x.strip())
    return mask("\n".join(x[pad:].rstrip() for x in keep))


def from_results(data, project):
    meta = data.get("metadata") or {}
    if "results" not in data or "run-results" not in str(meta.get("dbt_schema_version")):
        if "sources" in str(meta.get("dbt_schema_version")):
            raise InputError("This is sources.json (source freshness). Pass the log of `dbt source freshness` instead: "
                             "sources.json leaves out sources whose query failed.")
        raise InputError("This JSON is not dbt's run_results.json.")
    run = Run()
    run.version = meta.get("dbt_version") or ""
    run.when = (meta.get("generated_at") or "")[:19].replace("T", " ")
    run.args = data.get("args") or {}
    run.which = run.args.get("which") or ""
    run.target = run.args.get("target") or ""
    run.command = mask(run.args.get("invocation_command") or ("dbt " + run.which if run.which else ""))
    for res in data["results"]:
        uid = res.get("unique_id") or ""
        node = project.nodes.get(uid) or project.exposures.get(uid) or {}
        parts = uid.split(".")
        name = node.get("name") or (parts[2] if len(parts) > 2 else uid)
        status = str(res.get("status") or "").lower()
        if status == "skipped":
            run.skipped.append((name, uid))
            continue
        item = Failure(name, node.get("resource_type") or parts[0], node.get("original_file_path"), status,
                       res.get("message"), uid, res.get("failures"), res.get("compiled_code") or res.get("compiled_sql"))
        if status in ("error", "fail", "runtime error", "partial success"):
            if not item.path:
                m = HEADER.match(item.raw_message.splitlines()[0].strip()) if item.raw_message else None
                item.path = (m.group(6) or "") if m else ""
            run.failures.append(item)
        elif status == "warn":
            run.warnings.append(item)
        else:
            run.ok += 1
            run.succeeded.add(uid)
    if not data["results"]:
        run.nothing = run.args.get("select") or run.args.get("models") or []
        if isinstance(run.nothing, str):
            run.nothing = [run.nothing]
    return run


def log_lines(text):
    """Log text as plain messages. Continuation lines keep their indentation."""
    out = []
    for line in text.replace("\r\n", "\n").split("\n"):
        line = CI_PREFIX.sub("", ANSI.sub("", line).rstrip())
        if line.startswith("{") and '"info"' in line:
            try:
                info = json.loads(line).get("info") or {}
                if info.get("level") != "debug":
                    out += ANSI.sub("", str(info.get("msg", ""))).split("\n")
                continue
            except ValueError:
                pass
        m = FILE_PREFIX.match(line)
        if m:
            out.append(("\x00" if m.group(1) == "debug" else "") + line[m.end():])
        else:
            out.append(CONSOLE_PREFIX.sub("", line))
    return out


def invocations(text):
    """Split logs/dbt.log into (invocation id, text)."""
    blocks, cur, cid = [], [], None
    for line in text.split("\n"):
        m = INVOCATION.match(ANSI.sub("", line).strip())
        if m:
            if cid:
                blocks.append((cid, "\n".join(cur)))
            cid, cur = m.group(1), []
        else:
            cur.append(line)
    if cid:
        blocks.append((cid, "\n".join(cur)))
    return blocks


def from_log(text, project):
    blocks = invocations(text)
    several = len(blocks)
    if blocks:
        text = blocks[-1][1]
    lines = log_lines(text)
    if not blocks:
        starts = [i for i, l in enumerate(lines) if l.startswith("Running with dbt=")]
        if len(starts) > 1:
            several = len(starts)
            ends = starts[1:] + [len(lines)]
            pieces = [lines[a:b] for a, b in zip(starts, ends)]
            bad = [p for p in pieces if any(FATAL.match(l) or l.startswith("Completed with ") for l in p)]
            lines = bad[-1] if bad else pieces[-1]
    known = [l for l in lines if re.match(r"Running with dbt=|Done\. PASS=|Finished running |(?:\[ERROR\]: )?Encountered an error:", l)
             or HEADER.match(l) or PROGRESS.match(l) or NOMATCH.search(l)]
    if not known:
        if re.search(r"dbt-fusion|\bdbt\d{4}\b", text):
            raise InputError("This looks like the log of dbt v2 (Fusion), whose layout this script does not read. "
                             "Pass the target folder with run_results.json and manifest.json instead.")
        raise InputError("No dbt output found. Pass the target folder, run_results.json, logs/dbt.log or the CI log of a dbt command.")
    run = Run()
    if several > 1:
        run.notes.append("The log holds %d dbt commands. This report is about the last one%s."
                         % (several, "" if blocks else " that failed"))
    segments, cur, summary, fatal, stale = [], None, False, None, []
    for line in lines:
        debug = line.startswith("\x00")
        line = line.lstrip("\x00")
        m = re.match(r"Running with dbt=(\S+)", line)
        if m:
            run.version = m.group(1)
        if NOMATCH.search(line):
            run.nothing = (run.nothing or []) + [NOMATCH.search(line).group(1)]
        m = FRESH.match(line)
        if m and m.group(1) != "ERROR":
            stale.append((m.group(1), m.group(2)))
        m = SKIP.match(line)
        if m:
            run.skipped.append((m.group(1) or "", m.group(2).split(".")[-1]))
        stop = debug or re.match(r"\[WARNING\]\[?|Done\.|Resource report|Command `|Flushing usage|Finished running|Summary of encountered", line)
        m = FATAL.match(line)
        if m and not debug:
            fatal, cur = [m.group(1)] if m.group(1) else [], None
            continue
        if fatal is not None and run.fatal is None:
            if stop:
                run.fatal = fatal
            else:
                fatal.append(line)
            continue
        if re.match(r"Completed (?:with|successfully)", line) or line.startswith("Finished running "):
            summary = True
            continue
        m = HEADER.match(line)
        if m and summary and not debug:
            cur = [m, []]
            segments.append(cur)
        elif stop:
            cur = None
        elif cur is not None:
            cur[1].append(line)
        m = re.match(r"Done\. PASS=(\d+)", line)
        if m:
            run.ok = int(m.group(1))
    if fatal is not None and run.fatal is None:
        run.fatal = fatal
    for m, body in segments:
        text = "\n".join(body)
        kind, name, path = m.group(4), m.group(5), m.group(6)
        inner = INNER.match(body[0]) if body else None
        if kind == "source" and "Status: error" in text and not re.search(r"^\s*(?:Database|Runtime) Error", text, re.M):
            continue
        if kind == "source":
            real = re.search(r"Error in source (\S+)", text)
            name = real.group(1) if real else name
        got = re.search(r"Got (\d+) results?, configured to (fail|warn)", text)
        warn = m.group(1) == "WARNING" or m.group(3) == "Warning"
        status = "warn" if warn else "fail" if got or m.group(3) == "Failure" or kind == "unit_test" and not inner else "error"
        uid = project.by_name.get(name) if project.has_manifest or kind != "test" else None
        node = project.nodes.get(uid) or {}
        item = Failure(name, kind, path, status, text, uid, int(got.group(1)) if got else None, node.get("compiled_code"))
        (run.warnings if warn else run.failures).append(item)
    for status, name in stale:
        item = Failure(name.split(".")[-1], "source", "", "fail", "source data is stale: " + name, project.by_name.get(name.split(".")[-1]))
        (run.warnings if status == "WARN" else run.failures).append(item)
    if not run.failures and not run.fatal:
        for line in lines:
            m = PROGRESS.match(line)
            if m and "freshness" not in line:
                name = m.group(2).split(".")[-1]
                run.failures.append(Failure(name, "test" if m.group(1) != "ERROR" else "model", "", "cut", "", project.by_name.get(name)))
        if run.failures:
            run.notes.append("The log stops before dbt's summary, so the error messages are missing. Pass the target folder or the whole log.")
        elif not any(re.match(r"Done\.|Completed|Nothing to do", l) for l in lines) and run.nothing is None:
            run.notes.append("The log stops before the end of the run and shows no failure up to that point. The run was cut off or killed.")
            run.failures.append(Failure("the run", "", "", "killed", "log ends before the run finished"))
    if run.nothing and (run.ok or run.failures or run.skipped):
        run.notes.append("No node matches the selection `%s`; the rest of the selection ran." % "`, `".join(run.nothing))
        run.nothing = None
    exposure_ids = {n.get("name"): uid for uid, n in project.exposures.items()}
    run.skipped = [(n, exposure_ids.get(n) or project.by_name.get(n) or ("%s..%s" % (kind, n) if kind in ("test", "exposure") else None))
                   for kind, n in run.skipped]
    if run.fatal is not None:
        run.failures.append(fatal_failure(run.fatal, project))
    return run


def fatal_failure(lines, project):
    trace = next((i for i, l in enumerate(lines) if l.startswith("Traceback")), None)
    if trace is not None:
        before = [l for l in lines[:trace] if l.strip()]
        last = [l for l in lines[trace:] if re.match(r"^[\w.]+(?:Error|Exception)?: ", l)]
        lines = before or ["Error", "  " + (last[-1].split(": ", 1)[1] if last else lines[-1])]
    text = "\n".join(lines).rstrip()
    m = INNER.match(lines[0]) if lines else None
    if m:
        uid = project.by_name.get(m.group(3))
        return Failure(m.group(3), m.group(2), m.group(4), "fatal", text, uid)
    body = lines[1:] if lines and re.match(r"^\s*(?:\w+ )?(?:Error|Exception)\s*$", lines[0]) else lines
    text = "\n".join(body)
    m = re.search(r"Model '\w+\.\w+\.([\w.]+)' \((.+?)\)", text) or re.search(r"'(?:model|test|snapshot)\.\w+\.([\w.]+)' \((.+?)\)", text)
    if m:
        return Failure(m.group(1), "model", m.group(2), "fatal", text, project.by_name.get(m.group(1)))
    return Failure("the project", "", "", "fatal", text)


def load(path, project_dir):
    """Return (run, project) for a target folder, project folder, artifact or log."""
    root = project_dir
    if path != "-" and os.path.isdir(path):
        base = os.path.abspath(path)
        target = base if os.path.isfile(os.path.join(base, "run_results.json")) or os.path.isfile(os.path.join(base, "manifest.json")) \
            else os.path.join(base, "target")
        root = root or (base if target != base else os.path.dirname(base))
        results = os.path.join(target, "run_results.json")
        manifest = os.path.join(target, "manifest.json")
        project = Project(read_json(manifest) if os.path.isfile(manifest) else None, root)
        log = os.path.join(root, "logs", "dbt.log")
        have = os.path.isfile(results)
        if os.path.isfile(log):
            blocks = invocations(read_text(log))
            rid = (read_json(results).get("metadata") or {}).get("invocation_id") if have else None
            if blocks and blocks[-1][0] != rid and any(FATAL.match(l) for l in log_lines(blocks[-1][1])):
                run = from_log(read_text(log), project)
                run.notes = [n for n in run.notes if not n.startswith("The log holds")]
                run.notes.append("Read from logs/dbt.log: the last dbt command stopped before it wrote results"
                                 + (", so run_results.json is from an earlier run and was ignored." if have else "."))
                return run, project
        if not have:
            raise InputError("No run_results.json in %s. dbt stopped before running anything, or this is not a dbt target folder. "
                             "Pass logs/dbt.log or the CI log." % target)
        return checked(read_json(results), project)
    text = read_text(path)
    head = text.lstrip()[:1]
    if head == "{" and '"info"' not in text[:2000] and '"metadata"' in text:
        try:
            data = json.loads(text)
        except ValueError:
            raise InputError("%s is not complete JSON." % path)
        folder = os.path.dirname(os.path.abspath(path)) if path != "-" else os.getcwd()
        manifest = os.path.join(folder, "manifest.json")
        project = Project(read_json(manifest) if path != "-" and os.path.isfile(manifest) else None,
                          root or (os.path.dirname(folder) if os.path.basename(folder) == "target" else None))
        return checked(data, project)
    manifest = os.path.join(root, "target", "manifest.json") if root else None
    project = Project(None, root)
    if manifest and os.path.isfile(manifest):
        full = Project(read_json(manifest), root)
        for uid, node in project.nodes.items():
            if node["name"] not in full.by_name:
                full.nodes[uid] = node
                full.by_name[node["name"]] = uid
        project = full
    return from_log(text, project), project


def checked(data, project):
    run = from_results(data, project)
    if not project.has_manifest:
        run.notes.append("No manifest.json next to run_results.json, so the report cannot tell which failure blocks which model.")
    return run, project


# ---------------------------------------------------------------- locating the line

def error_line(message):
    """Text of the 'LINE n: ...' line that Postgres, Redshift and DuckDB print."""
    m = re.search(r"^LINE \d+: (.*)$", message, re.M)
    if not m:
        return ""
    return re.sub(r"^\.\.\.|\.\.\.$", "", m.group(1).strip()).strip()


def raw_lines_for(fragment, raw, compiled):
    """1-based numbers of source lines that produce the compiled line holding `fragment`."""
    full = {l.strip() for l in (compiled or "").splitlines() if fragment and fragment in l}
    full = full or ({fragment} if fragment else set())
    hits = []
    for no, line in enumerate(raw.splitlines(), 1):
        text = line.strip()
        if text in full:
            hits.append((2, no))
            continue
        pieces = re.split(r"{{.*?}}|{%.*?%}", text)
        if len(pieces) > 1 and len(re.sub(r"\W", "", "".join(pieces))) >= 3:
            rx = re.compile(".*?".join(re.escape(p.strip()) if p.strip() else "" for p in pieces) + "$", re.S)
            if any(rx.match(f) for f in full):
                hits.append((1, no))
    best = max([h[0] for h in hits] or [0])
    return [no for rank, no in hits if rank == best]


def locate(f, project, word=None):
    node = project.nodes.get(f.uid) or {}
    raw = node.get("raw_code") or project.file(f.path) or ""
    if not raw or f.kind in ("test", "unit_test", "seed", "source"):
        return [], raw
    # manifest.json drops blank lines at the start and end of a file; the file itself has the right line numbers
    disk = project.file(f.path)
    if disk and disk.strip() == raw.strip():
        raw = disk
    hits = raw_lines_for(error_line(f.message), raw, f.compiled or node.get("compiled_code")) if error_line(f.message) else []
    if len(hits) != 1 and word:
        rx = re.compile(r"(?<![\w])%s(?!\w)" % re.escape(word), re.I)
        code = re.sub(r"--[^\n]*", "", raw)
        by_word = [no for no, line in enumerate(code.splitlines(), 1) if rx.search(line)]
        both = [n for n in hits if n in by_word]
        hits = both or (by_word if not hits else hits)
    return hits, raw


def where(f, hits):
    if not f.path:
        return ""
    if not hits:
        return "`%s`" % f.path
    if len(hits) == 1:
        return "`%s:%d`" % (f.path, hits[0])
    if len(hits) <= 4:
        return "`%s`, one of lines %s" % (f.path, ", ".join(map(str, hits)))
    return "`%s`" % f.path


def closest(word, names, cutoff=0.6):
    low = {}
    for n in names:
        low.setdefault(n.lower(), n)
    got = difflib.get_close_matches(word.lower(), list(low), 1, cutoff)
    return low[got[0]] if got and got[0] != word.lower() else None


# ---------------------------------------------------------------- causes

class Cause:
    def __init__(self, title, why, fix, key=None, place="", code="", full_refresh=False, scope="node", rebuild=()):
        self.title, self.why, self.fix, self.key, self.place = title, why, fix, key, place
        self.code, self.full_refresh, self.scope, self.rebuild = code, full_refresh, scope, list(rebuild)
        self.failures = []


COLUMN = [
    r"column \"?([\w.]+)\"?(?:\.\"?(\w+)\"?)? does not exist",
    r"does not have a column named \"(\w+)\"",
    r"Referenced column \"([\w.]+)\" not found",
    r"Unrecognized name: `?([\w.]+)`?",
    r"Name (\w+) not found inside",
    r"invalid identifier '\"?([\w.\"]+?)\"?'",
    r"UNRESOLVED_COLUMN[\s\S]*?name `([\w.`]+)`",
    r"Invalid column name '(\w+)'",
    r"COLUMN_NOT_FOUND[^']*'([\w.]+)'",
]
RELATION = [
    r"relation \"([\w.]+)\" does not exist",
    r"Table with name \"?([\w.]+?)\"? does not exist",
    r"schema \"(\w+)\" does not exist",
    r"Not found: (?:Table|Dataset) ([\w.:-]+)",
    r"(?:Object|Schema|Database|Table) '([\w.\"]+)' does not exist or not authorized",
    r"TABLE_OR_VIEW_NOT_FOUND[\s\S]*?table or view `?([\w.`]+?)`? cannot be found",
    r"Invalid object name '([\w.]+)'",
]


def first(patterns, text):
    for p in patterns:
        m = re.search(p, text, re.I)
        if m:
            got = m.group(1) if not (m.lastindex and m.lastindex > 1 and m.group(2)) else m.group(1) + "." + m.group(2)
            return got.replace('"', "").replace("`", "")
    return None


def alias_parent(project, uid, raw, alias):
    """The parent model that `alias` stands for in the FROM/JOIN clauses."""
    for m in re.finditer(r"{{\s*(?:ref|source)\(([^)]*)\)\s*}}\s*(?:as\s+)?(\w+)?", raw, re.I):
        name = re.findall(r"['\"]([^'\"]+)['\"]", m.group(1))
        if name and (m.group(2) or "").lower() == alias.lower():
            for p in project.parents(uid):
                if (project.nodes.get(p) or {}).get("name") == name[-1]:
                    return p
    return None


def is_incremental(project, uid):
    return ((project.nodes.get(uid) or {}).get("config") or {}).get("materialized") == "incremental"


def reads_this(raw, hits):
    lines = raw.splitlines()
    return any(re.search(r"{{\s*this\b", lines[h - 1]) for h in hits if 0 < h <= len(lines))


def existing_table_cause(f, column, place):
    fix = ["The filter reads `%s` from `{{ this }}`, the table that already exists in the warehouse. That table was built before the column "
           "was added to the model." % column,
           "`on_schema_change: append_new_columns` does not help here: dbt runs the filter before it adds columns.",
           "Rebuild the table: `dbt run -s %s --full-refresh`. Check first that the source still holds the full history, because rows that "
           "are gone from the source are lost." % f.name,
           "When the table is too big or the history is gone, add the column by hand (`alter table ... add column %s ...`), "
           "fill it, then run the model normally." % column]
    return Cause("The existing incremental table has no column `%s`" % column,
                 "The SQL is right for a new table. It fails only because `{{ this }}` still has the old columns.", fix,
                 place=place, full_refresh=True)


def cause_column(f, project, run):
    name = first(COLUMN, f.message)
    if not name:
        return None
    alias, column = name.rsplit(".", 1) if "." in name else ("", name)
    fragment = error_line(f.message)
    if not alias and fragment:
        found = re.search(r"\b(\w+)\.%s\b" % re.escape(column), fragment)
        alias = found.group(1) if found else ""
    alias = alias.split(".")[-1]
    hits, raw = locate(f, project, column)
    place = where(f, hits)
    if is_incremental(project, f.uid) and reads_this(raw, hits):
        own = strip_comments(raw)
        if len(re.findall(r"\b%s\b" % re.escape(column), own, re.I)) > 1:
            return existing_table_cause(f, column, place)
    if f.kind in ("test", "unit_test"):
        return Cause("The test uses a column that is not there: `%s`" % column, "The model has no column with that name.",
                     ["Correct the column name in the test, or rebuild the model if the column is new."], place=place)
    parent = alias_parent(project, f.uid, raw, alias) if alias and raw else None
    parents = [parent] if parent else project.parents(f.uid)
    hint = re.search(r"(?:Perhaps you meant to reference the column|Did you mean|Candidate bindings:?)\s*(.+)", f.message)
    guess = re.findall(r"[\w.]+", hint.group(1))[0] if hint else None
    for p in parents:
        cols = project.outputs(p) or []
        pname = (project.nodes.get(p) or {}).get("name", p)
        if column.lower() in [c.lower() for c in cols] and p not in run.succeeded:
            return Cause("`%s` in the warehouse is older than its code: column `%s` is missing" % (pname, column),
                         "The code of `%s` returns `%s`, but this run did not rebuild `%s`." % (pname, column, pname),
                         ["Build the parent together with this model: `dbt run -s %s %s`." % (pname, f.name),
                          "In a job, select `+%s` so the parents are always built first." % f.name], place=place,
                         rebuild=[] if p.startswith("source.") else [pname])
    if not guess:
        pool = []
        for p in parents:
            pool += project.outputs(p) or []
        guess = closest(column, pool)
    pname = (project.nodes.get(parent) or {}).get("name") if parent else None
    fix = []
    if guess:
        fix.append("Closest existing column: `%s`. Use that name if it is the one you meant." % guess)
    fix.append("Otherwise add `%s` to %s, and build both models." % (column, "`%s`" % pname if pname else "the parent model"))
    if "snowflake" in project.adapter or "invalid identifier" in f.message:
        fix.append("On Snowflake a column created in quotes keeps its case and must be quoted when used.")
    return Cause("Column `%s` does not exist%s" % (column, " in `%s`" % pname if pname else ""),
                 "The SQL uses a column its input does not return.", fix, place=place)


def cause_correlated(f, project, run):
    """max(col) on {{ this }} without that column makes the database blame the aggregate or the alias."""
    if not re.search(r"aggregate functions are not allowed in WHERE|WHERE clause cannot contain aggregates|Referenced table \"\w+\" not found|"
                     r"Aggregate function .* not allowed in WHERE", f.message, re.I):
        return None
    fragment = error_line(f.message)
    hits, raw = locate(f, project)
    m = re.search(r"\b(?:max|min|coalesce)\s*\(\s*(?:max\s*\(\s*|min\s*\(\s*)?(?:\w+\.)?(\w+)", fragment, re.I)
    if m and not hits:
        hits, raw = locate(f, project, m.group(1))
    in_filter = [h for h in hits if reads_this(raw, [h])]
    if m and is_incremental(project, f.uid) and in_filter:
        hits = in_filter
        cause = existing_table_cause(f, m.group(1), where(f, hits))
        cause.why = "The message is misleading. The existing table has no such column, so the database took it from the outer query instead. " \
                    + cause.why
        return cause
    if "Referenced table" in f.message:
        return Cause("The SQL uses a table alias that is not in FROM", "The alias is not defined in this part of the query.",
                     ["Correct the alias, or add the table to FROM or JOIN."], place=where(f, hits))
    return Cause("An aggregate is used in WHERE", "WHERE runs before rows are grouped.",
                 ["Move the condition to HAVING, or compute the aggregate in a CTE and filter on it."], place=where(f, hits))


def cause_relation(f, project, run):
    name = first(RELATION, f.message)
    if not name:
        return None
    # DuckDB prints only the table name; the SQL line has the full one
    short = name.split(".")[-1].lower()
    node_uid = None
    fragment = error_line(f.message)
    for uid, node in project.nodes.items():
        if node.get("resource_type") in ("test", "unit_test", "analysis", "operation"):
            continue
        rel = (node.get("relation_name") or "").replace('"', "").replace("`", "").lower()
        if rel and (rel == name.lower() or rel.endswith("." + name.lower())):
            quoted = (node.get("relation_name") or "").lower()
            if "." in name or not fragment or quoted in (f.compiled or fragment).lower() or quoted.startswith(fragment.lower()[-20:]):
                node_uid = uid
                break
    hits, raw = locate(f, project, short)
    place = where(f, hits)
    auth = ["The warehouse gives the same message when the role may not see the table. Check the grants of the dbt role."] \
        if "not authorized" in f.message else []
    if node_uid:
        node = project.nodes[node_uid]
        kind, nm = node.get("resource_type"), node.get("name")
        if kind == "source":
            return Cause("Source table `%s` is missing" % name, "The table is declared as a source, but the warehouse has no such table here.",
                         ["Check that the load job for `%s` ran and that `database` and `schema` of the source are right for this target." % nm] + auth,
                         key="rel:" + name, place=place)
        cmd = "dbt seed -s %s" % nm if kind == "seed" else "dbt build -s +%s" % nm
        verb = "Load it" if kind == "seed" else "Build it"
        what = "seed" if kind == "seed" else kind
        return Cause("`%s` has not been built in this target" % nm,
                     "The %s exists in the project, but this run did not select it and the schema `%s` has no such table."
                     % (what, node.get("schema") or "of this target"),
                     ["%s first: `%s`." % (verb, cmd),
                      "In CI, use `--defer --state PROD_ARTIFACTS` to read unselected parents from production instead."] + auth,
                     key="rel:" + name, place=place, rebuild=[nm])
    if f.kind == "source":
        return Cause("Source table `%s` is missing" % name, "The table is declared as a source, but the warehouse has no such table here.",
                     ["Check that its load job ran and that `database` and `schema` of the source are right for this target."] + auth,
                     key="rel:" + name, place=place)
    guess = closest(short, project.names("model", "seed", "snapshot"))
    fix = []
    if raw and re.search(r"\b%s\b" % re.escape(name), raw, re.I):
        fix.append("The name is written into the SQL. Replace it with `{{ ref('%s') }}`, or declare it under `sources:` and use "
                   "`{{ source(...) }}`, so dbt builds things in the right order and in the right schema." % (closest(short, project.names("model", "seed", "snapshot"), 0.85) or "MODEL"))
    elif guess:
        fix.append("Closest name in the project: `%s`." % guess)
    fix.append("If the table should exist, check the database, schema and target, and the grants of the dbt role.")
    return Cause("Table `%s` does not exist" % name, "Nothing in the project builds a table with this name.", fix, key="rel:" + name, place=place)


def cause_cast(f, project, run):
    pats = [r"invalid input syntax for (?:type )?([\w ]+): \"(.*?)\"", r"Could not convert string [\"'](.*?)[\"'] to '?([\w(), ]+?)'?(?: when|$|\n)",
            r"Bad (\w+) value: (.+)", r"(Numeric|Date|Timestamp|Boolean) value '(.*?)' is not recognized", r"CAST_INVALID_INPUT[\s\S]*?value '(.*?)' of the type",
            r"Failed to cast value.*?'?(.+)", r"date/time field value out of range: \"(.*?)\"", r"Error when converting column \"(\w+)\""]
    hit = None
    for i, p in enumerate(pats):
        m = re.search(p, f.message, re.I)
        if m:
            hit = (i, m)
            break
    if not hit:
        return None
    i, m = hit
    value = m.group(2) if i in (0, 2, 3) else m.group(1)
    typ = {0: m.group(1), 1: m.group(2) if i == 1 else "", 2: m.group(1), 3: m.group(1)}.get(i, "") or "the target type"
    typ = typ.strip().lower()
    if f.kind == "seed":
        bad = re.search(r"CSV Error on Line: (\d+)", f.message)
        line = bad.group(1) if bad else None
        inner = re.search(r"Could not convert string [\"'](.*?)[\"'] to '?([\w(), ]+?)'?(?:$|\n)", f.message)
        col = re.search(r"converting column \"(\w+)\"", f.message)
        value = inner.group(1) if inner else value
        typ = inner.group(2).lower() if inner else typ
        return Cause("Seed value \"%s\" is not %s" % (value, typ), "One row of the CSV does not fit the column type.",
                     ["Correct the value, or leave the cell empty for NULL.",
                      "To keep it as text, set `+column_types: {%s: varchar}` for the seed." % (col.group(1) if col else "COLUMN")],
                     place="`%s%s`" % (f.path, ":" + line if line else ""))
    hits, raw = locate(f, project)
    extra = []
    if not hits and raw:
        hits = [no for no, l in enumerate(raw.splitlines(), 1) if re.search(r"\bcast\s*\(|::\s*\w+", l, re.I)]
        if hits:
            extra = ["This database does not say which line; the cast%s in this file %s listed." % (("s", "are") if len(hits) > 1 else ("", "is"))]
    if value == "":
        extra.append("The value is an empty string, not NULL: `nullif(COLUMN, '')` before the cast is the usual fix.")
    safe = {"bigquery": "safe_cast(COLUMN as TYPE)", "snowflake": "try_cast(COLUMN as TYPE)", "databricks": "try_cast(COLUMN as TYPE)",
            "duckdb": "try_cast(COLUMN as TYPE)", "postgres": "case when COLUMN ~ '^[0-9.]+$' then COLUMN::numeric end",
            "redshift": "case when COLUMN ~ '^[0-9.]+$' then COLUMN::numeric end"}.get(project.adapter, "the safe cast of your warehouse")
    return Cause("Value \"%s\" cannot be cast to %s" % (value, typ), "At least one row holds a value that does not fit the type. New data can cause this "
                 "without any change in the code.",
                 extra + ["Find the rows: select the column in the parent where it equals \"%s\"." % value,
                          "Clean it in the staging model, once: `nullif(COLUMN, '%s')` for a known filler value, or `%s`." % (value, safe),
                          "A safe cast turns bad values into NULL without a word. Add a `not_null` test on the result so you notice."],
                 place=where(f, hits))


def cause_ref(f, project, run):
    m = re.search(r"depends on a (node|source) named '([\w.]+)'(?: in package or project '(\w+)')? which (was not found|is disabled)", f.message)
    if not m:
        return None
    kind, name, _pkg, state = m.groups()
    word = name.split(".")[-1]
    hits, raw = locate(f, project, word)
    if not hits:
        text = project.file(f.path) or ""
        hits = [n for n, l in enumerate(text.splitlines(), 1) if re.search(r"['\"]%s['\"]" % re.escape(word), l)]
    place = where(f, hits)
    if state == "is disabled":
        return Cause("`%s` is disabled" % name, "A model refers to it, but its config has `enabled: false`.",
                     ["Enable it, or disable the models that use it as well."], place=place)
    if kind == "source":
        pool = [n for n in project.names("source")]
        guess = closest(word, pool)
        fix = ["Closest declared source table: `%s`." % guess] if guess else []
        fix.append("Declare it in a YAML file under the models folder: `sources: [{name: %s, tables: [{name: %s}]}]`." % tuple((name.split(".") + [word])[:2]))
        return Cause("Source `%s` is not declared" % name, "`source()` needs an entry under `sources:` in a YAML file.", fix, place=place)
    guess = closest(name, project.names("model", "seed", "snapshot"), 0.5)
    fix = ["Closest name in the project: `%s`. Change it to `{{ ref('%s') }}`." % (guess, guess)] if guess else []
    fix.append("If the model was renamed or deleted, update every `ref('%s')`: `grep -rn \"%s\" models snapshots tests`." % (name, name))
    if not project.nodes:
        fix.append("Pass `--project .` to this script to get the closest existing name.")
    return Cause("No model, seed or snapshot is named `%s`" % name, "dbt found no file for this `ref()`. Nothing ran.", fix, place=place)


def cause_undefined(f, project, run):
    m = re.search(r"'([\w.]+)' is undefined", f.message)
    if not m:
        return None
    name = m.group(1)
    hits, _ = locate(f, project, name)
    guess = closest(name, project.macros, 0.7)
    fix = ["Closest macro: `%s`." % guess] if guess else []
    fix += ["If it comes from a package, add the package to `packages.yml`, run `dbt deps`, and call it with the package name, "
            "as in `dbt_utils.star(...)`.",
            "If it is your own macro, check that its file is under `macros/` and the spelling of `{% macro ... %}`."]
    return Cause("Macro or variable `%s` is not defined" % name, "Jinja does not know this name. dbt reports it only when it reaches the model.",
                 fix, key="undef:" + name, place=where(f, hits))


def cause_contract(f, project, run):
    if "enforced contract that failed" not in f.message:
        return None
    fix = []
    for row in re.findall(r"^\| (\w+) *\| ([^|]*)\| ([^|]*)\| ([^|]*)\|$", f.message, re.M):
        col, got, want, why = [x.strip() for x in row]
        if col == "column_name":
            continue
        if "missing in contract" in why:
            fix.append("`%s`: the SQL returns it, the YAML does not list it. Add it to `columns:` with `data_type: %s`, or drop it from the SQL." % (col, got.lower()))
        elif "missing in definition" in why:
            fix.append("`%s`: the YAML lists it, the SQL does not return it. Add it to the SQL or remove it from the YAML." % col)
        elif "mismatch" in why:
            fix.append("`%s`: the SQL returns %s, the contract says %s. Cast it in the SQL, or correct `data_type`." % (col, got.lower(), want.lower()))
    fix.append("Other teams may rely on a contract. Prefer changing the SQL when the YAML was right.")
    patch = (project.nodes.get(f.uid) or {}).get("patch_path") or ""
    place = where(f, [])
    if patch:
        place += " and `%s`" % patch.split("://")[-1]
    return Cause("The columns do not match the model's contract", "`contract: {enforced: true}` stops the build when names or types differ.",
                 fix, place=place)


def cause_merge(f, project, run):
    if not re.search(r"cannot affect row a second time|must match at most one source row|Duplicate row detected during DML|MERGE_CARDINALITY_VIOLATION|"
                     r"matched multiple source rows|multiple source rows matched|Found multiple matches to update the same tuple", f.message, re.I):
        return None
    node = project.nodes.get(f.uid) or {}
    key = (node.get("config") or {}).get("unique_key")
    if f.kind == "snapshot" and isinstance((node.get("config") or {}).get("unique_key"), str):
        key = node["config"]["unique_key"]
    keys = [key] if isinstance(key, str) else (key or ["UNIQUE_KEY"])
    cols = ", ".join(keys)
    return Cause("New rows contain the same `%s` more than once" % cols,
                 "The merge finds two new rows for one existing row and cannot choose. A first build never shows this, because there is nothing to merge into.",
                 ["Find them: `select %s, count(*) from (THE MODEL'S SELECT) q group by %s having count(*) > 1`. The compiled SQL is in `target/compiled`."
                  % (cols, ", ".join(str(i + 1) for i in range(len(keys)))),
                  "Keep one row per key in the model: `row_number() over (partition by %s order by UPDATED_AT desc) as rn`, then `where rn = 1`." % cols,
                  "If two rows per key are right, the key is too narrow: use a list in `unique_key`.",
                  "Add a `unique` test on the key in the parent model, so the next duplicate stops there. `--full-refresh` only hides the duplicates."],
                 place=where(f, []))


GENERIC = {
    "unique": ("values appear more than once", "{n} value{s} of `{col}` appear{v} more than once in `{model}`.",
               ["If the rows are full copies, the source or a join repeats them. Remove copies in the staging model with `row_number()`; plain "
                "`select distinct` works only when every column is equal.",
                "If the duplicates come from a join in `{model}`, the joined table has more than one row per key. Fix that side.",
                "If one `{col}` may have several rows, the test is on the wrong column. Test the real key instead."]),
    "not_null": ("rows have no value", "{n} row{s} of `{model}` {have} NULL in `{col}`.",
                 ["Check whether a left join found no match, or whether the source sent empty values.",
                  "Fill or filter them in the staging model. If NULL is allowed, remove the test instead of adding `coalesce` with a made-up value."]),
    "accepted_values": ("values outside the list", "`{model}.{col}` holds {n} value{s} outside the list ({values}).",
                        ["If the new value is real, add it to `values:` and check every `case when {col} = ...` downstream, because it is not counted there yet.",
                         "If it is a spelling variant, map it in the staging model."]),
    "relationships": ("rows without a parent", "{n} row{s} of `{model}` {have} a `{col}` that does not exist in `{to}`.",
                      ["Check whether `{to}` is late or filtered: the parent row may arrive in the next load.",
                       "If orphans are normal, keep the rows and point them to an \"unknown\" row in `{to}`, or set `severity: warn` with an `error_if` limit."]),
}


def cause_test(f, project, run):
    if f.kind == "unit_test" and f.status != "cut" and "differs from expected" in f.message:
        node = project.nodes.get(f.uid) or {}
        model = node.get("model") or next((project.nodes[p]["name"] for p in project.parents(f.uid) if p in project.nodes), "")
        return Cause("Unit test `%s` got other rows than expected" % f.name,
                     "The logic of %s and the expected rows disagree. No warehouse data is involved." % ("`%s`" % model if model else "the model"),
                     ["In the table, `A→B` means the test expects A and the model returns B." if "→" in f.message else
                      "Compare the expected and actual rows below.",
                      "Decide which one is right before editing: the model's SQL or `expect:` in the YAML."], place=where(f, []))
    if f.status not in ("fail", "warn") or f.kind != "test":
        return None
    node = project.nodes.get(f.uid) or {}
    meta = node.get("test_metadata") or {}
    kwargs = meta.get("kwargs") or {}
    kind = meta.get("name") or next((k for k in GENERIC if f.name.startswith(k + "_")), "")
    model_uid = tested(f, project)
    model = (project.nodes.get(model_uid) or {}).get("name") or ""
    n = f.count
    show = "See the failing values: `dbt show -s %s --limit 20`." % f.name
    if kind in GENERIC and kwargs.get("column_name") and model:
        head, text, fixes = GENERIC[kind]
        to = re.search(r"['\"]([\w.]+)['\"]\s*\)", str(kwargs.get("to") or ""))
        vals = {"n": n if n is not None else "Some", "s": "" if n == 1 else "s", "v": "s" if n == 1 else "", "have": "has" if n == 1 else "have",
                "col": str(kwargs["column_name"]).strip('"`'), "model": model, "to": to.group(1) if to else "the parent",
                "values": ", ".join("`%s`" % v for v in (kwargs.get("values") or []))}
        why = text.format(**vals)
        limit = f.name if f.name.startswith(kind) else "%s (%s)" % (f.name, kind)
        cause = Cause("Test `%s` failed: %s" % (limit, head), why, [show] + [x.format(**vals) for x in fixes], place=where(f, []))
    else:
        what = "The test query returned %s row%s." % (n if n is not None else "some", "" if n == 1 else "s")
        if re.search(r"^test.*\.sql$|^tests/", f.path):
            what += " It is a singular test: every row it returns is a problem row."
        cause = Cause("Test `%s` failed" % f.name, what,
                      [show, "Decide whether the data or the test is wrong before you change either."], place=where(f, []))
    # the same column already failing in a parent
    col = str(kwargs.get("column_name") or "").lower()
    up = project.ancestors(model_uid) if model_uid else set()
    for other in run.failures:
        if other is f or other.kind != "test" or not col:
            continue
        ometa = (project.nodes.get(other.uid) or {}).get("test_metadata") or {}
        if ometa.get("name") == meta.get("name") and str((ometa.get("kwargs") or {}).get("column_name") or "").lower() == col \
                and tested(other, project) in up:
            cause.fix.insert(0, "Probably the same problem as `%s`, which failed further upstream. Fix that one first." % other.name)
            break
    return cause


def tested(f, project):
    node = project.nodes.get(f.uid) or {}
    if node.get("attached_node"):
        return node["attached_node"]
    model_arg = re.search(r"ref\(\s*['\"](\w+)", str(((node.get("test_metadata") or {}).get("kwargs") or {}).get("model") or ""))
    if model_arg and model_arg.group(1) in project.by_name:
        return project.by_name[model_arg.group(1)]
    deps = [p for p in project.parents(f.uid) if p in project.nodes] if f.uid else []
    return deps[-1] if deps else None


# (regex, title, why, fixes, scope). Groups fill {0}, {1}. scope "all" = one cause for the whole run.
SIMPLE = [
    (r"port (\d+) failed: Connection refused|Connection refused|\[Errno 111\]", "The database refused the connection",
     "Nothing listens on that host and port.",
     ["Check `host` and `port` in `profiles.yml` (`dbt debug` prints them) and that the database is running.",
      "In CI or Docker, `localhost` is the container itself. Use the service name of the database."], "all"),
    (r"could not translate host name \"(.*?)\"|Name or service not known|getaddrinfo failed|nodename nor servname", "The database host name was not found",
     "DNS does not know the host.",
     ["Check `host` in `profiles.yml` for a typo, a `https://` prefix or an unset environment variable.",
      "If the name exists only on a private network, connect the VPN or run the job inside that network."], "all"),
    (r"password authentication failed for user \"(.*?)\"|Incorrect username or password|no password supplied|Login failed for user|invalid_grant|JWT token is invalid",
     "The database rejected the login", "The host was reached; user, password or key is wrong.",
     ["Check that the variable behind `password` or the key is set in this environment: an unset CI secret gives an empty value.",
      "Run `dbt debug --target TARGET` to test the login alone."], "all"),
    (r"FATAL: +database \"(.*?)\" does not exist", "Database `{0}` does not exist on this server", "The login works, the database name is wrong.",
     ["Correct `dbname` in `profiles.yml`, or create the database."], "all"),
    (r"(?:Connection|connect\w*|Operation) timed out|timeout expired|could not connect to server|Could not connect to|server closed the connection unexpectedly|SSL SYSCALL",
     "The connection to the database failed or dropped", "The network path or the server's connection limit is the usual reason.",
     ["Check the firewall or IP allow list of the warehouse: CI runners use changing addresses.",
      "If it happens in the middle of a run, lower `threads` and set `retries` in `profiles.yml`."], "all"),
    (r"too many (?:clients|connections)|remaining connection slots", "The database has no free connections", "dbt opens one connection per thread.",
     ["Lower `threads` in `profiles.yml`, or run jobs one after the other."], "all"),
    (r"Could not set lock on file|Conflicting lock is held", "Another program has the DuckDB file open", "DuckDB lets only one process write to a file.",
     ["Close the other program (a notebook, DBeaver or a second dbt). The message names its process id."], "all"),
    (r"Could not find profile named '(.*?)'", "Profile `{0}` is not in profiles.yml", "`profile:` in `dbt_project.yml` and the top key in `profiles.yml` must be the same.",
     ["Correct one of the two names.",
      "In CI, check which file dbt reads: `--profiles-dir`, then `DBT_PROFILES_DIR`, then the current folder, then `~/.dbt`."], "all"),
    (r"does not have a target named '(.*?)'", "Target `{0}` is not in the profile", "The value of `--target` has no entry under `outputs:`.",
     ["Add the target to `profiles.yml` or correct the option."], "all"),
    (r"Could not find adapter type (\w+)", "The adapter `{0}` is not installed", "dbt-core has no database driver of its own.",
     ["Install it in the same environment: `python -m pip install dbt-{0}`."], "all"),
    (r"Env var required but not provided: '(\w+)'", "Environment variable `{0}` is not set", "`env_var('{0}')` has no default, so dbt stops while it reads the project.",
     ["Set `{0}` in this shell or in the CI job (also for jobs that only run `dbt parse` or `dbt docs`).",
      "If a default makes sense, write `env_var('{0}', 'DEFAULT')`. Do not do that for passwords."], "all"),
    (r"Run \"dbt deps\" to install package dependencies", "The packages are not installed", "`packages.yml` lists packages that are not in `dbt_packages`.",
     ["Run `dbt deps`. In CI, run it before every other dbt command; `dbt_packages` is not in git."], "all"),
    (r"This version of dbt is not supported with the '(.*?)' package", "Package `{0}` does not support this dbt version", "The package sets `require-dbt-version`.",
     ["Raise the package version in `packages.yml` and run `dbt deps`.", "`--no-version-check` only skips the check."], "all"),
    (r"No dbt_project.yml found", "dbt was started outside the project folder", "There is no `dbt_project.yml` here.",
     ["Change to the project folder or add `--project-dir PATH`."], "all"),
    (r"dbt found two \w+ with the name \"(.*?)\"", "Two files have the name `{0}`", "Names must be unique in the whole project, also across folders.",
     ["Rename or delete one of the files in the message. Look for a copy left in an old folder.", "Then update the `ref()` calls that meant the renamed one."], "all"),
    (r"two resources with the database representation \"?(.*?)\"?\.", "Two models write to the same table `{0}`", "Their database, schema and alias are equal.",
     ["Give one of them another `alias` or `schema`."], "all"),
    (r"Found a cycle: (.*)", "The models depend on each other in a circle", "{0}",
     ["Read the chain above. One of the `ref()` calls must go: move the shared logic to a new model that both use."], "all"),
    (r"Syntax error near line (\d+)", "A YAML file cannot be read (line {0})", "Usually the indentation: a list item starts at another column than the items above it.",
     ["Open the file named in the message at line {0} and line it up with its neighbours. Use spaces, not tabs.",
      "Quote values that start with `{{` or contain `: `."], "all"),
    (r"Unexpected end of template|Encountered unknown tag '(\w+)'|expected token '.*?', got '.*?'|unexpected '(.*?)'|Missing end of comment tag", "The Jinja code is not complete",
     "A `{% if %}`, `{% for %}` or `{{ }}` is not closed, or closed in the wrong place.",
     ["The message names the block. Add the missing `{% endif %}`, `{% endfor %}` or bracket.",
      "Jinja inside an SQL comment `--` still runs. Use `{# #}` to switch code off."], "node"),
    (r"'None' has no attribute '(\w+)'", "Query results are used while dbt is still reading the project",
     "On the first pass dbt runs no queries, so `run_query()` returns None. dbt's own hint about a missing macro is misleading here.",
     ["Put the code that uses the result inside `{% if execute %} ... {% endif %}`, and set an empty default for the first pass.",
      "Keep `ref()` calls outside that block."], "node"),
    (r"unable to infer all dependencies for the model", "A `ref()` is hidden inside an `if` block", "dbt did not see the `ref()` on the first pass, so it does not know the build order.",
     ["Add the comment line from the message to the top of the model, exactly as printed: `-- depends_on: {{ ref('...') }}`."], "node"),
    (r"Required var '(\w+)' not found in config", "Variable `{0}` has no value", "`var('{0}')` has no default and nothing sets it.",
     ["Set it for one run: `--vars '{{\"{0}\": \"VALUE\"}}'`, or for good under `vars:` in `dbt_project.yml`.",
      "Or give a default: `var('{0}', 'DEFAULT')`."], "node"),
    (r"incremental strategy '(.*?)' is not valid for this adapter", "Incremental strategy `{0}` is not available here", "The adapter version does not support it.",
     ["Upgrade the adapter, or use a strategy it knows. `merge` on Postgres needs Postgres 15 and dbt-postgres 1.6 or newer; "
      "`delete+insert` works on older ones."], "node"),
    (r"permission denied for (\w+) (\S+)", "The dbt user has no right on {0} `{1}`", "The login works, the privilege is missing.",
     ["Ask an owner to grant it. dbt needs CREATE on its own database or schema and SELECT on the source tables.",
      "For tables made later by another tool, set default privileges too, or the error returns with the next new table."], "node"),
    (r"must be owner of (?:\w+ )?(\S+)", "The dbt user does not own `{0}`", "Another user created it, so dbt may not replace it.",
     ["Transfer the ownership to the dbt role, or drop the old object. Always run a target with the same role."], "node"),
    (r"Insufficient privileges to operate on (\w+) '(.*?)'|Access Denied: (?:\w+ )?(\S+)", "The dbt role lacks a privilege",
     "The login works, the privilege is missing.", ["Grant the role named in the message the right it lacks, on the object it names."], "node"),
    (r"relation \"(.*?)\" already exists|TABLE_OR_VIEW_ALREADY_EXISTS|Already Exists: Table", "Two runs built the same table at the same time",
     "dbt drops and renames its own tables, so this appears when another run works in the same schema.",
     ["Check for an overlapping job, or a colleague using the same target schema. Then run again.",
      "Give each developer and each CI job its own schema, and let scheduled jobs wait for each other."], "node"),
    (r"deadlock detected|could not serialize access|Transaction .* (?:aborted|conflict)|concurrent update|ConcurrentAppendException|tuple concurrently updated", "Another session changed the same table at the same time",
     "The database cancelled this statement to protect the other one.",
     ["Run it again with `dbt retry`. If it returns, find the overlapping job or lower `threads`."], "node"),
    (r"cannot drop .*? because other objects depend on it", "Other views depend on the table dbt wants to replace", "Something outside this project, or an old view, reads the table.",
     ["The DETAIL lines name the objects. Drop or move them, or bring them into the project as models.", "On Redshift, `bind: false` on views prevents this."], "node"),
    (r"statement timeout|Query exceeded .*?timeout|Statement reached its statement or warehouse timeout|Job timed out|Operation did not complete within", "The query took longer than the time limit",
     "The limit comes from the database role, the warehouse or `job_execution_timeout_seconds`.",
     ["Compare with earlier runs: did the input grow, or did a join multiply the rows?",
      "Make the model incremental or filter earlier. Raise the limit only when the time is justified."], "node"),
    (r"Resources exceeded|out of memory|Out of Memory Error|could not write to file .*?No space|No space left on device|disk full", "The warehouse ran out of memory or disk", "The query needs more than one worker or the disk can hold.",
     ["Look for a join that multiplies rows, a big ORDER BY without LIMIT, or a window over the whole table.", "Build it in steps, or incrementally."], "node"),
    (r"violates (not-null|unique|check|foreign key) constraint|NOT NULL constraint failed|Duplicate key .* violates|NULL result in a non-nullable column", "The rows break a constraint of the table",
     "The model declares constraints, and new rows do not fit.",
     ["The message names the column and often the value. Fix the rows in the staging model."], "node"),
    (r"value too long for type ([\w ]+\(\d+\))|String '.*?' is too long|Value too long", "A text is longer than the column", "The existing table or seed has a narrower type than the new data.",
     ["Cast to a wider type in the model. An existing incremental table keeps the old width until `--full-refresh`.", "For a seed, set `+column_types`."], "node"),
    (r"UNION (?:types|query|could not)|Set operations can only|queries in UNION|NUM_COLUMNS_MISMATCH|invalid number of result columns for set operator", "The parts of a UNION do not match", "Every part needs the same number of columns, in the same order and of the same types.",
     ["List the columns by name in every part instead of `select *`."], "node"),
    (r"division by zero|divide by zero|Division by zero", "Division by zero", "At least one row has 0 as the divisor.",
     ["Write `x / nullif(y, 0)`, which gives NULL, and decide how reports should show NULL."], "node"),
    (r"column reference \"(.*?)\" is ambiguous|Ambiguous reference to column name \"(.*?)\"|Column name (\w+) is ambiguous|ambiguous column name '(.*?)'|AMBIGUOUS_REFERENCE", "Column `{0}` exists in more than one joined table",
     "The database does not know which one you mean.", ["Put the table alias in front of it. After a left join, take it from the left table, or it can be NULL."], "node"),
    (r"column \"(.*?)\" must appear in the GROUP BY|\[?'?\"?([\w.]+)\"?'? is not a valid group by expression|SELECT list expression references column (\w+) which is neither grouped|MISSING_AGGREGATION", "Column `{0}` is not in GROUP BY",
     "The query groups rows, so each other column must be grouped or aggregated.",
     ["Add it to GROUP BY if there should be one row per value. Otherwise wrap it in `max()` or `any_value()`.",
      "With `group by 1, 2`, check the numbers after you add a column to the SELECT."], "node"),
    (r"function ([\w.]+)\(.*?\) does not exist|Function with name (\w+) does not exist|Function not found: ([\w.]+)|Unknown (?:user-defined )?functions? ([\w.]+)|UNRESOLVED_ROUTINE", "Function `{0}` does not exist in this database, or not for these types",
     "Either the name belongs to another warehouse, or an argument has the wrong type.",
     ["Use dbt's cross-database macros, such as `{{ dbt.datediff('a', 'b', 'day') }}` or `{{ dbt.dateadd(...) }}`.",
      "If the name is right, cast the arguments to the types the function takes."], "node"),
    (r"syntax error at (?:or near|end of) ?(.*)|Parser Error|Syntax error: (.*)|SQL compilation error:\s*syntax error|PARSE_SYNTAX_ERROR|Incorrect syntax near", "SQL syntax error",
     "The database could not read the compiled SQL. The mistake is often just before the place it names.",
     ["Open the compiled file under `target/compiled`: it shows what Jinja really produced.",
      "Usual causes: a comma after the last column or in front of FROM, a loop without `{% if not loop.last %},{% endif %}`, a semicolon at the end of the model."], "node"),
    (r"operator does not exist: (.*)|No matching signature for operator|is of type .* but expression is of type|Cannot compare values of type|DATATYPE_MISMATCH", "Two different types are compared or combined",
     "The database does not convert between them by itself.", ["Cast one side. For join keys, cast in both staging models so that every model uses one type."], "node"),
]


def fill(text, groups):
    for i, g in enumerate(groups):
        text = text.replace("{%d}" % i, g)
    return text.replace("{{\"", "{\"").replace("\"}}'", "\"}'")


def cause_simple(f, project, run):
    for rx, title, why, fix, scope in SIMPLE:
        m = re.search(rx, f.message, re.I)
        if not m:
            continue
        groups = [g.strip().strip('"') for g in m.groups() if g]
        if "{0}" in title and not groups:
            title = title.replace("`{0}`", "it").replace("it exists", "A column exists") if "{1}" not in title else "The dbt user lacks a right"
        word = groups[0].split(".")[-1] if groups and "`{0}`" in title and scope == "node" else None
        hits, raw = locate(f, project, word)
        if title.startswith("Division") and not hits and raw:
            hits = [n for n, l in enumerate(strip_line_comments(raw), 1) if re.search(r"\w\)?\s*/\s*[\w(]", l) and "{" not in l.split("/")[0][-2:]]
        place = where(f, hits)
        if title.startswith("A YAML file"):
            bad = re.search(r"Error reading \S+: (\S+\.ya?ml)", f.message)
            rel = bad.group(1) if bad else ""
            if project.root and rel and not os.path.isfile(os.path.join(project.root, rel)):
                for top in ("models", "seeds", "snapshots", "macros", "tests"):
                    if os.path.isfile(os.path.join(project.root, top, rel)):
                        rel = top + "/" + rel
                        break
            place = "`%s:%s`" % (rel, groups[0]) if bad else ""
        if title.startswith("The Jinja"):
            at = re.search(r"^\s*line (\d+)", f.message, re.M)
            place = "`%s:%s`" % (f.path, at.group(1)) if at and f.path else place
        cause = Cause(fill(title, groups), fill(why, groups), [fill(x, groups) for x in fix], place="" if scope == "all" and f.name == "the project" and
                      not title.startswith("A YAML") else place, scope=scope)
        if scope == "all":
            cause.key = "all:" + title
        elif rx.startswith("permission"):
            cause.key = "perm:" + " ".join(groups)
        return cause
    return None


def strip_line_comments(raw):
    return [re.sub(r"--.*", "", l) for l in raw.splitlines()]


def diagnose(f, project, run):
    if f.status == "killed":
        return Cause("The run was cut off", "The log has no summary and no error.",
                     ["Look at the CI job for a time limit, a cancelled job or an out-of-memory kill.", "Then run `dbt retry`, or the same command again."])
    if f.status == "cut":
        return Cause("%s `%s` failed, reason not in the log" % (f.kind.capitalize(), f.name), "The log ends before the message.",
                     ["Pass the `target` folder or the whole log to this script."], place="")
    if f.message.startswith("source data is stale"):
        name = f.message.split(": ")[1]
        return Cause("Source `%s` is stale" % name, "Its newest row is older than `error_after` allows. dbt itself works.",
                     ["Check the load job that fills the table. dbt cannot fix this.",
                      "If the source is loaded less often, for example not on weekends, change `error_after`, or set `freshness: null` for the table."])
    if f.status == "partial success":
        return Cause("Some batches of `%s` failed" % f.name, "The model is a microbatch model; the other batches are in the table.",
                     ["Open `logs/dbt.log` and search for the model's name to see each batch's error.", "`dbt retry` runs only the failed batches."], place=where(f, []))
    for rule in (cause_test, cause_contract, cause_ref, cause_undefined, cause_merge, cause_correlated, cause_cast, cause_relation, cause_column, cause_simple):
        got = rule(f, project, run)
        if got:
            return got
    hits, _ = locate(f, project)
    return Cause("dbt reported an error this script does not know", "Read the message below.",
                 ["Open the compiled SQL under `target/compiled` and run it in your SQL client to get closer to the cause."], place=where(f, hits))


# ---------------------------------------------------------------- report

def analyse(run, project):
    causes = {}
    for f in run.failures:
        c = diagnose(f, project, run)
        key = c.key or "node:%s:%s" % (f.uid or f.name, c.title)
        if key in causes:
            causes[key].failures.append(f)
            for name in c.rebuild:
                if name not in causes[key].rebuild:
                    causes[key].rebuild.append(name)
        else:
            c.failures = [f]
            causes[key] = c
    skipped_ids = {uid for _, uid in run.skipped if uid}
    blockers = {}
    for c in causes.values():
        roots = set()
        for f in c.failures:
            if f.kind == "test" and run.which in ("", "build"):
                roots |= set(project.parents(f.uid)) if f.uid else set()
            elif f.uid:
                roots.add(f.uid)
        reach = project.descendants(roots)
        c.blocks = sorted(reach & skipped_ids)
        c.reach = reach
        for uid in c.blocks:
            blockers.setdefault(uid, []).append(c)
    ordered = sorted(causes.values(), key=lambda c: (-len(c.blocks), any(f.kind == "test" for f in c.failures)))
    return ordered, blockers


def node_name(project, uid):
    return (project.nodes.get(uid) or project.exposures.get(uid) or {}).get("name") or uid


def plural(n, word):
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def cell(text):
    return str(text).replace("|", "\\|").replace("\n", " ")


def version_tuple(text):
    m = re.match(r"(\d+)\.(\d+)", text or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def quoted_vars(value):
    if not value:
        return ""
    return " --vars '%s'" % (value if isinstance(value, str) else json.dumps(value)).replace("'", "'\\''")


def rerun(run, project, causes):
    """Lines for the 'After the fix' section."""
    opts = (" --target %s" % run.target if run.target else "") + mask(quoted_vars(run.args.get("vars")))
    fatal = any(f.status == "fatal" for c in causes for f in c.failures)
    if fatal and re.match(r"The database|Database|The connection|The dbt user|Target|Profile|The adapter", causes[0].title):
        return ["Test the connection alone with `dbt debug%s`, then run your command again." % opts.split(" --vars")[0]]
    if fatal or any(f.status in ("killed",) for c in causes for f in c.failures):
        return ["Nothing was built after this point. Check the project with `dbt parse%s`, then run your command again." % opts] if fatal else []
    if all(f.kind == "source" for c in causes for f in c.failures):
        return ["Run `dbt source freshness%s` again." % opts]
    tests = [f for c in causes for f in c.failures if f.kind == "test"]
    names = []
    for c in causes:
        for n in c.rebuild:
            names.append(n)
        for f in c.failures:
            uid = tested(f, project) if f.kind == "test" else None
            if f.kind == "test" and not uid or f.kind == "unit_test" and not (project.nodes.get(f.uid) or {}).get("model"):
                continue
            names.append(node_name(project, uid) if uid else (project.nodes.get(f.uid) or {}).get("model") or f.name if f.kind == "unit_test" else f.name)
    # a node downstream of another selected node is already included by the "+"
    uids = {n: project.by_name.get(n) for n in names}
    uniq = []
    for n in names:
        covered = uids[n] and any(o != n and uids[o] and uids[n] in project.descendants([uids[o]]) for o in uids)
        if n not in uniq and not covered:
            uniq.append(n)
    out = []
    if uniq and len(uniq) <= 12:
        only_models = all((project.nodes.get(uids[n]) or {}).get("resource_type", "model") == "model" for n in uniq)
        verb = "run" if run.which == "run" and not tests and only_models else "build"
        out.append("Run the changed models and everything after them:\n\n  ```bash\n  dbt %s -s %s%s\n  ```" % (verb, " ".join(n + "+" for n in uniq), opts))
        out.append("If you changed a parent model too, add it to the list.")
    if any(c.full_refresh for c in causes):
        full = sorted({f.name for c in causes if c.full_refresh for f in c.failures})
        out.append("For %s only, a rebuild with `--full-refresh` comes first. Do not add the option to the whole run: it rebuilds every incremental table and reloads every seed."
                   % ", ".join("`%s`" % n for n in full))
    v = version_tuple(run.version)
    if tests and not uniq:
        out.append("Rebuild the tested models together with their tests: `dbt build -s MODEL+%s`." % opts)
    if tests:
        if not v or v >= (1, 6):
            out.append("Do not use `dbt retry` after you changed a model because of a failed test. It repeats the test but does not rebuild the tested model, "
                       "so the test fails again on the old table.")
    elif v and v >= (1, 6) and not any(c.rebuild or c.full_refresh for c in causes):
        out.append("`dbt retry` is enough when you changed only the models that failed. It does not rebuild models that succeeded, "
                   "such as a staging model you corrected.")
    return out


def report(run, project, causes, blockers):
    out = ["# dbt failure report", ""]
    facts = []
    if run.version:
        facts.append("dbt " + run.version)
    if project.adapter:
        facts.append(project.adapter)
    if run.command:
        facts.append("`%s`" % run.command)
    if run.when:
        facts.append(run.when + " UTC")
    if facts:
        out += [", ".join(facts), ""]
    if run.nothing is not None and not run.failures:
        out += ["**Verdict: dbt ran nothing, and still exits with code 0.**", ""]
        for sel in run.nothing:
            word = re.sub(r"^[\w.]*:|[+@]|^\d+|\d+$", "", sel)
            guess = closest(word, project.names("model", "seed", "snapshot"), 0.72)
            out.append("- `%s` matches no enabled model, seed, snapshot or test.%s" % (sel, " Closest name: `%s`." % guess if guess else ""))
        if not run.nothing:
            out.append("- The run selected no nodes. Check `--select`, `--exclude` and `enabled:` in the configs.")
        out.append("- Test a selection with `dbt ls -s SELECTION`. In CI, fail the job when the list is empty.")
        out += ["", *("- " + n for n in run.notes)]
        return "\n".join(out).rstrip() + "\n"
    if not run.failures:
        out.append("**Verdict: nothing failed.** %s succeeded%s." % (plural(run.ok, "node"), ", %s" % plural(len(run.warnings), "warning") if run.warnings else ""))
    else:
        fatal = any(f.status == "fatal" for f in run.failures)
        n_test = sum(f.kind in ("test", "unit_test") and f.status in ("fail", "cut") for f in run.failures)
        n_err = len(run.failures) - n_test
        if fatal:
            verdict = "dbt stopped before it built anything: %s." % re.sub(r"^[A-Z](?=[a-z ])", lambda m: m.group(0).lower(), causes[0].title)
        else:
            bits = ([plural(n_err, "error")] if n_err else []) + ([plural(n_test, "failed test")] if n_test else [])
            verdict = " and ".join(bits) + (" from %s" % plural(len(causes), "cause") if len(run.failures) > 1 else "")
            models = [u for u, _ in ((uid, n) for n, uid in run.skipped)]
            count = len([1 for n, u in run.skipped if not (u or "").startswith(("exposure.", "test.", "unit_test."))])
            verdict += ", %s skipped because of %s." % (plural(count, "model"), "them" if len(run.failures) > 1 else "it") if models and count else "."
        out.append("**Verdict: %s**" % verdict)
        dash = sorted({node_name(project, u) for c in causes for u in c.reach if u.startswith("exposure.")})
        built = [f for f in run.failures if f.kind == "test"]
        if dash and not fatal:
            out += ["", "Reports that use the affected models: %s. %s" % (", ".join("`%s`" % d for d in dash),
                    "Until the fix is in, they show the data of the last good run." if run.skipped or not built
                    else "Their tables may already hold the bad rows.")]
        if built and not fatal:
            names = sorted({node_name(project, tested(f, project)) for f in built if tested(f, project)})
            if names:
                out += ["", "Tests run after the model is built, so %s already %s the rows that failed the test." %
                        (", ".join("`%s`" % n for n in names[:6]) + (" and others" if len(names) > 6 else ""), "contains" if len(names) == 1 else "contain")]
    for n in run.notes:
        out += ["", "> " + n]
    if run.failures:
        out += ["", "## What to fix" + (" (most blocked models first)" if len(causes) > 1 and any(c.blocks for c in causes) else "")]
        for i, c in enumerate(causes, 1):
            out += ["", "### %d. %s" % (i, c.title), "", c.why, ""]
            shown = [f for f in c.failures if f.name not in ("the project", "the run")]
            if len(shown) > 1:
                out.append("- **Nodes (%d):** %s%s" % (len(shown), ", ".join("`%s`" % f.name for f in shown[:10]), ", ..." if len(shown) > 10 else ""))
            elif shown and "`%s`" % shown[0].name not in c.title:
                out.append("- **%s:** `%s`" % (shown[0].kind.replace("_", " ").capitalize() or "Node", shown[0].name))
            files = list(dict.fromkeys(f.path for f in shown if f.path))
            if len(files) > 1:
                out.append("- **Where:** %s%s" % (", ".join("`%s`" % p for p in files[:6]), ", ..." if len(files) > 6 else ""))
            elif c.place:
                out.append("- **Where:** %s" % c.place)
            if c.blocks:
                names = [node_name(project, u) for u in c.blocks]
                out.append("- **Blocks:** %s%s" % (", ".join("`%s`" % n for n in names[:8]), " and %d more" % (len(names) - 8) if len(names) > 8 else ""))
            msg = c.failures[0].message
            if msg and not msg.startswith(("Got ", "source data is stale", "log ends")):
                lines = [l for l in msg.splitlines() if l.strip()]
                out += ["- **Message:**", "", "  ```text"] + ["  " + l[:200] for l in lines[:14]] + (["  ..."] if len(lines) > 14 else []) + ["  ```", ""]
            out.append("- **Fix:**")
            out += ["  - " + x for x in c.fix]
    if run.failures and blockers:
        multi = {u: cs for u, cs in blockers.items() if len(cs) > 1}
        same = {tuple(sorted(causes.index(c) + 1 for c in cs)) for cs in blockers.values()}
        if multi and len(same) == 1:
            out += ["", "The %d skipped nodes all wait for %s. Fixing only one of them is not enough." %
                    (len(blockers), " and ".join(filter(None, [", ".join(map(str, sorted(same)[0][:-1])), str(sorted(same)[0][-1])])))]
        elif multi:
            out += ["", "## Skipped models that wait for more than one fix", "", "| Skipped | Waits for |", "|---|---|"]
            rows = sorted(multi.items(), key=lambda kv: node_name(project, kv[0]))
            for uid, cs in rows[:15]:
                out.append("| `%s` | %s |" % (node_name(project, uid), ", ".join(str(causes.index(c) + 1) for c in sorted(cs, key=causes.index))))
            if len(rows) > 15:
                out.append("| %d more | |" % (len(rows) - 15))
    if run.failures:
        steps = rerun(run, project, causes)
        if steps:
            out += ["", "## After the fix", ""] + ["- " + s for s in steps]
    if run.warnings:
        out += ["", "## Warnings (did not fail the run)", "", "| Test | Result | File |", "|---|---|---|"]
        for f in run.warnings[:20]:
            out.append("| `%s` | %s | `%s` |" % (cell(f.name), cell((f.message.splitlines() or [""])[0]), cell(f.path)))
    return "\n".join(out).rstrip() + "\n"


def as_json(run, project, causes):
    return {
        "dbt_version": run.version, "command": run.command, "generated_at": run.when, "adapter": project.adapter,
        "ran_nothing": run.nothing is not None and not run.failures, "succeeded": run.ok,
        "causes": [{"title": c.title, "why": c.why, "where": c.place.replace("`", ""), "fix": c.fix,
                    "blocks": [node_name(project, u) for u in c.blocks],
                    "nodes": [{"name": f.name, "type": f.kind, "file": f.path, "status": f.status, "failures": f.count, "message": f.message}
                              for f in c.failures]} for c in causes],
        "skipped": [n for n, _ in run.skipped], "warnings": [f.name for f in run.warnings], "notes": run.notes,
        "after_fix": rerun(run, project, causes) if run.failures else [],
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Explain why a dbt run, build or test failed.",
                                 epilog="Exit codes: 0 nothing failed, 1 problems found, 2 input not recognised.")
    ap.add_argument("input", help="target folder, project folder, run_results.json, logs/dbt.log, a CI log, or - for stdin")
    ap.add_argument("--project", metavar="DIR", help="dbt project folder, for closest names and line numbers when the input is a log")
    ap.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if args.project and not os.path.isdir(args.project):
        print("Not a folder: %s" % args.project, file=sys.stderr)
        return 2
    try:
        run, project = load(args.input, args.project)
    except InputError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    causes, blockers = analyse(run, project)
    if args.json:
        print(json.dumps(as_json(run, project, causes), indent=2, ensure_ascii=False))
    else:
        print(report(run, project, causes, blockers), end="")
    return 1 if run.failures or run.nothing is not None else 0


if __name__ == "__main__":
    sys.exit(main())
