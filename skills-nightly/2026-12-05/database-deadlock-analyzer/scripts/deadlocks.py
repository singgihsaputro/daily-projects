#!/usr/bin/env python3
"""Explain MySQL/InnoDB and PostgreSQL deadlocks from their logs.

Reads SHOW ENGINE INNODB STATUS output, MySQL error logs written with
innodb_print_all_deadlocks=ON, PostgreSQL server logs and application
exceptions that quote them. Groups repeated deadlocks, names the pattern
and the fix. Standard library only; reads the files, never connects.
"""
import argparse
import json
import re
import sys

# ---------------------------------------------------------------- helpers

MYSQL_PREFIXES = [
    # MySQL 8 error log: 2026-11-30T07:02:11.123456Z 0 [Note] [MY-012469] [InnoDB] ...
    re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?\s+\d+\s+\[\w+\]\s+(?:\[MY-\d+\]\s+)?(?:\[\w+\]\s+)?"),
    # MySQL 5.7 error log: 2026-11-30T07:02:11.123456Z 12 [Note] InnoDB: ...
    re.compile(r"^\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?Z?\s+\d+\s+\[\w+\]\s+"),
]
SRC_SUFFIX = re.compile(r"\s*\(\w+\.cc:\d+\)\s*$")
TS = re.compile(r"(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d)")


def strip_mysql_prefix(line):
    for rx in MYSQL_PREFIXES:
        m = rx.match(line)
        if m:
            line = line[m.end():]
            break
    if line.startswith("InnoDB: "):
        line = line[len("InnoDB: "):]
    return SRC_SUFFIX.sub("", line)


def normalize_sql(sql):
    s = re.sub(r"'(?:[^'\\]|''|\\.)*'", "?", sql or "")
    s = re.sub(r"\$\d+", "?", s)
    s = re.sub(r"\b\d+(?:\.\d+)?\b", "?", s)
    s = re.sub(r"\(\s*\?(?:\s*,\s*\?)*\s*\)", "(?)", s)
    s = re.sub(r"(?:\(\?\)\s*,\s*)+\(\?\)", "(?)", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def sql_table(sql):
    m = re.search(r"\b(?:update|into|from|delete\s+from)\s+([`\"\w.]+)", sql or "", re.I)
    return m.group(1).replace("`", "").replace('"', "") if m else ""


def sql_verb(sql):
    m = re.match(r"\s*(\w+)", sql or "")
    return m.group(1).upper() if m else ""


def short(sql, n=110):
    s = re.sub(r"\s+", " ", sql or "").strip()
    return s if len(s) <= n else s[: n - 1] + "\u2026"


# ---------------------------------------------------------------- InnoDB parsing

FIELD = re.compile(r"^\s*(\d+): (?:len (\d+); hex ([0-9a-f]*)(?:\.\.\.)?; asc (.*?)(?:\.\.\.\(total \d+ bytes\))?;;|SQL NULL;)")
LOCK_LINE = re.compile(
    r"^RECORD LOCKS space id (\d+) page no (\d+) n bits \d+ index `?([^` ]+)`? of table `([^`]+)`\.`([^`]+)`"
    r"(?: /\*.*?\*/)? trx id (\d+) (lock[_ ]mode \S+(?: .*)?)$"
)
TABLE_LOCK = re.compile(r"^TABLE LOCK table `([^`]+)`\.`([^`]+)` trx id (\d+) lock mode (\S+)( waiting)?")


def decode_field(length, hexs, asc):
    if hexs is None:
        return "NULL"
    try:
        raw = bytes.fromhex(hexs)
    except ValueError:
        return "0x" + hexs
    if length in (1, 2, 3, 4, 8) and len(raw) == length and raw[0] & 0x80:
        return str(int.from_bytes(raw, "big") ^ (1 << (8 * length - 1)))
    if raw and all(0x20 <= b < 0x7F for b in raw):
        return "'" + raw.decode("ascii") + "'"
    if length in (1, 2, 3, 4, 8) and len(raw) == length:
        return str(int.from_bytes(raw, "big"))
    return "0x" + hexs


def parse_lock(line):
    m = LOCK_LINE.match(line)
    if m:
        desc = m.group(7)
        mode = "X" if re.match(r"lock[_ ]mode X", desc) else "S"
        if "insert intention" in desc:
            kind = "insert intention"
        elif "rec but not gap" in desc:
            kind = "record"
        elif "gap before rec" in desc:
            kind = "gap"
        else:
            kind = "next-key"
        return {
            "type": "record", "space": int(m.group(1)), "page": int(m.group(2)),
            "index": m.group(3), "table": m.group(4) + "." + m.group(5),
            "mode": mode, "kind": kind, "waiting": desc.endswith("waiting"), "records": [],
        }
    m = TABLE_LOCK.match(line)
    if m:
        return {
            "type": "table", "table": m.group(1) + "." + m.group(2), "index": "",
            "mode": m.group(4), "kind": "table", "waiting": bool(m.group(5)), "records": [],
        }
    return None


def record_key(lock, fields):
    """Turn record fields into a short key: PK fields for PRIMARY, all fields otherwise."""
    if lock["index"] == "PRIMARY" or lock["index"] == "GEN_CLUST_INDEX":
        keep = []
        for i, (length, hexs, asc) in enumerate(fields):
            nxt = fields[i + 1] if i + 1 < len(fields) else None
            if length == 6 and nxt and nxt[0] == 7:
                break
            keep.append(decode_field(length, hexs, asc))
        return ", ".join(keep)
    return ", ".join(decode_field(*f) for f in fields)


def parse_innodb(lines):
    """Yield deadlock dicts from prefix-stripped lines."""
    deadlocks = []
    cur = None
    trx = None
    section = None
    lock = None
    rec = None
    last_ts = ""
    stmt_open = False

    def close_rec():
        nonlocal rec
        if rec is not None and lock is not None:
            if rec["supremum"]:
                rec["key"] = "supremum"
            else:
                rec["key"] = record_key(lock, rec["fields"])
            del rec["fields"]
            lock["records"].append(rec)
        rec = None

    for raw in lines:
        line = strip_mysql_prefix(raw.rstrip("\n"))
        tsm = TS.search(raw)
        if tsm and ("DEADLOCK" in raw or "deadlock detected" in raw or re.match(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d \w+$", raw.strip())):
            last_ts = tsm.group(1).replace("T", " ")
        s = line.strip()
        m = re.match(r"^\*\*\* \((\d+)\) TRANSACTION:", s)
        if m:
            close_rec()
            if m.group(1) == "1" or cur is None:
                cur = {"engine": "mysql", "time": last_ts, "transactions": [], "victim": None}
                deadlocks.append(cur)
            trx = {"n": int(m.group(1)), "id": "", "active": 0, "state": "", "row_locks": 0,
                   "lock_structs": 0, "undo": 0, "thread": "", "user": "", "host": "",
                   "sql": "", "holds": [], "waits": None, "holds_shown": False}
            cur["transactions"].append(trx)
            section, lock, stmt_open = "trx", None, False
            continue
        if cur is None:
            continue
        m = re.match(r"^\*\*\* \((\d+)\) HOLDS THE LOCK\(S\):", s)
        if m:
            close_rec()
            section, lock, stmt_open = "holds", None, False
            trx["holds_shown"] = True
            continue
        m = re.match(r"^\*\*\* \((\d+)\) WAITING FOR THIS LOCK TO BE GRANTED:", s)
        if m:
            close_rec()
            section, lock, stmt_open = "waits", None, False
            continue
        m = re.match(r"^\*\*\* WE ROLL BACK TRANSACTION \((\d+)\)", s)
        if m:
            close_rec()
            cur["victim"] = int(m.group(1))
            cur, trx, section, lock = None, None, None, None
            continue
        if section == "trx" and trx is not None:
            m = re.match(r"^(?:---)?TRANSACTION (\d+), ACTIVE (\d+) sec\s*(.*)", s)
            if m:
                trx["id"], trx["active"], trx["state"] = m.group(1), int(m.group(2)), m.group(3)
                continue
            m = re.search(r"(\d+) lock struct\(s\), heap size \d+, (\d+) row lock\(s\)(?:, undo log entries (\d+))?", s)
            if m:
                trx["lock_structs"], trx["row_locks"] = int(m.group(1)), int(m.group(2))
                trx["undo"] = int(m.group(3) or 0)
                continue
            m = re.match(r"^MySQL thread id (\d+), OS thread handle \S+, query id \d+ (\S+) (\S+)", s)
            if m:
                trx["thread"], trx["host"], trx["user"] = m.group(1), m.group(2), m.group(3)
                stmt_open = True
                continue
            if s.startswith("mysql tables in use") or s.startswith("LOCK WAIT") or not s:
                if not s and trx["sql"]:
                    stmt_open = False
                continue
            if stmt_open:
                trx["sql"] = (trx["sql"] + "\n" + s).strip()
            continue
        if section in ("holds", "waits"):
            lk = parse_lock(s)
            if lk:
                close_rec()
                lock = lk
                if section == "holds":
                    trx["holds"].append(lock)
                else:
                    trx["waits"] = lock
                continue
            m = re.match(r"^Record lock, heap no (\d+) PHYSICAL RECORD: n_fields (\d+)", s)
            if m and lock is not None:
                close_rec()
                rec = {"heap": int(m.group(1)), "fields": [], "supremum": False}
                continue
            m = FIELD.match(line)
            if m and rec is not None:
                if m.group(2) is None:
                    rec["fields"].append((0, None, ""))
                else:
                    rec["fields"].append((int(m.group(2)), m.group(3), m.group(4)))
                    if m.group(4) == "supremum" and int(m.group(1)) == 0:
                        rec["supremum"] = True
                continue
    close_rec()
    return [d for d in deadlocks if d["transactions"] and d["victim"] is not None]


# ---------------------------------------------------------------- InnoDB diagnosis

def lock_text(lock):
    if lock is None:
        return "not shown"
    if lock["type"] == "table":
        return "%s table lock on %s" % (lock["mode"], lock["table"])
    kinds = {"record": "record lock", "gap": "gap lock", "next-key": "next-key lock",
             "insert intention": "insert-intention lock"}
    keys = ["supremum (end of index)" if r["key"] == "supremum" else r["key"] for r in lock["records"][:3]]
    where = lock["index"]
    if keys:
        where += (" before (" if lock["kind"] in ("gap", "insert intention") else " (") + "; ".join(keys) + ")"
    return "%s %s on %s, index %s" % (lock["mode"], kinds[lock["kind"]], lock["table"], where)


def same_records(a, b):
    if a is None or b is None or a["type"] != b["type"]:
        return False
    if a["type"] == "table":
        return a["table"] == b["table"]
    if (a["table"], a["index"]) != (b["table"], b["index"]):
        return False
    ka = {(a["space"], a["page"], r["heap"]) for r in a["records"]}
    kb = {(b["space"], b["page"], r["heap"]) for r in b["records"]}
    return bool(ka & kb) or not ka or not kb


def blockers(dl, trx):
    out = []
    for other in dl["transactions"]:
        if other is trx:
            continue
        for h in other["holds"]:
            if same_records(trx["waits"], h):
                out.append((other, h))
    return out


PATTERNS = {
    "autoinc": (
        "AUTO-INC table lock",
        "Bulk inserts (INSERT ... SELECT, LOAD DATA, multi-row INSERT with an unknown row count) hold the "
        "table's AUTO-INC lock until the statement ends, while row locks are taken.",
        "Use innodb_autoinc_lock_mode=2 (the MySQL 8 default; needs binlog_format=ROW), or run the bulk "
        "insert outside the busy period or in smaller batches.",
    ),
    "dup_key": (
        "Concurrent inserts of the same unique key",
        "An INSERT that finds a duplicate (or a row another open transaction is inserting or deleting) "
        "takes a shared (S) lock on that index entry. When two or more transactions do this for the same "
        "key, each holds S and then needs X to insert: neither can proceed.",
        "Use INSERT ... ON DUPLICATE KEY UPDATE (or INSERT IGNORE) instead of check-then-insert, avoid "
        "DELETE then re-INSERT of the same key in one transaction (UPDATE the row instead), and retry the "
        "transaction on error 1213.",
    ),
    "gap_insert": (
        "Gap locks blocking inserts (check-then-insert)",
        "Each transaction first read or locked a key that did not exist yet (SELECT ... FOR UPDATE, UPDATE "
        "or DELETE matching no row). Under REPEATABLE READ that takes a gap lock, and gap locks don't "
        "conflict with each other, so both succeed. Then both INSERT into the same gap and each waits for "
        "the other's gap lock.",
        "Replace check-then-insert with a single INSERT ... ON DUPLICATE KEY UPDATE (or INSERT and catch the "
        "duplicate-key error), or lock an existing parent row FOR UPDATE first. READ COMMITTED turns off "
        "most gap locks if the application tolerates it.",
    ),
    "s_upgrade": (
        "Shared lock upgraded to exclusive (often a foreign key check)",
        "Both transactions hold a shared (S) lock on the same row and then need an exclusive (X) lock on it. "
        "S locks come from foreign key checks (inserting a child row locks the parent row in S mode) or "
        "SELECT ... FOR SHARE / LOCK IN SHARE MODE.",
        "Take the exclusive lock first: SELECT ... FROM <parent> WHERE id = ? FOR UPDATE at the start of the "
        "transaction, or update the parent row before inserting its children, in every code path.",
    ),
    "fk_wait": (
        "INSERT waiting for a foreign key check on a parent row",
        "Inserting a child row takes a shared (S) lock on its parent row. The other transaction holds that "
        "parent row exclusively (it updated or deleted it) and waits for a row this transaction holds.",
        "Lock or update the parent row first in every code path (SELECT ... FROM <parent> WHERE id = ? FOR "
        "UPDATE before inserting children), so both transactions queue on the parent instead of crossing.",
    ),
    "dup_check": (
        "INSERT waiting on a duplicate-key check",
        "The INSERT found the same unique key in a row another transaction has locked, inserted or deleted, "
        "and waits for a shared lock on it while that transaction waits for this one.",
        "Use INSERT ... ON DUPLICATE KEY UPDATE, keep the unique key out of rows that are deleted and "
        "re-inserted, and retry on error 1213.",
    ),
    "sec_vs_pk": (
        "Secondary index and primary key locked in opposite order",
        "A statement that finds rows through a secondary index locks the index entry first and the primary "
        "key row second. An UPDATE by primary key that changes an indexed column locks the primary key row "
        "first and the index entry second. Run together on the same row, they deadlock.",
        "Access the rows the same way in both paths: select the primary keys first (SELECT id ... WHERE "
        "<secondary condition>), then update by id in ascending order. An index that matches the WHERE "
        "exactly also reduces the rows locked.",
    ),
    "row_order": (
        "Same rows locked in opposite order",
        "The transactions update the same rows in a different order: each holds one row the other needs.",
        "Lock rows in one order everywhere: sort the keys before updating, or lock them all up front with "
        "SELECT ... WHERE id IN (...) ORDER BY id FOR UPDATE. Keep transactions short and retry on error 1213.",
    ),
    "table_order": (
        "Tables locked in opposite order",
        "One transaction locks a row in one table and then another table; the other transaction does it the "
        "other way round.",
        "Pick one order for the tables (for example parent before child) and follow it in every code path.",
    ),
    "other": (
        "Lock cycle",
        "The transactions wait for locks each other holds.",
        "Make every code path take locks in the same order, keep transactions short, and retry on error 1213.",
    ),
}


def diagnose_mysql(dl):
    trxs = dl["transactions"]
    waits = [t["waits"] for t in trxs if t["waits"]]
    verbs = {sql_verb(t["sql"]) for t in trxs}
    if any(w["type"] == "table" and w["mode"] == "AUTO-INC" for w in waits):
        return "autoinc"
    ii = [t for t in trxs if t["waits"] and t["waits"]["kind"] == "insert intention"]
    if ii:
        for t in ii:
            for _, h in blockers(dl, t):
                if h["mode"] == "S":
                    return "dup_key"
        return "gap_insert"
    for t in trxs:
        w = t["waits"]
        if w and w["type"] == "record" and w["mode"] == "X":
            own_s = [h for h in t["holds"] if h["mode"] == "S" and same_records(w, h)]
            other_s = [h for _, h in blockers(dl, t) if h["mode"] == "S"]
            if own_s and other_s:
                return "s_upgrade"
    for t in trxs:
        w = t["waits"]
        if w and w["type"] == "record" and w["mode"] == "S" and sql_verb(t["sql"]) in ("INSERT", "REPLACE"):
            same_table = sql_table(t["sql"]).split(".")[-1] == w["table"].split(".")[-1]
            return "dup_check" if same_table else "fk_wait"
    rec_waits = [w for w in waits if w["type"] == "record"]
    tables = {w["table"] for w in rec_waits}
    if len(tables) == 1 and len(rec_waits) >= 2:
        idx = {w["index"] for w in rec_waits}
        if len(idx) > 1:
            return "sec_vs_pk"
        return "row_order"
    if len(tables) > 1:
        return "table_order"
    if verbs == {"INSERT"}:
        return "dup_check"
    return "other"


def notes_mysql(dl, pattern):
    notes = []
    stmts = {normalize_sql(t["sql"]) for t in dl["transactions"]}
    if pattern == "row_order" and len(stmts) == 1:
        notes.append("Both transactions run the same statement for different keys: one code path updates "
                     "several rows per transaction in the order they arrive (for example two orders with the "
                     "same products listed differently). Sort the keys before the loop.")
    for t in dl["transactions"]:
        label = "Transaction (%d)" % t["n"]
        if t["row_locks"] >= 50:
            notes.append("%s held %d row locks: its WHERE clause is probably not served by an index, so it "
                         "locks every row it scans. Check it with EXPLAIN and add an index." % (label, t["row_locks"]))
        locks = t["holds"] + ([t["waits"]] if t["waits"] else [])
        if any(lk.get("index") == "GEN_CLUST_INDEX" for lk in locks):
            notes.append("%s locks rows of a table without a primary key (GEN_CLUST_INDEX): every "
                         "lookup scans and locks rows. Add a primary key." % label)
        if t["active"] >= 5:
            notes.append("%s had been open %d seconds: long transactions hold their locks the whole time. "
                         "Commit sooner and keep network calls out of the transaction." % (label, t["active"]))
    if any(not t["holds_shown"] for t in dl["transactions"]):
        notes.append("MySQL 5.7 does not print the locks transaction (1) holds; they are inferred from what "
                     "transaction (2) waits for.")
    seen = set()
    return [n for n in notes if not (n in seen or seen.add(n))]


# ---------------------------------------------------------------- PostgreSQL parsing

PG_WAIT = re.compile(r"Process (\d+) waits for (\w+) on (.+?); blocked by process (\d+)\.")
PG_QUERY = re.compile(r"(?:^|\s)Process (\d+): (.*)$")
PG_TAG = re.compile(r"\b(ERROR|LOG|HINT|CONTEXT|STATEMENT|DETAIL|WARNING|FATAL|Hint|Where|Detail|Position):\s")


def parse_pg(lines):
    deadlocks = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if "deadlock detected" not in line:
            i += 1
            continue
        tsm = TS.search(line)
        dl = {"engine": "postgresql", "time": tsm.group(1).replace("T", " ") if tsm else "",
              "waits": [], "queries": {}, "context": "", "statement": "", "victim": None}
        pm = re.search(r"\[(\d+)\]", line)
        if pm:
            dl["victim"] = int(pm.group(1))
        j = i + 1
        qpid = None
        ctx_open = False
        while j < n and j < i + 80 and "deadlock detected" not in lines[j]:
            ln = lines[j].rstrip("\n")
            for m in PG_WAIT.finditer(ln):
                dl["waits"].append({"pid": int(m.group(1)), "mode": m.group(2), "object": m.group(3),
                                    "blocked_by": int(m.group(4))})
            qm = None if "waits for" in ln else PG_QUERY.search(ln)
            if qm:
                ctx_open = False
                qpid = int(qm.group(1))
                dl["queries"][qpid] = qm.group(2).strip()
                j += 1
                continue
            tag = PG_TAG.search(ln)
            if tag:
                qpid = None
                rest = ln[tag.end():].strip()
                ctx_open = tag.group(1) in ("CONTEXT", "Where")
                if ctx_open:
                    dl["context"] = (dl["context"] + " " + rest).strip()
                elif tag.group(1) == "STATEMENT":
                    dl["statement"] = rest
                elif tag.group(1) in ("ERROR", "LOG", "FATAL", "WARNING") and dl["waits"]:
                    break
            elif qpid is not None and ln.strip() and not PG_WAIT.search(ln):
                dl["queries"][qpid] += " " + ln.strip()
            elif ctx_open and ln.strip() and not PG_WAIT.search(ln):
                dl["context"] += " " + ln.strip()
            elif not ln.strip() and dl["waits"] and dl["queries"]:
                break
            j += 1
        if dl["waits"]:
            if dl["victim"] is None:
                dl["victim"] = dl["waits"][0]["pid"]
            deadlocks.append(dl)
        i = j
    return deadlocks


PG_PATTERNS = {
    "pg_ddl": (
        "Table-level lock from DDL or LOCK TABLE",
        "At least one process waits for a lock on a whole relation. That comes from a migration (ALTER TABLE, "
        "CREATE INDEX without CONCURRENTLY, DROP, TRUNCATE) or LOCK TABLE, and it collides with transactions "
        "that already touched the table and then need another table the DDL holds.",
        "Run migrations with SET lock_timeout = '5s' and retry, take the strongest lock first (LOCK TABLE ... "
        "IN ACCESS EXCLUSIVE MODE at the top of the migration transaction), one DDL per transaction, and "
        "CREATE INDEX CONCURRENTLY for indexes.",
    ),
    "pg_advisory": (
        "Advisory locks taken in different order",
        "The processes hold advisory locks and each waits for one the other holds.",
        "Take advisory locks in sorted key order, or use one lock for the whole operation.",
    ),
    "pg_fk": (
        "Foreign key check against a locked parent row",
        "Inserting or updating a child row locks the parent row FOR KEY SHARE. A transaction that locks the "
        "parent FOR UPDATE (SELECT ... FOR UPDATE, DELETE, or an UPDATE that changes a key column) blocks "
        "it, while itself waiting for the child transaction.",
        "Lock the parent with SELECT ... FOR NO KEY UPDATE instead of FOR UPDATE when the key isn't changing "
        "(it doesn't conflict with FOR KEY SHARE), and lock the parent before writing children in every path.",
    ),
    "pg_insert": (
        "Inserts of the same unique keys in different order",
        "Both transactions insert rows with the same unique key values, in a different order. Each waits for "
        "the other to commit or roll back to know whether its row is a duplicate.",
        "Sort multi-row inserts by the unique key, use INSERT ... ON CONFLICT, and retry on SQLSTATE 40P01.",
    ),
    "pg_same_stmt": (
        "The same statement locking rows in different order",
        "Both processes run the same statement. Either one code path updates several rows, one statement each, "
        "in the order they arrive (two requests with the same rows listed differently), or a single UPDATE or "
        "DELETE ... WHERE id IN (...) locks the matching rows in whatever order its plan visits them.",
        "Sort the keys before the loop. For a single statement, lock the rows in a fixed order first: SELECT id "
        "FROM t WHERE id = ANY(?) ORDER BY id FOR UPDATE, then update. Retry on SQLSTATE 40P01.",
    ),
    "pg_row_order": (
        "Same rows locked in opposite order",
        "Each process updated or locked a row the other one then needed. 'ShareLock on transaction N' means "
        "it waits for transaction N to finish because N holds the row.",
        "Lock rows in one order everywhere (sort the ids, or SELECT ... ORDER BY id FOR UPDATE first), keep "
        "transactions short, and retry on SQLSTATE 40P01.",
    ),
}


def diagnose_pg(dl):
    objs = [w["object"] for w in dl["waits"]]
    if any(o.startswith("relation") for o in objs):
        return "pg_ddl"
    if any(o.startswith("advisory") for o in objs):
        return "pg_advisory"
    text = dl["context"] + " " + " ".join(dl["queries"].values())
    if "FOR KEY SHARE" in text or "SELECT 1 FROM ONLY" in text:
        return "pg_fk"
    qs = list(dl["queries"].values())
    if qs and all(sql_verb(q) == "INSERT" for q in qs):
        return "pg_insert"
    norm = {normalize_sql(q) for q in qs}
    if len(qs) >= 2 and len(norm) == 1:
        return "pg_same_stmt"
    return "pg_row_order"


def notes_pg(dl):
    notes = []
    rels = sorted({re.search(r"relation (\d+)", w["object"]).group(1)
                   for w in dl["waits"] if re.search(r"relation (\d+)", w["object"])})
    if rels:
        notes.append("Relation OIDs %s: run SELECT %s; in the database to get the table names."
                     % (", ".join(rels), ", ".join("%s::regclass" % r for r in rels)))
    m = re.search(r'in relation "([^"]+)"', dl["context"])
    if m:
        notes.append('The rolled-back process was working on table "%s" (from CONTEXT).' % m.group(1))
    if not dl["queries"]:
        notes.append("The log has no 'Process N: query' lines (log_error_verbosity = terse?); "
                     "set log_error_verbosity = default to see each process's statement.")
    return notes


# ---------------------------------------------------------------- analysis

def analyze(texts):
    items = []
    for name, text in texts:
        lines = text.splitlines()
        for dl in parse_innodb(lines):
            dl["file"] = name
            dl["pattern"] = diagnose_mysql(dl)
            dl["notes"] = notes_mysql(dl, dl["pattern"])
            dl["signature"] = ("mysql", dl["pattern"],
                               tuple(sorted(normalize_sql(t["sql"]) for t in dl["transactions"])))
            items.append(dl)
        for dl in parse_pg(lines):
            dl["file"] = name
            dl["pattern"] = diagnose_pg(dl)
            dl["notes"] = notes_pg(dl)
            dl["signature"] = ("postgresql", dl["pattern"],
                               tuple(sorted(normalize_sql(q) for q in dl["queries"].values())))
            items.append(dl)
    groups = {}
    order = []
    for dl in items:
        key = dl["signature"]
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(dl)
    out = []
    for key in order:
        g = groups[key]
        engine, pattern = key[0], key[1]
        title, why, fix = (PATTERNS if engine == "mysql" else PG_PATTERNS)[pattern]
        latest = g[-1]
        times = [d["time"] for d in g if d["time"]]
        out.append({
            "engine": engine, "pattern": pattern, "title": title, "why": why, "fix": fix,
            "count": len(g), "first_seen": min(times) if times else "", "last_seen": max(times) if times else "",
            "example": export(latest), "notes": latest["notes"],
        })
    out.sort(key=lambda g: -g["count"])
    return {"deadlocks": len(items), "groups": out, "files": [n for n, _ in texts]}


def export(dl):
    if dl["engine"] == "mysql":
        return {
            "time": dl["time"], "victim": dl["victim"],
            "transactions": [{
                "n": t["n"], "trx_id": t["id"], "active_sec": t["active"], "thread": t["thread"],
                "user": t["user"], "host": t["host"], "row_locks": t["row_locks"], "sql": t["sql"],
                "holds": [lock_text(h) for h in t["holds"]] if t["holds_shown"] else None,
                "waits": lock_text(t["waits"]),
            } for t in dl["transactions"]],
        }
    return {"time": dl["time"], "victim_pid": dl["victim"], "waits": dl["waits"],
            "queries": {str(k): v for k, v in dl["queries"].items()},
            "context": dl["context"], "statement": dl["statement"]}


# ---------------------------------------------------------------- output

def to_markdown(r):
    out = ["# Deadlock report", ""]
    if not r["deadlocks"]:
        out.append("No deadlock found in %s. Expected SHOW ENGINE INNODB STATUS output, a MySQL error log "
                   "with innodb_print_all_deadlocks=ON, or a PostgreSQL log with 'deadlock detected'."
                   % ", ".join(r["files"]))
        return "\n".join(out) + "\n"
    out.append("%d deadlock%s, %d pattern%s." % (r["deadlocks"], "" if r["deadlocks"] == 1 else "s",
                                                 len(r["groups"]), "" if len(r["groups"]) == 1 else "s"))
    out.append("")
    for i, g in enumerate(r["groups"], 1):
        ex = g["example"]
        engine = "MySQL/InnoDB" if g["engine"] == "mysql" else "PostgreSQL"
        out.append("## %d. %s (%s, %d\u00d7)" % (i, g["title"], engine, g["count"]))
        out.append("")
        when = g["last_seen"]
        if g["count"] > 1 and g["first_seen"] != g["last_seen"]:
            when = "%s to %s" % (g["first_seen"], g["last_seen"])
        if when:
            out.append("Seen: %s." % when)
            out.append("")
        if g["engine"] == "mysql":
            trxs = ex["transactions"]
            out.append("| | " + " | ".join("Transaction (%d)%s" % (t["n"], " \u2014 rolled back" if t["n"] == ex["victim"] else "") for t in trxs) + " |")
            out.append("|---" * (len(trxs) + 1) + "|")
            out.append("| Statement | " + " | ".join("`%s`" % short(t["sql"]).replace("|", "\\|") for t in trxs) + " |")
            out.append("| Holds | " + " | ".join(("; ".join(t["holds"]) or "nothing shown") if t["holds"] is not None else "not printed (5.7)" for t in trxs) + " |")
            out.append("| Waits for | " + " | ".join(t["waits"] for t in trxs) + " |")
            out.append("| Open / row locks | " + " | ".join("%ss / %s" % (t["active_sec"], t["row_locks"]) for t in trxs) + " |")
        else:
            out.append("| Process | Waits for | Blocked by | Query |")
            out.append("|---|---|---|---|")
            for w in ex["waits"]:
                q = ex["queries"].get(str(w["pid"]), "")
                mark = " (rolled back)" if w["pid"] == ex["victim_pid"] else ""
                out.append("| %d%s | %s on %s | %d | `%s` |" % (w["pid"], mark, w["mode"], w["object"], w["blocked_by"],
                                                              short(q).replace("|", "\\|")))
            if ex["context"]:
                out.append("")
                out.append("Context: %s" % short(ex["context"], 200))
        out.append("")
        out.append("**Why:** " + g["why"])
        out.append("")
        out.append("**Fix:** " + g["fix"])
        for n in g["notes"]:
            out.append("")
            out.append("- " + n)
        out.append("")
    out.append("Every deadlock rolls back one transaction (MySQL error 1213, PostgreSQL SQLSTATE 40P01). "
               "Retrying that transaction is required even after the fix; the fix makes it rare.")
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Explain MySQL/InnoDB and PostgreSQL deadlocks from their logs.")
    ap.add_argument("files", nargs="+", help="SHOW ENGINE INNODB STATUS output, MySQL error log, PostgreSQL log, or - for stdin")
    ap.add_argument("--json", action="store_true", help="print JSON")
    args = ap.parse_args(argv)
    texts = []
    for path in args.files:
        if path == "-":
            texts.append(("stdin", sys.stdin.read()))
        else:
            with open(path, encoding="utf-8", errors="replace") as f:
                texts.append((path, f.read()))
    r = analyze(texts)
    sys.stdout.write(json.dumps(r, indent=2) + "\n" if args.json else to_markdown(r))
    return 1 if r["deadlocks"] else 2


if __name__ == "__main__":
    sys.exit(main())
