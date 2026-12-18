#!/usr/bin/env python3
"""System design interview simulator: plan a session, check estimate arithmetic, score a write-up.

Commands:
  list                         the problem bank
  plan  [--level L] [--job-ad FILE] [--count N] [--problem ID]
  show  ID [--interviewer]     the prompt (and the interviewer's notes)
  math  FILE                   check every calculation in a write-up
  score ID FILE [--level L]    score a write-up against the rubric

Standard library only. No network. Markdown by default, --json for machines.
Exit codes: 0 fine, 1 problems found (score under 60 or an arithmetic error), 2 input not recognised.
"""
import argparse
import json
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LEVELS = ("mid", "senior", "staff")


class InputError(Exception):
    pass


def load_bank():
    with open(os.path.join(HERE, "problems.json"), encoding="utf-8") as fh:
        return json.load(fh)


def find_problem(bank, pid):
    for p in bank["problems"]:
        if p["id"] == pid:
            return p
    ids = ", ".join(p["id"] for p in bank["problems"])
    raise InputError("unknown problem '%s'. Known problems: %s" % (pid, ids))


def read_text(path):
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        raise InputError("cannot read %s: %s" % (path, exc.strerror or exc))
    if b"\x00" in raw[:4096]:
        raise InputError("%s looks like a binary file; save the write-up as plain text or Markdown" % path)
    text = raw.decode("utf-8", errors="replace")
    if not text.strip():
        raise InputError("%s is empty" % path)
    return text


# ---------------------------------------------------------------- numbers

SCALE = {
    "k": 1e3, "thousand": 1e3, "ribu": 1e3,
    "m": 1e6, "mil": 1e6, "million": 1e6, "juta": 1e6, "mn": 1e6,
    "b": 1e9, "bn": 1e9, "billion": 1e9, "miliar": 1e9,
    "t": 1e12, "trillion": 1e12,
}
BYTES = {"bytes": 1, "byte": 1, "kb": 1e3, "mb": 1e6, "gb": 1e9, "tb": 1e12, "pb": 1e15, "eb": 1e18,
         "kib": 1024.0, "mib": 1024.0 ** 2, "gib": 1024.0 ** 3, "tib": 1024.0 ** 4, "pib": 1024.0 ** 5}

NUM_RE = re.compile(
    r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?:[eE](\d+))?"
    r"(?:\s?(%|[kKmMgGtTpPeE]i?[bB]\b|bytes?\b|thousand\b|million\b|billion\b|trillion\b|"
    r"ribu\b|juta\b|miliar\b|mil\b|mn\b|bn\b|[kKmMbBtT]\b))?"
)
WORD_RE = re.compile(r"[A-Za-z_][A-Za-z_'-]*")
REL_RE = re.compile(r"~=|≈|≃|=>|->|→|==|=")


def tokenize(line):
    """Turn one line into tokens: ('num', value, is_bytes, text), ('op', ch), ('lp',), ('rp',),
    ('rel', text), ('sep',), ('word', text)."""
    toks = []
    i, n = 0, len(line)
    while i < n:
        ch = line[i]
        if ch.isspace():
            i += 1
            continue
        m = NUM_RE.match(line, i)
        if m and (i == 0 or not (line[i - 1].isalnum() or line[i - 1] == ".")):
            whole, frac, exp, suf = m.group(1), m.group(2) or "", m.group(3), m.group(4)
            val = float(whole.replace(",", "") + frac)
            if exp:
                val *= 10 ** int(exp)
            is_bytes = False
            if suf:
                s = suf.lower()
                if s == "%":
                    val /= 100.0
                elif s in BYTES:
                    val *= BYTES[s]
                    is_bytes = True
                elif s in SCALE:
                    val *= SCALE[s]
            toks.append(("num", val, is_bytes, m.group(0).strip()))
            i = m.end()
            continue
        rm = REL_RE.match(line, i)
        if rm:
            toks.append(("rel", rm.group(0)))
            i = rm.end()
            continue
        nxt = line[i + 1:].lstrip()[:1]
        if ch in "*×·" or (ch in "xX" and (i + 1 < n) and (line[i + 1] in " (" or line[i + 1].isdigit())
                            and (nxt.isdigit() or nxt == "(") and _has_num_before(toks)):
            if ch == "*" and line[i + 1:i + 2] == "*":
                toks.append(("op", "^"))
                i += 2
                continue
            toks.append(("op", "*"))
            i += 1
            continue
        if ch in "/÷":
            if nxt.isdigit() or nxt == "(":
                toks.append(("op", "/"))
            else:
                toks.append(("word", "/"))  # "requests/day": a unit, not a division
            i += 1
            continue
        if ch == "+":
            toks.append(("op", "+"))
            i += 1
            continue
        if ch == "^":
            toks.append(("op", "^"))
            i += 1
            continue
        if ch == "(":
            toks.append(("lp",))
            i += 1
            continue
        if ch == ")":
            toks.append(("rp",))
            i += 1
            continue
        if ch == "~":
            i += 1  # "~12K" marks an approximation; not a relation on its own
            continue
        if ch in ",;:|-–—\n" or (ch == "." and (i + 1 >= n or not line[i + 1].isdigit())):
            toks.append(("sep",))
            i += 1
            continue
        wm = WORD_RE.match(line, i)
        if wm:
            w = wm.group(0)
            if w.lower() == "of" and toks and toks[-1][0] == "num" and toks[-1][3].endswith("%"):
                toks.append(("op", "*"))
            else:
                toks.append(("word", w))
            i = wm.end()
            continue
        toks.append(("word", ch))
        i += 1
    return toks


def _has_num_before(toks):
    for t in reversed(toks):
        if t[0] in ("num", "rp"):
            return True
        if t[0] in ("sep", "rel", "op"):
            return False
    return False


def split_runs(segment):
    """Split a segment (tokens between separators/relations) into arithmetic runs.
    Words are ignored inside a run; two numbers with no operator between them start a new run."""
    runs, cur = [], []
    last_kind = None
    for t in segment:
        k = t[0]
        if k == "word":
            continue
        if k in ("num", "lp") and last_kind in ("num", "rp"):
            runs.append(cur)
            cur = []
        cur.append(t)
        last_kind = k
    if cur:
        runs.append(cur)
    return [_trim(r) for r in runs if any(t[0] == "num" for t in r)]


def _trim(run):
    # drop empty "( )" pairs left by words in parentheses, dangling operators and unbalanced parens
    changed = True
    while changed:
        changed = False
        for j in range(len(run) - 1):
            if run[j][0] == "lp" and run[j + 1][0] == "rp":
                run = run[:j] + run[j + 2:]
                changed = True
                break
    while run and run[0][0] in ("op", "rp"):
        run = run[1:]
    while run and run[-1][0] in ("op", "lp"):
        run = run[:-1]
    depth = 0
    for t in run:
        if t[0] == "lp":
            depth += 1
        elif t[0] == "rp":
            depth -= 1
    while depth > 0 and run and run[0][0] == "lp":
        run = run[1:]
        depth -= 1
    while depth < 0 and run and run[-1][0] == "rp":
        run = run[:-1]
        depth += 1
    return run


class _Parser(object):
    def __init__(self, toks):
        self.t = toks
        self.i = 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else None

    def eat(self):
        tok = self.t[self.i]
        self.i += 1
        return tok

    def expr(self):
        v = self.term()
        while self.peek() and self.peek()[0] == "op" and self.peek()[1] == "+":
            self.eat()
            v += self.term()
        return v

    def term(self):
        v = self.power()
        while self.peek() and self.peek()[0] == "op" and self.peek()[1] in "*/":
            op = self.eat()[1]
            r = self.power()
            if op == "*":
                v *= r
            else:
                if r == 0:
                    raise ValueError("division by zero")
                v /= r
        return v

    def power(self):
        v = self.atom()
        if self.peek() and self.peek()[0] == "op" and self.peek()[1] == "^":
            self.eat()
            e = self.power()
            if abs(e) > 40:
                raise ValueError("exponent too large")
            v = v ** e
        return v

    def atom(self):
        tok = self.peek()
        if tok is None:
            raise ValueError("unexpected end")
        if tok[0] == "num":
            self.eat()
            return tok[1]
        if tok[0] == "lp":
            self.eat()
            v = self.expr()
            if not self.peek() or self.peek()[0] != "rp":
                raise ValueError("missing )")
            self.eat()
            return v
        raise ValueError("unexpected token")


def evaluate(run):
    p = _Parser(run)
    v = p.expr()
    if p.i != len(run):
        raise ValueError("trailing tokens")
    return v


def run_text(run):
    out = []
    for t in run:
        if t[0] == "num":
            out.append(t[3])
        elif t[0] == "op":
            out.append({"*": "×", "/": "/", "+": "+", "^": "^"}[t[1]])
        elif t[0] == "lp":
            out.append("(")
        elif t[0] == "rp":
            out.append(")")
    s = " ".join(out)
    return s.replace("( ", "(").replace(" )", ")")


RESULT_UNITS = {"qps", "rps", "tps", "writes", "reads", "requests", "messages", "msgs", "links", "urls", "users",
                "servers", "nodes", "machines", "records", "rows", "events", "entries", "connections", "pages"}


def _leading_number(run):
    if run and run[0][0] == "num":
        return [run[0]]
    return run


def _result_before_rel(segment):
    """True when the segment ends with a number (plus at most a result unit), as in '6B links = ...'."""
    for t in reversed(segment):
        if t[0] == "num":
            return True
        if t[0] == "word" and t[1].lower() in RESULT_UNITS:
            continue
        return False
    return False


def run_bytes(run):
    return any(t[0] == "num" and t[2] for t in run)


def has_op(run):
    return any(t[0] == "op" for t in run)


HINTS = [
    (1000.0, "off by about 1,000x: check the K/M/B or KB/MB/GB suffix"),
    (1e6, "off by about 1,000,000x: a suffix was skipped twice (K vs B, KB vs GB)"),
    (1024.0, "off by about 1,024x: a binary/decimal unit mix-up plus a suffix slip"),
    (86400.0, "off by about 86,400x: a per-day figure was used as per-second (or the other way round)"),
    (3600.0, "off by about 3,600x: per-hour vs per-second mix-up"),
    (60.0, "off by about 60x: per-minute vs per-second mix-up"),
    (24.0, "off by about 24x: hours in a day missing or applied twice"),
    (30.0, "off by about 30x: days in a month missing or applied twice"),
    (365.0, "off by about 365x: days in a year missing or applied twice"),
    (12.0, "off by about 12x: months in a year missing or applied twice"),
    (8.0, "off by about 8x: bits vs bytes"),
    (100.0, "off by about 100x: two zeros lost or added"),
    (10.0, "off by about 10x: a zero lost or added"),
]


def classify(computed, stated):
    if computed <= 0 or stated <= 0:
        return "skip", ""
    r = max(computed / stated, stated / computed)
    if r <= 1.15:
        return "ok", ""
    if r <= 1.6:
        return "rounded", "rounded loosely (%.0f%% apart); fine for an estimate if you say so" % ((r - 1) * 100)
    best = min(HINTS, key=lambda h: abs(math.log(r) - math.log(h[0])))
    if abs(math.log(r) - math.log(best[0])) <= math.log(1.2):
        return "wrong", best[1]
    return "wrong", "off by %sx: redo this step" % human(r)


def check_math(text):
    """Find every 'expression = result' in the text and recompute it."""
    results = []
    for lineno, line in enumerate(text.splitlines(), 1):
        toks = tokenize(line)
        clauses, cur = [], []
        for t in toks:
            if t[0] == "sep":
                clauses.append(cur)
                cur = []
            else:
                cur.append(t)
        clauses.append(cur)
        for clause in clauses:
            segs, cur, rels = [], [], []
            for t in clause:
                if t[0] == "rel":
                    segs.append(cur)
                    rels.append(t[1])
                    cur = []
                else:
                    cur.append(t)
            segs.append(cur)
            for k in range(len(rels)):
                left_runs = split_runs(segs[k])
                right_runs = split_runs(segs[k + 1])
                if not left_runs or not right_runs:
                    continue
                L, R = left_runs[-1], right_runs[0]
                if k + 1 < len(rels) and has_op(R):
                    # "a × b = c × d = e": the middle segment starts with the result of the first step
                    R = _leading_number(R)
                if not has_op(L) and has_op(R) and not _result_before_rel(segs[k]):
                    # "Storage for 5 years = 6B × 500 bytes": the left number is part of a label
                    continue
                if not (has_op(L) or has_op(R)):
                    continue
                try:
                    lv, rv = evaluate(L), evaluate(R)
                except (ValueError, OverflowError, ZeroDivisionError):
                    continue
                if has_op(R) and not has_op(L):
                    computed, stated, expr, claim, cb = rv, lv, run_text(R), run_text(L), run_bytes(R)
                else:
                    computed, stated, expr, claim, cb = lv, rv, run_text(L), run_text(R), run_bytes(L)
                verdict, hint = classify(computed, stated)
                if verdict == "skip":
                    continue
                results.append({
                    "line": lineno, "expression": expr, "stated": claim,
                    "computed": computed, "bytes": cb, "verdict": verdict, "hint": hint,
                    "source": line.strip()[:160],
                })
    return results


def human(v, is_bytes=False):
    if is_bytes:
        for unit, f in (("PB", 1e15), ("TB", 1e12), ("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
            if v >= f:
                return "%s %s" % (_short(v / f), unit)
        return "%s bytes" % _short(v)
    for unit, f in (("T", 1e12), ("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if v >= f:
            return "%s%s" % (_short(v / f), unit)
    return _short(v)


def _short(x):
    if x >= 100:
        return "%d" % round(x)
    if x >= 10:
        return ("%.1f" % x).rstrip("0").rstrip(".")
    return ("%.2f" % x).rstrip("0").rstrip(".")


# ---------------------------------------------------------------- rubric

RATE_RE = re.compile(r"qps|rps|tps|/\s?s(ec)?\b|per sec|/sec|per second|a second|each second|/detik|per detik", re.I)

DIMENSIONS = [
    # key, label, points, patterns, minimum hits for full points
    ("requirements", "Requirements and scope", 12,
     [r"functional|requirement|in scope|out of scope|non-functional|nfr\b",
      r"availab|latency|p99|p95|consisten|durab|sla\b|throughput",
      r"assum|clarif|question|we (will|won't) support|not (in|supporting)"], 3),
    ("estimates", "Capacity estimates", 15, [], 0),
    ("api", "API", 8,
     [r"\b(get|post|put|patch|delete)\s+/", r"\bapi\b|endpoint|rpc|grpc|graphql|request body|response"], 2),
    ("data_model", "Data model", 10,
     [r"schema|table|data model|columns?|fields?",
      r"primary key|partition key|index|shard key|\bpk\b|clustering key|sort key",
      r"sql|nosql|postgres|mysql|cassandra|dynamo|mongo|key[- ]value|wide.column|relational"], 3),
    ("high_level", "High-level design", 10,
     [r"load balancer|\blb\b|api gateway|gateway",
      r"service|server|worker",
      r"cache|redis|memcache|cdn",
      r"database|\bdb\b|store|storage",
      r"queue|kafka|stream|pub.?sub|sqs|rabbit"], 4),
    ("deep_dive", "Deep dive (problem-specific)", 20, [], 0),
    ("bottlenecks", "Bottlenecks and scaling", 10,
     [r"bottleneck|hot (key|spot|partition|row|shard)|hotspot|contention",
      r"shard|partition|consistent hash",
      r"replica|replicat|read replica|horizontal|scale out|autoscal"], 3),
    ("tradeoffs", "Trade-offs", 8,
     [r"trade.?off|downside|drawback|cost of|at the expense|we give up|cons?\b:",
      r"instead of|rather than|\bvs\.?\b|versus|compared (to|with)|alternative",
      r"because|so that|since|which means"], 3),
    ("failures", "Failures and operations", 7,
     [r"fail|outage|crash|down\b|unavailable",
      r"retry|idempot|failover|fallback|circuit breaker|timeout|backoff",
      r"monitor|alert|metric|dashboard|on.call|slo\b"], 3),
]

TECH = ["Kafka", "RabbitMQ", "SQS", "Kinesis", "Pub/Sub", "Redis", "Memcached", "Cassandra", "DynamoDB",
        "MongoDB", "PostgreSQL", "Postgres", "MySQL", "Elasticsearch", "ZooKeeper", "HBase", "Spark", "Flink",
        "gRPC", "GraphQL", "Kubernetes", "S3", "BigQuery", "ClickHouse", "Bigtable", "Spanner", "CockroachDB"]
REASON_RE = re.compile(
    r"because|since|so that|so we|so it|in order to|which (gives|lets|keeps|means|handles)|gives us|"
    r"trade.?off|instead of|rather than|\bso (the|that|we|it|a|an|our|reads|writes|redirects|clients)\b|"
    r"absorbs?|\bfor (its|fast|low|high|durab|strong|order|cheap|simple|atomic)|"
    r"to (avoid|handle|keep|support|reduce|absorb|decouple|serve|scale|store|guarantee|get|make|buffer|smooth|cut)|"
    r"handles|supports|good (at|for)|fits|needed for|due to", re.I)
DESIGN_RE = re.compile(r"load balancer|cache|database|\bdb\b|queue|kafka|redis|cassandra|shard|microservice|"
                       r"postgres|mysql|dynamo|mongo|cdn|s3\b", re.I)
REQ_RE = re.compile(r"requirement|functional|clarif|assum|in scope|out of scope|scope", re.I)

LEVEL_CONCEPT_TARGET = {"mid": 0.5, "senior": 0.625, "staff": 0.75}


def sentences(text):
    parts = re.split(r"(?<=[.!?])\s+|\n+", text)
    return [p.strip() for p in parts if p.strip()]


def match_anchor(anchor, text):
    """Find the candidate's figure for an anchor quantity. Returns (value, line_no, line) closest to the
    expected value among the figures stated on matching lines, or None."""
    best = None
    want = anchor["value"]
    for lineno, line in enumerate(text.splitlines(), 1):
        low = line.lower()
        if not all(re.search(p, low) for p in anchor.get("all", [])):
            continue
        if any(re.search(p, low) for p in anchor.get("none", [])):
            continue
        if anchor.get("rate") and not RATE_RE.search(line):
            continue
        toks = tokenize(line)
        keep = (lambda t: t[2]) if anchor["kind"] == "bytes" else (lambda t: not t[2])
        # the figure the candidate stated: the last number of each clause (clauses end at , ; : and so on)
        stated, last = [], None
        for t in toks + [("sep",)]:
            if t[0] == "sep":
                if last is not None:
                    stated.append(last)
                last = None
            elif t[0] == "num" and keep(t) and not t[3].endswith("%"):
                last = t
        for t in stated:
            val = t[1]
            if val <= 0:
                continue
            dist = abs(math.log(val / want))
            if best is None or dist < best[0]:
                best = (dist, val, lineno, line.strip()[:160])
    if best is None:
        return None
    return best[1], best[2], best[3]


def score_writeup(problem, text, level):
    low = text.lower()
    dims = []
    notes = []

    # --- arithmetic
    math_results = check_math(text)
    wrong = [m for m in math_results if m["verdict"] == "wrong"]

    # --- anchors
    anchors = []
    for a in problem["anchors"]:
        found = match_anchor(a, text)
        row = {"label": a["label"], "expected": a["value"], "bytes": a["kind"] == "bytes"}
        if not found:
            row.update(status="missing", value=None, line=None)
        else:
            val, lineno, src = found
            r = max(val / a["value"], a["value"] / val)
            row.update(value=val, line=lineno, source=src, ratio=r,
                       status="ok" if r <= 2.0 else ("rough" if r <= 4.0 else "far"))
        anchors.append(row)

    has_numbers = bool(re.search(r"\d", text))
    est_pts = 0.0
    est_ev = []
    n_calc = len(math_results)
    if n_calc:
        est_pts += 4
        est_ev.append("%d calculation(s) shown" % n_calc)
    elif has_numbers and RATE_RE.search(text):
        est_pts += 2
        est_ev.append("figures given but no working shown")
    ok_anchor = sum(1 for a in anchors if a["status"] == "ok")
    rough_anchor = sum(1 for a in anchors if a["status"] == "rough")
    est_pts += 7.0 * (ok_anchor + 0.5 * rough_anchor) / max(1, len(anchors))
    est_ev.append("%d of %d key figures match the interviewer's numbers" % (ok_anchor, len(anchors)))
    if n_calc:
        est_pts += 4.0 * (1 - min(1.0, len(wrong) / 2.0))
        if wrong:
            est_ev.append("%d arithmetic error(s)" % len(wrong))
        else:
            est_ev.append("arithmetic checks out")
    est_pts = round(min(15.0, est_pts), 1)

    # --- concepts
    concepts = []
    for name, pat in problem["concepts"]:
        hit = re.search(pat, low)
        concepts.append({"concept": name, "covered": bool(hit), "evidence": hit.group(0) if hit else None})
    covered = sum(1 for c in concepts if c["covered"])
    target = LEVEL_CONCEPT_TARGET.get(level, 0.625)
    frac = covered / float(len(concepts))
    deep_pts = round(20.0 * min(1.0, frac / target), 1)

    for key, label, pts, pats, need in DIMENSIONS:
        if key == "estimates":
            dims.append({"key": key, "label": label, "points": est_pts, "max": pts, "evidence": "; ".join(est_ev)})
            continue
        if key == "deep_dive":
            dims.append({"key": key, "label": label, "points": deep_pts, "max": pts,
                         "evidence": "%d of %d concepts for this problem (target at %s level: %d)" % (
                             covered, len(concepts), level, int(math.ceil(target * len(concepts))))})
            continue
        hits = [p for p in pats if re.search(p, low)]
        got = round(pts * min(1.0, len(hits) / float(need)), 1)
        ev = ", ".join(re.search(p, low).group(0) for p in hits) or "nothing found"
        dims.append({"key": key, "label": label, "points": got, "max": pts, "evidence": ev})

    # --- technologies named without a reason
    unexplained = []
    sents = sentences(text)
    for tech in TECH:
        tre = re.compile(r"(?<![\w/])" + re.escape(tech) + r"(?![\w])", re.I)
        in_s = [s for s in sents if tre.search(s)]
        if in_s and not any(REASON_RE.search(s) for s in in_s):
            unexplained.append(tech)
    if "Postgres" in unexplained and "PostgreSQL" in unexplained:
        unexplained.remove("Postgres")
    if unexplained:
        notes.append("Named without a reason: %s. Say what each one gives you over the alternative." %
                     ", ".join(unexplained))
        for d in dims:
            if d["key"] == "tradeoffs":
                d["points"] = round(max(0.0, d["points"] - min(3.0, len(unexplained))), 1)

    # --- order: requirements before design
    req = REQ_RE.search(text)
    des = DESIGN_RE.search(text)
    if des and (not req or req.start() > des.start()):
        notes.append("Design components appear before any requirements or assumptions. Start with scope, "
                     "users and the non-functional targets.")
        for d in dims:
            if d["key"] == "requirements":
                d["points"] = round(max(0.0, d["points"] - 3), 1)

    words = len(re.findall(r"\w+", text))
    if words < 250:
        notes.append("The write-up is short (%d words). In a 45-minute round you usually cover far more." % words)
    if level == "staff":
        fd = next(d for d in dims if d["key"] == "failures")
        td = next(d for d in dims if d["key"] == "tradeoffs")
        if fd["points"] < fd["max"] or td["points"] < td["max"]:
            notes.append("At staff level interviewers expect failure modes and trade-offs to be complete; "
                         "both are below full marks here.")

    total = round(sum(d["points"] for d in dims), 1)
    if total >= 80:
        band = "strong"
    elif total >= 60:
        band = "on track"
    elif total >= 40:
        band = "needs work"
    else:
        band = "early"
    plan = practice_plan(problem, dims, concepts, wrong, anchors, unexplained, level)
    return {
        "problem": problem["id"], "title": problem["title"], "level": level, "score": total, "band": band,
        "words": words, "dimensions": dims, "math": math_results, "anchors": anchors,
        "concepts": concepts, "unexplained_tech": unexplained, "notes": notes, "practice_plan": plan,
        "problems_found": total < 60 or bool(wrong),
    }


DRILLS = {
    "requirements": "Spend the first 5 minutes on scope: 3-5 functional requirements, then latency, availability "
                    "and consistency targets with numbers. Write them down before drawing anything.",
    "estimates": "Practise the estimate chain out loud: users × actions per day ÷ 86,400 = per second; × peak "
                 "factor; × record size × retention = storage. Show every step so a slip is easy to spot.",
    "api": "Write 2-4 endpoints with method, path, key parameters and response, for example POST /v1/links.",
    "data_model": "Name the main tables or collections, their keys and the access pattern each key serves.",
    "high_level": "Draw the request path end to end: client, load balancer, services, cache, database, queue.",
    "deep_dive": "Pick the hardest part of this problem and go deep: walk through one request in detail.",
    "bottlenecks": "For each box in the diagram ask: what breaks first at 10x traffic? Then shard, replicate or cache.",
    "tradeoffs": "For every choice, say what you rejected and what you give up: 'X instead of Y because ..., "
                 "at the cost of ...'.",
    "failures": "Take one component at a time and say what happens when it is down or slow, and how you notice.",
}


def practice_plan(problem, dims, concepts, wrong, anchors, unexplained, level):
    plan = []
    if wrong:
        plan.append("Redo the %d wrong calculation(s) in the arithmetic table; %s." % (
            len(wrong), wrong[0]["hint"] or "check each step"))
    far = [a for a in anchors if a["status"] in ("far", "missing")]
    if far:
        plan.append("Estimate %s from the interviewer's numbers (see the table) before designing." %
                    ", ".join(a["label"].lower() for a in far))
    weak = sorted(dims, key=lambda d: d["points"] / d["max"])
    for d in weak:
        if len(plan) >= 4:
            break
        if d["points"] / d["max"] >= 0.75:
            break
        if d["key"] == "estimates" and (wrong or far):
            continue
        if d["key"] == "deep_dive":
            missing = [c["concept"] for c in concepts if not c["covered"]][:3]
            plan.append("Cover the missing deep-dive points: %s." % "; ".join(missing))
        else:
            plan.append(DRILLS[d["key"]])
    if unexplained and len(plan) < 5:
        plan.append("Give a one-line reason for %s." % ", ".join(unexplained))
    nxt = problem["followups"].get(level) or []
    if nxt and len(plan) < 5:
        plan.append("Answer this follow-up out loud in 3 minutes: \"%s\"" % nxt[0])
    return plan[:5]


# ---------------------------------------------------------------- plan

def plan_session(bank, level, jobad, count, forced):
    if forced:
        chosen = [find_problem(bank, forced)]
        reasons = {forced: "chosen with --problem"}
    else:
        words = set(re.findall(r"[a-z][a-z-]+", (jobad or "").lower()))
        text = (jobad or "").lower()
        scored = []
        for idx, p in enumerate(bank["problems"]):
            hits = [t for t in p["tags"] if (t in words if " " not in t else t in text)]
            lvl_ok = level in p["levels"]
            scored.append((-(len(hits) * 2 + (1 if lvl_ok else 0)), idx, p, hits))
        scored.sort(key=lambda x: (x[0], x[1]))
        chosen = [s[2] for s in scored[:count]]
        reasons = {}
        for s in scored[:count]:
            if s[3]:
                reasons[s[2]["id"]] = "job ad mentions " + ", ".join(s[3])
            else:
                reasons[s[2]["id"]] = "fits %s level" % level if level in s[2]["levels"] else "general practice"
    return {"level": level, "phases": bank["phases"],
            "problems": [{"id": p["id"], "title": p["title"], "why": reasons.get(p["id"], ""),
                          "prompt": p["prompt"]} for p in chosen]}


# ---------------------------------------------------------------- output

def md_plan(res):
    out = ["# System design interview plan (%s level)" % res["level"], ""]
    for i, p in enumerate(res["problems"], 1):
        out.append("%d. **%s** (`%s`): %s" % (i, p["title"], p["id"], p["why"]))
    out += ["", "## Timing for a 45-minute round", "", "| Phase | Minutes |", "|---|---|"]
    out += ["| %s | %d |" % (n, m) for n, m in res["phases"]]
    out += ["", "Read the interviewer notes with `show <id> --interviewer`. Show the candidate only `show <id>`."]
    return "\n".join(out)


def md_show(p, interviewer):
    out = ["# %s" % p["title"], "", p["prompt"], "",
           "Ask your clarifying questions first; the interviewer answers them. Then work through requirements, "
           "estimates, API, data model, high-level design and a deep dive. Write your notes in a text file."]
    if interviewer:
        out += ["", "## Interviewer notes (do not show the candidate)", "",
                "### Answers to clarifying questions (give only what is asked)", ""]
        out += ["- **%s** %s" % (q, a) for q, a in p["clarifications"]]
        out += ["", "### Figures a careful candidate should reach", ""]
        for a in p["anchors"]:
            out.append("- %s: about %s" % (a["label"], human(a["value"], a["kind"] == "bytes") +
                                         ("/s" if a.get("rate") else "")))
        out += ["", "### What a strong answer covers", ""]
        out += ["- %s" % c[0] for c in p["concepts"]]
        out += ["", "### Follow-up questions", ""]
        for lvl in LEVELS:
            for q in p["followups"].get(lvl, []):
                out.append("- (%s) %s" % (lvl, q))
    return "\n".join(out)


def md_math(results, path):
    out = ["# Estimate arithmetic check: %s" % os.path.basename(path), ""]
    if not results:
        out.append("No calculations found. Write estimates as `expression = result`, for example "
                   "`100M × 10 / 86,400 = 11.6K QPS`.")
        return "\n".join(out)
    wrong = sum(1 for r in results if r["verdict"] == "wrong")
    rounded = sum(1 for r in results if r["verdict"] == "rounded")
    out.append("%d calculation(s) checked: %d wrong, %d rounded loosely, %d correct." % (
        len(results), wrong, rounded, len(results) - wrong - rounded))
    out.append("")
    out += _math_table(results)
    return "\n".join(out)


def _math_table(results):
    out = ["| Line | Calculation | You wrote | Actual | Verdict |", "|---|---|---|---|---|"]
    for r in results:
        verdict = {"ok": "correct", "rounded": "rounded", "wrong": "**wrong**"}[r["verdict"]]
        if r["hint"]:
            verdict += ": " + r["hint"]
        out.append("| %d | %s | %s | %s | %s |" % (
            r["line"], r["expression"].replace("|", "/"), r["stated"].replace("|", "/"),
            human(r["computed"], r["bytes"]), verdict))
    return out


def md_score(res):
    out = ["# System design interview report: %s" % res["title"], "",
           "**Score: %s / 100 (%s)** at %s level. Practice feedback, not a hiring decision." % (
               _short(res["score"]), res["band"], res["level"]), "",
           "| Area | Points | Evidence |", "|---|---|---|"]
    for d in res["dimensions"]:
        out.append("| %s | %s / %d | %s |" % (d["label"], _short(d["points"]) if d["points"] else "0", d["max"],
                                             d["evidence"].replace("|", "/")))
    out += ["", "## Estimate arithmetic", ""]
    if res["math"]:
        out += _math_table(res["math"])
    else:
        out.append("No `expression = result` calculations found, so the arithmetic could not be checked.")
    out += ["", "## Key figures against the interviewer's numbers", "",
            "| Figure | Expected | Yours | Verdict |", "|---|---|---|---|"]
    for a in res["anchors"]:
        exp = human(a["expected"], a["bytes"])
        if a["status"] == "missing":
            out.append("| %s | about %s | not found | missing |" % (a["label"], exp))
        else:
            v = {"ok": "close", "rough": "within 4x", "far": "**%.0fx off**" % a["ratio"]}[a["status"]]
            out.append("| %s | about %s | %s (line %d) | %s |" % (a["label"], exp, human(a["value"], a["bytes"]),
                                                                a["line"], v))
    out += ["", "## Deep-dive coverage", ""]
    for c in res["concepts"]:
        out.append("- [%s] %s" % ("x" if c["covered"] else " ", c["concept"]))
    if res["notes"]:
        out += ["", "## Notes", ""]
        out += ["- %s" % n for n in res["notes"]]
    out += ["", "## Practice plan", ""]
    out += ["%d. %s" % (i, s) for i, s in enumerate(res["practice_plan"], 1)]
    out += ["", "Checks are keyword and pattern based: they show what is written, not how good the design is."]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="System design interview simulator")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("list")
    pp = sub.add_parser("plan")
    pp.add_argument("--level", default="senior", choices=LEVELS)
    pp.add_argument("--job-ad")
    pp.add_argument("--count", type=int, default=1)
    pp.add_argument("--problem")
    sp = sub.add_parser("show")
    sp.add_argument("problem")
    sp.add_argument("--interviewer", action="store_true")
    mp = sub.add_parser("math")
    mp.add_argument("file")
    cp = sub.add_parser("score")
    cp.add_argument("problem")
    cp.add_argument("file")
    cp.add_argument("--level", default="senior", choices=LEVELS)
    for p in (pp, sp, mp, cp):
        p.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 2
    try:
        bank = load_bank()
        if args.cmd == "list":
            rows = [{"id": p["id"], "title": p["title"], "levels": p["levels"]} for p in bank["problems"]]
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                print("| ID | Problem | Levels |\n|---|---|---|")
                for r in rows:
                    print("| %s | %s | %s |" % (r["id"], r["title"], ", ".join(r["levels"])))
            return 0
        if args.cmd == "plan":
            jobad = read_text(args.job_ad) if args.job_ad else ""
            count = max(1, min(args.count, len(bank["problems"])))
            res = plan_session(bank, args.level, jobad, count, args.problem)
            print(json.dumps(res, indent=2) if args.json else md_plan(res))
            return 0
        if args.cmd == "show":
            p = find_problem(bank, args.problem)
            print(json.dumps(p, indent=2) if args.json else md_show(p, args.interviewer))
            return 0
        if args.cmd == "math":
            res = check_math(read_text(args.file))
            print(json.dumps(res, indent=2) if args.json else md_math(res, args.file))
            return 1 if any(r["verdict"] == "wrong" for r in res) else 0
        if args.cmd == "score":
            p = find_problem(bank, args.problem)
            text = read_text(args.file)
            if not re.search(r"[A-Za-z]{3,}", text):
                raise InputError("%s has no readable text; save the write-up as plain text or Markdown" % args.file)
            res = score_writeup(p, text, args.level)
            print(json.dumps(res, indent=2) if args.json else md_score(res))
            return 1 if res["problems_found"] else 0
    except InputError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())
