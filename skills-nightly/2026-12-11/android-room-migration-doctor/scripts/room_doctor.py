#!/usr/bin/env python3
"""Explain Android Room migration crashes and write the migration SQL from exported schemas.

Reads any mix of:
  - a crash log or logcat with a Room error ("Migration didn't properly handle", "A migration from 3 to 4
    was required but not found", "Room cannot verify the data integrity", SQLite errors during a migration);
  - exported Room schemas: a schema folder (1.json, 2.json, ...) or two schema files;
  - --source DIR: the app's Kotlin/Java sources, to check which migrations exist and are registered.

Usage:
  room_doctor.py crash.txt [--schemas app/schemas/com.example.AppDatabase] [--source app/src/main]
  room_doctor.py --schemas app/schemas/com.example.AppDatabase --from 3 --to 4
  room_doctor.py 3.json 4.json
Exit codes: 0 nothing wrong found, 1 problems found or migration SQL needed, 2 input not recognised.
"""
import argparse
import json
import os
import re
import sys
from collections import OrderedDict

AFFINITY = {"1": "UNDEFINED", "2": "TEXT", "3": "INTEGER", "4": "REAL", "5": "BLOB"}
SEV = {"error": 0, "warning": 1, "info": 2}
LOGCAT_PREFIXES = [
    re.compile(r"^\s*\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+\s+\d+\s+\d+\s+[VDIWEFA]\s+[^:]*?:\s?"),
    re.compile(r"^\s*\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+\s+\d+-\d+\s+\S+\s+[VDIWEFA]\s+[^:]*?:\s?"),
    re.compile(r"^\s*[VDIWEFA]/[^(:]+\(\s*\d+\):\s?"),
]
MISMATCH_RX = re.compile(r"(Migration didn't properly handle|Pre-packaged database has an invalid schema):\s*"
                         r"([^\s(]+)\(([^)]*)\)")


class InputError(Exception):
    pass


# ------------------------------------------------------------------ helpers

def affinity_of(type_name):
    """Room's TableInfo.findAffinity."""
    if type_name is None:
        return "BLOB"
    t = type_name.upper()
    if "INT" in t:
        return "INTEGER"
    if "CHAR" in t or "CLOB" in t or "TEXT" in t:
        return "TEXT"
    if "BLOB" in t:
        return "BLOB"
    if "REAL" in t or "FLOA" in t or "DOUB" in t:
        return "REAL"
    return "UNDEFINED"


def norm_default(v):
    if v is None:
        return None
    v = str(v).strip()
    if v in ("", "null", "undefined"):
        return None
    while len(v) >= 2 and v[0] == "(" and v[-1] == ")":
        v = v[1:-1].strip()
    return v


def q(name):
    return "`%s`" % name


def sample_value(col):
    aff = col["affinity"]
    if aff in ("INTEGER", "REAL", "UNDEFINED"):
        return "0"
    if aff == "BLOB":
        return "X''"
    return "''"


def strip_logcat(text):
    out = []
    for line in text.splitlines():
        for rx in LOGCAT_PREFIXES:
            m = rx.match(line)
            if m:
                line = line[m.end():]
                break
        out.append(line)
    return "\n".join(out)


def block_after(text, start):
    """Return the text inside the balanced braces that open at or after `start`."""
    i = text.find("{", start)
    if i < 0:
        return "", start
    depth, j, quote = 0, i, False
    while j < len(text):
        ch = text[j]
        if ch == "'":
            quote = not quote
        elif not quote:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[i + 1:j], j + 1
        j += 1
    return text[i + 1:], len(text)


def kv(body):
    """Key/value pairs in a Column{...}, Index{...} or ForeignKey{...} body, old or new toString format."""
    out = {}
    for m in re.finditer(r"(\w+)\s*=\s*('([^']*)'|\[([^\]]*)\]|\{([^}]*)\}|[^,\s}\]]+)", body):
        key = m.group(1)
        if m.group(3) is not None:
            val = m.group(3)
        elif m.group(4) is not None:
            val = [x.strip().strip("'`") for x in m.group(4).split(",") if x.strip()]
        elif m.group(5) is not None:
            val = [x.strip().strip("'`") for x in m.group(5).split(",") if x.strip()]
        else:
            val = m.group(2)
        out.setdefault(key, val)
    return out


def as_list(v):
    if isinstance(v, list):
        return v
    if v in (None, "", "null"):
        return []
    return [x.strip() for x in str(v).split(",") if x.strip()]


def as_bool(v):
    return str(v).strip("'").lower() == "true"


# ------------------------------------------------------------------ TableInfo parsing

def parse_tableinfo(text):
    """Parse a TableInfo / FtsTableInfo / ViewInfo toString in the old one-line or the Room 2.6+ format."""
    kind = "table"
    m = re.search(r"\b(TableInfo|FtsTableInfo|ViewInfo)\s*\{", text)
    if not m:
        return None
    if m.group(1) == "ViewInfo":
        kind = "view"
    elif m.group(1) == "FtsTableInfo":
        kind = "fts"
    body, _ = block_after(text, m.start())
    nm = re.search(r"name\s*=\s*'([^']*)'", body)
    info = {"kind": kind, "name": nm.group(1) if nm else "", "columns": OrderedDict(), "foreign_keys": [],
            "indices": [], "indices_known": True, "sql": None, "raw": body.strip()[:2000]}
    if kind == "view":
        sm = re.search(r"sql\s*=\s*'(.*)'", body, re.S)
        info["sql"] = sm.group(1).strip() if sm else ""
        return info
    if kind == "fts":
        cm = re.search(r"columns\s*=\s*[\[{]([^\]}]*)[\]}]", body)
        info["fts_columns"] = as_list(cm.group(1)) if cm else []
        om = re.search(r"options\s*=\s*[\[{]([^\]}]*)[\]}]", body)
        info["fts_options"] = as_list(om.group(1)) if om else []
        return info
    pos = 0
    while True:
        cm = re.compile(r"\bColumn\s*\{").search(body, pos)
        if not cm:
            break
        cbody, pos = block_after(body, cm.start())
        d = kv(cbody)
        dm = re.search(r"defaultValue\s*=\s*'(.*?)'\s*(?:,|\n|$)", cbody, re.S)
        if dm:
            d["defaultValue"] = dm.group(1)
        name = d.get("name", "")
        typ = d.get("type")
        aff = AFFINITY.get(str(d.get("affinity", "")).strip("'"), None) or affinity_of(typ)
        info["columns"][name] = {"name": name, "type": typ or "", "affinity": aff,
                                 "notNull": as_bool(d.get("notNull", "false")),
                                 "pk": int(str(d.get("primaryKeyPosition", "0")).strip("'") or 0),
                                 "default": norm_default(d.get("defaultValue"))}
    pos = 0
    while True:
        fm = re.compile(r"\bForeignKey\s*\{").search(body, pos)
        if not fm:
            break
        fbody, pos = block_after(body, fm.start())
        d = kv(fbody)
        info["foreign_keys"].append({"table": d.get("referenceTable", ""), "onDelete": d.get("onDelete", ""),
                                     "onUpdate": d.get("onUpdate", ""), "columns": as_list(d.get("columnNames")),
                                     "refColumns": as_list(d.get("referenceColumnNames"))})
    if re.search(r"indices\s*=\s*null", body):
        info["indices_known"] = False
    pos = 0
    while True:
        im = re.compile(r"\bIndex\s*\{").search(body, pos)
        if not im:
            break
        ibody, pos = block_after(body, im.start())
        d = kv(ibody)
        info["indices"].append({"name": d.get("name", ""), "unique": as_bool(d.get("unique", "false")),
                                "columns": as_list(d.get("columns")), "orders": as_list(d.get("orders"))})
    return info


def from_schema_entity(e):
    """Turn an exported-schema entity into the same shape as a parsed TableInfo."""
    info = {"kind": "fts" if e.get("ftsVersion") else "table", "name": e["tableName"], "columns": OrderedDict(),
            "foreign_keys": [], "indices": [], "indices_known": True, "sql": None,
            "createSql": e.get("createSql", "").replace("${TABLE_NAME}", e["tableName"])}
    pk_cols = (e.get("primaryKey") or {}).get("columnNames", [])
    for f in e.get("fields", []):
        info["columns"][f["columnName"]] = {
            "name": f["columnName"], "type": f.get("affinity", ""), "affinity": affinity_of(f.get("affinity")),
            "notNull": bool(f.get("notNull")), "pk": pk_cols.index(f["columnName"]) + 1
            if f["columnName"] in pk_cols else 0, "default": norm_default(f.get("defaultValue"))}
    info["autoGenerate"] = bool((e.get("primaryKey") or {}).get("autoGenerate"))
    for fk in e.get("foreignKeys", []):
        info["foreign_keys"].append({"table": fk.get("table", ""), "onDelete": fk.get("onDelete", "NO ACTION"),
                                     "onUpdate": fk.get("onUpdate", "NO ACTION"), "columns": fk.get("columns", []),
                                     "refColumns": fk.get("referencedColumns", [])})
    for ix in e.get("indices", []):
        info["indices"].append({"name": ix["name"], "unique": bool(ix.get("unique")),
                                "columns": ix.get("columnNames", []), "orders": ix.get("orders", []),
                                "createSql": ix.get("createSql", "").replace("${TABLE_NAME}", e["tableName"])})
    return info


# ------------------------------------------------------------------ comparing

def fk_key(fk):
    return (fk["table"], str(fk["onDelete"]).upper(), str(fk["onUpdate"]).upper(), tuple(fk["columns"]),
            tuple(fk["refColumns"]))


def index_matches(a, b):
    """Room's Index.equals: names starting with index_ match any other index_ name."""
    if a["unique"] != b["unique"] or a["columns"] != b["columns"]:
        return False
    if a["name"].startswith("index_"):
        return b["name"].startswith("index_")
    return a["name"] == b["name"]


def compare(expected, found):
    """List the differences Room's TableInfo.equals would see. Expected = from the entity, found = database."""
    diffs = []
    if expected["kind"] == "view" or found["kind"] == "view":
        if re.sub(r"\s+", " ", expected.get("sql") or "") != re.sub(r"\s+", " ", found.get("sql") or ""):
            diffs.append({"what": "view_sql", "expected": expected.get("sql"), "found": found.get("sql")})
        return diffs
    if expected["kind"] == "fts":
        if expected.get("fts_columns") != found.get("fts_columns"):
            diffs.append({"what": "fts_columns", "expected": expected.get("fts_columns"),
                          "found": found.get("fts_columns")})
        if expected.get("fts_options") != found.get("fts_options"):
            diffs.append({"what": "fts_options", "expected": expected.get("fts_options"),
                          "found": found.get("fts_options")})
        return diffs
    ec, fc = expected["columns"], found["columns"]
    for name, c in ec.items():
        if name not in fc:
            diffs.append({"what": "missing_column", "column": name, "expected": c})
            continue
        f = fc[name]
        if c["affinity"] != f["affinity"]:
            diffs.append({"what": "type", "column": name, "expected": c, "found": f})
        if c["notNull"] != f["notNull"]:
            diffs.append({"what": "not_null", "column": name, "expected": c, "found": f})
        if c["pk"] != f["pk"]:
            diffs.append({"what": "primary_key", "column": name, "expected": c, "found": f})
        if c["default"] is not None and c["default"] != f["default"]:
            diffs.append({"what": "default", "column": name, "expected": c, "found": f})
    for name, f in fc.items():
        if name not in ec:
            diffs.append({"what": "extra_column", "column": name, "found": f})
    ek = set(fk_key(x) for x in expected["foreign_keys"])
    fk = set(fk_key(x) for x in found["foreign_keys"])
    for x in expected["foreign_keys"]:
        if fk_key(x) not in fk:
            diffs.append({"what": "missing_fk", "fk": x})
    for x in found["foreign_keys"]:
        if fk_key(x) not in ek:
            diffs.append({"what": "extra_fk", "fk": x})
    if expected["indices_known"] and found["indices_known"]:
        for ix in expected["indices"]:
            if not any(index_matches(ix, o) for o in found["indices"]):
                diffs.append({"what": "missing_index", "index": ix})
        for ix in found["indices"]:
            if not any(index_matches(o, ix) for o in expected["indices"]):
                diffs.append({"what": "extra_index", "index": ix})
    return diffs


def renames(diffs):
    """Pair one missing and one extra column with the same affinity: most likely a rename."""
    miss = [d for d in diffs if d["what"] == "missing_column"]
    extra = [d for d in diffs if d["what"] == "extra_column"]
    pairs = []
    for m in miss:
        cands = [e for e in extra if e["found"]["affinity"] == m["expected"]["affinity"]]
        if len(cands) == 1 and len(miss) == 1 or (len(cands) == 1 and len(extra) == 1):
            pairs.append((cands[0]["column"], m["column"]))
    return pairs


# ------------------------------------------------------------------ SQL writing

def column_sql(c, autogen=False):
    s = "%s %s" % (q(c["name"]), c["type"] or c["affinity"])
    if autogen:
        return s + " PRIMARY KEY AUTOINCREMENT NOT NULL"
    if c["notNull"]:
        s += " NOT NULL"
    if c["default"] is not None:
        s += " DEFAULT %s" % c["default"]
    return s


def create_sql(info, name=None):
    """Exact createSql from an exported schema when known, else rebuilt from TableInfo in Room's layout."""
    name = name or info["name"]
    if info.get("createSql"):
        return re.sub(r"(CREATE TABLE IF NOT EXISTS )`[^`]+`", lambda m: m.group(1) + q(name), info["createSql"],
                      count=1)
    cols = list(info["columns"].values())
    pk = sorted([c for c in cols if c["pk"]], key=lambda c: c["pk"])
    cols = pk + [c for c in cols if not c["pk"]]
    parts = [column_sql(c) for c in cols]
    if pk:
        parts.append("PRIMARY KEY(%s)" % ", ".join(q(c["name"]) for c in pk))
    for fk in info["foreign_keys"]:
        parts.append("FOREIGN KEY(%s) REFERENCES %s(%s) ON UPDATE %s ON DELETE %s" % (
            ", ".join(q(c) for c in fk["columns"]), q(fk["table"]), ", ".join(q(c) for c in fk["refColumns"]),
            fk["onUpdate"] or "NO ACTION", fk["onDelete"] or "NO ACTION"))
    return "CREATE TABLE IF NOT EXISTS %s (%s)" % (q(name), ", ".join(parts))


def index_sql(ix, table):
    if ix.get("createSql"):
        return ix["createSql"]
    return "CREATE %sINDEX IF NOT EXISTS %s ON %s (%s)" % ("UNIQUE " if ix["unique"] else "", q(ix["name"]), q(table),
                                                           ", ".join(q(c) for c in ix["columns"]))


def can_add_column(c, info):
    """SQLite ALTER TABLE ADD COLUMN limits: no PK, NOT NULL needs a default, REFERENCES needs NULL default."""
    if c["pk"]:
        return False, "it is part of the primary key"
    if any(c["name"] in fk["columns"] for fk in info["foreign_keys"]) and (c["notNull"] or c["default"]):
        return False, "it has a foreign key and is NOT NULL or has a default"
    if any(c["name"] in ix["columns"] and ix["unique"] for ix in info["indices"]):
        return True, "unique index created separately"
    return True, ""


def recreate_sql(old, new, rename_map=None, table=None):
    """The 12-step-lite pattern: create new table, copy, drop, rename, recreate indices."""
    table = table or new["name"]
    rename_map = rename_map or {}
    tmp = "_new_" + table
    stmts = [create_sql(new, tmp)]
    notes = []
    dst, src = [], []
    for name, c in new["columns"].items():
        old_name = rename_map.get(name, name)
        if old_name in old["columns"]:
            o = old["columns"][old_name]
            expr = q(old_name)
            if c["notNull"] and not o["notNull"]:
                fill = c["default"] if c["default"] is not None else sample_value(c)
                expr = "COALESCE(%s, %s)" % (q(old_name), fill)
                notes.append("%s.%s becomes NOT NULL: existing NULLs are copied as %s; change it if another value "
                             "fits better." % (table, name, fill))
            dst.append(q(name))
            src.append(expr)
        elif c["notNull"] and c["default"] is None and not c["pk"]:
            dst.append(q(name))
            src.append(sample_value(c))
            notes.append("%s.%s is new and NOT NULL without a default: existing rows get %s; change it if another "
                         "value fits better." % (table, name, sample_value(c)))
    stmts.append("INSERT INTO %s (%s) SELECT %s FROM %s" % (q(tmp), ", ".join(dst), ", ".join(src), q(table)))
    stmts.append("DROP TABLE %s" % q(table))
    stmts.append("ALTER TABLE %s RENAME TO %s" % (q(tmp), q(table)))
    for ix in new["indices"]:
        stmts.append(index_sql(ix, table))
    dropped = [n for n in old["columns"] if n not in new["columns"] and n not in rename_map.values()]
    if dropped:
        notes.append("Not copied (no longer in the entity): %s.%s." % (table, ", ".join(dropped)))
    if new["foreign_keys"]:
        notes.append("%s has foreign keys: after copying, check them with PRAGMA foreign_key_check(%s) (Room's "
                     "AutoMigration does the same)." % (table, q(table)))
    if not new.get("createSql") and any(c["pk"] for c in new["columns"].values()):
        notes.append("CREATE TABLE was rebuilt from the error message. If the @PrimaryKey uses autoGenerate = true, "
                     "copy createSql from the exported schema instead so AUTOINCREMENT is kept.")
    return stmts, notes


def kotlin_migration(frm, to, stmts):
    lines = ["val MIGRATION_%s_%s = object : Migration(%s, %s) {" % (frm, to, frm, to),
             "    override fun migrate(db: SupportSQLiteDatabase) {"]
    for s in stmts:
        lit = s.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
        lines.append('        db.execSQL("%s")' % lit)
    lines += ["    }", "}"]
    return "\n".join(lines)


def fix_for_table(expected, found, diffs, mode="crash"):
    """Return (explanations, sql statements, notes) for one mismatching table."""
    table = expected["name"]
    crash = mode == "crash"
    expl, stmts, notes = [], [], []
    if expected["kind"] == "view":
        expl.append("The view's SQL in the database differs from the @DatabaseView query.")
        stmts = ["DROP VIEW IF EXISTS %s" % q(table), "CREATE VIEW %s AS %s" % (q(table), expected.get("sql") or "...")]
        return expl, stmts, notes
    if expected["kind"] == "fts":
        expl.append("The FTS table's columns or options differ from the @Fts entity. FTS tables cannot be altered: "
                    "drop and recreate it, then rebuild its content.")
        stmts = ["DROP TABLE IF EXISTS %s" % q(table),
                 "-- then the CREATE VIRTUAL TABLE statement from the exported schema (createSql)"]
        return expl, stmts, notes
    pairs = renames(diffs)
    rename_map = {new: old for old, new in pairs}
    needs_recreate = False
    alter = []
    for d in diffs:
        w, col = d["what"], d.get("column")
        if w == "missing_column":
            if col in rename_map:
                continue
            c = d["expected"]
            ok, why = can_add_column(c, expected)
            req = "NOT NULL" if c["notNull"] else "nullable"
            expl.append(("Column %s (%s, %s) is in the entity but the migration never created it." if crash
                         else "New column %s (%s, %s).") % (col, c["type"] or c["affinity"], req))
            if ok:
                cc = dict(c)
                if cc["notNull"] and cc["default"] is None:
                    cc["default"] = sample_value(c)
                    notes.append("SQLite needs a DEFAULT to add a NOT NULL column to existing rows; %s is a "
                                 "placeholder for %s.%s. Room does not compare it while the entity declares no "
                                 "defaultValue." % (cc["default"], table, col))
                alter.append("ALTER TABLE %s ADD COLUMN %s" % (q(table), column_sql(cc)))
            else:
                needs_recreate = True
                expl.append("It cannot be added with ALTER TABLE because %s." % why)
        elif w == "extra_column":
            if col in rename_map.values():
                continue
            expl.append(("Column %s exists in the database but not in the entity (field removed or renamed, or "
                         "the migration added a column the entity does not have)." if crash else
                         "Column %s was removed; SQLite needs the table recreated to drop it on older Android "
                         "versions.") % col)
            needs_recreate = True
        elif w == "type":
            expl.append(("Column %s: the entity expects %s (%s) but the database has %s (%s)." if crash else
                         "Column %s changes type to %s (%s) from %s (%s).") % (
                col, d["expected"]["type"] or d["expected"]["affinity"], d["expected"]["affinity"],
                d["found"]["type"] or d["found"]["affinity"], d["found"]["affinity"]))
            needs_recreate = True
        elif w == "not_null":
            if d["expected"]["notNull"] and not crash:
                expl.append("Column %s becomes NOT NULL." % col)
            elif d["expected"]["notNull"]:
                expl.append("Column %s: the entity field is non-null (NOT NULL expected) but the column allows NULL. "
                            "In Kotlin a String/Int field without ? is NOT NULL; the migration probably ran "
                            "ADD COLUMN without NOT NULL." % col)
                if crash:
                    notes.append("If NULL is a valid value for %s, the other fix is to make the field nullable (add ? "
                                 "in Kotlin) and keep the column as it is." % col)
            else:
                expl.append(("Column %s: the entity field is nullable but the column is NOT NULL." if crash else
                             "Column %s becomes nullable.") % col)
            needs_recreate = True
        elif w == "primary_key":
            expl.append("Column %s: primary key position %d expected, %d found." % (
                col, d["expected"]["pk"], d["found"]["pk"]))
            needs_recreate = True
        elif w == "default":
            expl.append(("Column %s: the entity declares defaultValue %s but the database column has %s. Room "
                         "compares defaults that the entity declares." if crash else
                         "Column %s gets default %s (was %s); SQLite cannot change a default without recreating "
                         "the table.") % (
                            col, d["expected"]["default"], d["found"]["default"] or "no default"))
            needs_recreate = True
        elif w in ("missing_fk", "extra_fk"):
            fk = d["fk"]
            expl.append("Foreign key (%s) -> %s(%s) ON DELETE %s is %s." % (
                ", ".join(fk["columns"]), fk["table"], ", ".join(fk["refColumns"]), fk["onDelete"],
                ("expected but missing" if w == "missing_fk" else "in the database but not in the entity") if crash
                else ("added" if w == "missing_fk" else "removed")))
            needs_recreate = True
        elif w == "missing_index":
            ix = d["index"]
            expl.append(("Index %s on (%s)%s is expected but missing." if crash else "New index %s on (%s)%s.") % (
                ix["name"], ", ".join(ix["columns"]), " UNIQUE" if ix["unique"] else ""))
            alter.append(index_sql(ix, table))
        elif w == "extra_index":
            ix = d["index"]
            expl.append(("Index %s on (%s) exists but the entity does not declare it." if crash else
                         "Index %s on (%s) was removed.") % (
                ix["name"], ", ".join(ix["columns"])))
            alter.append("DROP INDEX IF EXISTS %s" % q(ix["name"]))
    for old, new in pairs:
        expl.append(("Column %s in the database and %s in the entity look like one column that was renamed." if crash
                     else "Column %s looks renamed to %s (one removed, one added, same type).") % (old, new))
        needs_recreate = True
    if needs_recreate:
        stmts, n2 = recreate_sql(found, expected, rename_map, table)
        notes += n2
        if pairs:
            notes.append("On minSdk 30+ (SQLite 3.25+) a rename alone can be ALTER TABLE %s RENAME COLUMN %s TO %s." % (
                q(table), q(pairs[0][0]), q(pairs[0][1])))
    else:
        stmts = alter
    return expl, stmts, notes


# ------------------------------------------------------------------ crash log analysis

def analyse_crash(text, schemas):
    text = strip_logcat(text)
    findings = []
    for m in MISMATCH_RX.finditer(text):
        tail = text[m.end():]
        e_at = tail.find("Expected:")
        f_at = tail.find("Found:")
        if e_at < 0 or f_at < 0:
            continue
        end = re.search(r"\n\s*at [\w$.]+\(|\nCaused by:|\n\s*\.\.\. \d+ more", tail[f_at:])
        exp = parse_tableinfo(tail[e_at:f_at])
        fnd = parse_tableinfo(tail[f_at:f_at + (end.start() if end else len(tail))])
        if not exp or not fnd:
            continue
        table, entity = m.group(2), m.group(3)
        prepackaged = m.group(1).startswith("Pre-packaged")
        if exp["kind"] == "table" and schemas:
            for v in sorted(schemas, reverse=True):
                match = [e for e in schemas[v].get("entities", []) if e["tableName"] == table and
                         set(f["columnName"] for f in e.get("fields", [])) == set(exp["columns"])]
                if match:
                    exp["createSql"] = from_schema_entity(match[0])["createSql"]
                    exp["schema_version"] = v
                    for ix in exp["indices"]:
                        for sx in match[0].get("indices", []):
                            if sx["name"] == ix["name"]:
                                ix["createSql"] = sx["createSql"].replace("${TABLE_NAME}", table)
                    break
        diffs = compare(exp, fnd)
        expl, stmts, notes = fix_for_table(exp, fnd, diffs)
        if not fnd["columns"] and exp["kind"] == "table":
            expl = ["Table %s does not exist in the database at all: the migration never created it." % table]
            stmts = [create_sql(exp)] + [index_sql(ix, table) for ix in exp["indices"]]
            notes = []
        if exp.get("schema_version"):
            notes.append("CREATE TABLE is the exact createSql from %d.json." % exp["schema_version"])
        if prepackaged:
            expl.append("The database file shipped in assets (createFromAsset/createFromFile) does not match the "
                        "entities; fix the file itself (open it with sqlite3 and apply the SQL) rather than a "
                        "Migration.")
        findings.append({"kind": "schema_mismatch", "severity": "error", "table": table, "entity": entity,
                         "title": "%s does not match %s after the migration" % (table, entity or "the entity"),
                         "explanation": expl, "sql": stmts, "notes": notes,
                         "differences": [summ(d) for d in diffs]})
        if not prepackaged and fnd["columns"]:
            findings[-1]["notes"].append("Room runs the migration and this check in one transaction, so the failed "
                                         "upgrade was rolled back: devices are still on the old version, and a "
                                         "corrected migration in the next build is enough.")
    m = re.search(r"A migration from (\d+) to (\d+) was required but not found", text)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        down = a > b
        findings.append({
            "kind": "missing_migration", "severity": "error", "from": a, "to": b,
            "title": "No migration path from version %d to %d" % (a, b),
            "explanation": ["The installed database is version %d and the app's @Database is version %d. Room "
                            "found no chain of Migration objects from %d to %d." % (a, b, a, b) +
                            (" This is a downgrade: an older build was installed over a newer one." if down else "")],
            "sql": [], "notes": [
                "Add the missing Migration(%d, %d) (or a chain of steps) and pass it to .addMigrations(...); "
                "a Migration object that exists but is not passed to addMigrations does not count." % (a, b)
                if not down else "For test devices use .fallbackToDestructiveMigrationOnDowngrade(); for "
                                 "users, never ship a lower database version.",
                "To see which steps exist and which are missing, run again with --schemas and --source."]})
    m = re.search(r"Room cannot verify the data integrity", text)
    if m:
        hm = re.search(r"Expected identity hash:\s*(\w+),\s*found:\s*(\w+)", text)
        m = hm or m
        findings.append({
            "kind": "identity_hash", "severity": "error",
            "title": "Schema changed without a version bump",
            "explanation": ["The entities changed (Room's identity hash %s differs from the database's %s) but the "
                            "@Database version stayed the same, so Room ran no migration." % (
                                m.group(1) if hm else "?", m.group(2) if hm else "?")],
            "sql": [], "notes": [
                "If this version was never released: uninstall the app or clear its data on the test device.",
                "If it was released: raise version in @Database by one and write the migration for the change "
                "(diff the two exported schemas with --schemas DIR --from N --to N+1)."]})
    for rx, kind, title, expl, note in SQLITE_ERRORS:
        mm = re.search(rx, text)
        if mm:
            findings.append({"kind": kind, "severity": "error", "title": title % mm.groups() if "%" in title else title,
                             "explanation": [expl % mm.groups() if "%" in expl else expl], "sql": [],
                             "notes": [note]})
    return findings


SQLITE_ERRORS = [
    (r"duplicate column name:\s*(\w+)", "duplicate_column", "Migration adds column %s twice",
     "ALTER TABLE ADD COLUMN %s ran on a database that already has the column: two steps add it (for example an "
     "AutoMigration and a hand-written Migration), or a migration was edited after release and devices that ran "
     "the old version already have the column.",
     "Remove the duplicate ADD COLUMN, or check first: query PRAGMA table_info(`table`) and only add the column "
     "when it is missing."),
    (r"Cannot add a NOT NULL column with default value NULL", "not_null_no_default",
     "ADD COLUMN ... NOT NULL without a DEFAULT", "SQLite cannot add a NOT NULL column to a table that has rows "
     "unless the column has a DEFAULT.",
     "Write ALTER TABLE `t` ADD COLUMN `c` INTEGER NOT NULL DEFAULT 0 (pick the value existing rows should get)."),
    (r"no such table:\s*([\w`.]+)", "no_such_table", "The migration uses table %s, which does not exist",
     "A statement refers to %s before it was created, or with a different name (Room table names are the entity "
     "name unless tableName is set).", "Create it first with the createSql from the exported schema."),
    (r"no such column:\s*([\w`.]+)", "no_such_column", "The migration uses column %s, which does not exist",
     "A statement (often INSERT ... SELECT while recreating a table) reads %s from a table that does not have it.",
     "Copy only columns that exist in the old table; use a literal for new columns."),
    (r"FOREIGN KEY constraint failed", "fk_failed", "Foreign key check failed after the migration",
     "Rows point to parent rows that do not exist, usually after a table was recreated or data was copied in the "
     "wrong order.", "Run PRAGMA foreign_key_check on a copy of the database to see the rows, then delete or fix "
     "them in the migration."),
    (r"UNIQUE constraint failed:\s*([\w.]+)", "unique_failed", "Duplicate values for unique %s",
     "A new UNIQUE index or a copy into a table with one found duplicate values in %s.",
     "Remove duplicates before creating the index (DELETE ... WHERE rowid NOT IN (SELECT MIN(rowid) ... GROUP BY "
     "...))."),
    (r"Schema '(\d+)\.json' required for migration was not found", "schema_file_missing",
     "Exported schema %s.json is missing", "AutoMigration needs the exported schema of both versions; %s.json is "
     "not in the schema folder.",
     "Check out the commit that released that version, build once with exportSchema = true, and commit the "
     "schema file."),
    (r"AutoMigration Failure[^\n]*(?:\n[^\n]*){0,3}?(?:renamed|removed)", "automigration_spec",
     "AutoMigration needs a spec for a rename or deletion",
     "AutoMigration cannot tell a rename from a delete-and-add.",
     "Add an AutoMigrationSpec with @RenameColumn/@DeleteColumn (or @RenameTable/@DeleteTable) and pass it as "
     "spec = in the AutoMigration."),
]


def summ(d):
    out = {"what": d["what"]}
    if "column" in d:
        out["column"] = d["column"]
    for k in ("expected", "found"):
        if isinstance(d.get(k), dict):
            out[k] = {x: d[k][x] for x in ("type", "affinity", "notNull", "pk", "default")}
        elif d.get(k) is not None:
            out[k] = d[k]
    if "fk" in d:
        out["fk"] = d["fk"]
    if "index" in d:
        out["index"] = {k: v for k, v in d["index"].items() if k != "createSql"}
    return out


# ------------------------------------------------------------------ schema diff

def load_schema(path):
    try:
        with open(path) as fh:
            d = json.load(fh)
    except (IOError, OSError) as e:
        raise InputError("Cannot read %s: %s" % (path, e))
    except ValueError as e:
        raise InputError("%s is not valid JSON: %s" % (path, e))
    if "database" not in d or "entities" not in d.get("database", {}):
        raise InputError("%s is not an exported Room schema (no database.entities)." % path)
    return d["database"]


def load_schema_dir(path):
    out = {}
    for name in os.listdir(path):
        m = re.match(r"^(\d+)\.json$", name)
        if m:
            out[int(m.group(1))] = load_schema(os.path.join(path, name))
    if not out:
        sub = [os.path.join(path, n) for n in sorted(os.listdir(path)) if os.path.isdir(os.path.join(path, n))]
        for s in sub:
            if any(re.match(r"^\d+\.json$", n) for n in os.listdir(s)):
                return load_schema_dir(s)
        raise InputError("No N.json schema files in %s. Room writes them to the folder set by room.schemaLocation "
                         "(or the room.schemaLocation KSP/kapt argument), one subfolder per database." % path)
    return out


def diff_schemas(old, new, frm, to):
    oe = {e["tableName"]: from_schema_entity(e) for e in old.get("entities", [])}
    ne = {e["tableName"]: from_schema_entity(e) for e in new.get("entities", [])}
    ov = {v["viewName"]: v for v in old.get("views", [])}
    nv = {v["viewName"]: v for v in new.get("views", [])}
    stmts, notes, changes = [], [], []
    added = [t for t in ne if t not in oe]
    removed = [t for t in oe if t not in ne]
    renamed = {}
    for t in list(added):
        for r in list(removed):
            a, b = set(ne[t]["columns"]), set(oe[r]["columns"])
            if a and len(a & b) >= 0.8 * max(len(a), len(b)):
                renamed[r] = t
                added.remove(t)
                removed.remove(r)
                break
    auto_ok = True
    for r, t in renamed.items():
        changes.append("Table %s looks renamed to %s (same columns)." % (r, t))
        stmts.append("ALTER TABLE %s RENAME TO %s" % (q(r), q(t)))
        oe[t] = dict(oe[r], name=t)
        auto_ok = False
    for t in added:
        changes.append("New table %s." % t)
        stmts.append(ne[t]["createSql"])
        for ix in ne[t]["indices"]:
            stmts.append(ix["createSql"])
    for t in sorted(set(oe) & set(ne)):
        o, n = oe[t], ne[t]
        if n["kind"] == "fts" or o["kind"] == "fts":
            if o.get("createSql") != n.get("createSql"):
                changes.append("FTS table %s changed: drop, recreate and rebuild its content." % t)
                stmts += ["DROP TABLE IF EXISTS %s" % q(t), n["createSql"]]
                auto_ok = False
            continue
        diffs = compare(n, o)
        if not diffs:
            continue
        expl, s, nn = fix_for_table(n, o, diffs, mode="diff")
        changes += ["%s: %s" % (t, x) for x in expl]
        stmts += s
        notes += nn
        if any(d["what"] in ("extra_column", "type", "not_null", "primary_key", "missing_fk", "extra_fk")
               for d in diffs) or renames(diffs):
            auto_ok = False
        for d in diffs:
            if d["what"] == "missing_column" and d["expected"]["notNull"] and d["expected"]["default"] is None:
                auto_ok = False
                notes.append("AutoMigration refuses a new NOT NULL column without a default: give %s.%s "
                             "@ColumnInfo(defaultValue = \"...\") or keep the hand-written Migration." % (
                                 t, d["column"]))
    for t in removed:
        changes.append("Table %s was removed (or renamed to something with different columns)." % t)
        stmts.append("DROP TABLE IF EXISTS %s" % q(t))
        auto_ok = False
    for v in sorted(set(ov) | set(nv)):
        if v in nv and (v not in ov or ov[v].get("createSql") != nv[v].get("createSql")):
            changes.append("View %s %s." % (v, "changed" if v in ov else "added"))
            stmts += ["DROP VIEW IF EXISTS %s" % q(v), nv[v]["createSql"].replace("${VIEW_NAME}", v)]
        elif v not in nv:
            changes.append("View %s removed." % v)
            stmts.append("DROP VIEW IF EXISTS %s" % q(v))
    same_hash = old.get("identityHash") == new.get("identityHash")
    if frm == to and changes:
        notes.insert(0, "Both files say version %d but describe different schemas: the entities changed without a "
                        "version bump. Raise the @Database version and use this as Migration(%d, %d)." % (frm, frm,
                                                                                                         frm + 1))
    return {"from": frm, "to": to, "changes": changes, "sql": stmts, "notes": notes,
            "kotlin": kotlin_migration(frm, to, stmts) if stmts else "",
            "auto_migration_ok": auto_ok and bool(stmts), "identical": same_hash or not changes}


# ------------------------------------------------------------------ source scan

def scan_source(root):
    files = []
    for d, _, names in os.walk(root):
        if any(p in d for p in (os.sep + "build", os.sep + ".gradle", os.sep + ".git")):
            continue
        for n in names:
            if n.endswith((".kt", ".java")):
                files.append(os.path.join(d, n))
    res = {"files": 0, "db_version": None, "db_class": None, "migrations": [], "auto": [], "added": set(),
           "destructive": [], "export_schema": None, "builder_found": False}
    for p in files:
        try:
            with open(p, encoding="utf-8", errors="replace") as fh:
                src = fh.read()
        except (IOError, OSError):
            continue
        res["files"] += 1
        rel = os.path.relpath(p, root)
        for m in re.finditer(r"@Database\s*\(", src):
            body = src[m.end():m.end() + 3000]
            vm = re.search(r"\bversion\s*=\s*(\d+)", body)
            if vm:
                res["db_version"] = int(vm.group(1))
                cm = re.search(r"(?:abstract\s+)?class\s+(\w+)", src[m.end():])
                res["db_class"] = cm.group(1) if cm else None
                em = re.search(r"exportSchema\s*=\s*(true|false)", body)
                res["export_schema"] = em.group(1) if em else None
            for am in re.finditer(r"AutoMigration\s*\(\s*from\s*=\s*(\d+)\s*,\s*to\s*=\s*(\d+)", body):
                res["auto"].append((int(am.group(1)), int(am.group(2)), rel))
        for m in re.finditer(r"(?:val|var|object|static\s+final\s+Migration|Migration)\s+(\w+)\s*(?::\s*Migration)?"
                             r"\s*=?\s*(?:object\s*:\s*|new\s+)?Migration\s*\(\s*(?:startVersion\s*=\s*)?(\d+)\s*,"
                             r"\s*(?:endVersion\s*=\s*)?(\d+)\s*\)", src):
            res["migrations"].append({"name": m.group(1), "from": int(m.group(2)), "to": int(m.group(3)),
                                      "file": rel})
        for m in re.finditer(r"object\s+(\w+)\s*:\s*Migration\s*\(\s*(\d+)\s*,\s*(\d+)\s*\)", src):
            if not any(x["name"] == m.group(1) for x in res["migrations"]):
                res["migrations"].append({"name": m.group(1), "from": int(m.group(2)), "to": int(m.group(3)),
                                          "file": rel})
        for m in re.finditer(r"\.addMigrations\s*\(([^)]*(?:\([^)]*\)[^)]*)*)\)", src, re.S):
            res["builder_found"] = True
            for name in re.findall(r"[A-Za-z_]\w*", m.group(1)):
                res["added"].add(name)
            for mm in re.finditer(r"Migration\s*\(\s*(\d+)\s*,\s*(\d+)", m.group(1)):
                res["migrations"].append({"name": "<inline %s_%s>" % mm.groups(), "from": int(mm.group(1)),
                                          "to": int(mm.group(2)), "file": rel})
                res["added"].add("<inline %s_%s>" % mm.groups())
        if re.search(r"Room\.(?:database|inMemoryDatabase)Builder", src):
            res["builder_found"] = True
        for m in re.finditer(r"\.(fallbackToDestructiveMigration\w*)\s*\(", src):
            res["destructive"].append((m.group(1), rel))
    res["added"] = sorted(res["added"])
    return res


def path_exists(edges, start, end):
    """Room's MigrationContainer.findMigrationPath: from start, take the step that goes furthest up to end."""
    cur, path = start, []
    while cur != end:
        steps = [e for e in edges if e[0] == cur and cur < e[1] <= end]
        if not steps:
            return None
        nxt = max(steps, key=lambda e: e[1])
        path.append(nxt)
        cur = nxt[1]
    return path


def analyse_source(src, schemas):
    findings = []
    if not src["files"]:
        return [{"kind": "no_sources", "severity": "warning", "title": "No .kt or .java files under --source",
                 "explanation": ["Point --source at the module's src folder."], "sql": [], "notes": []}]
    version = src["db_version"]
    if version is None:
        return [{"kind": "no_database", "severity": "warning", "title": "No @Database(version = N) found",
                 "explanation": ["Point --source at the module that declares the @Database class."], "sql": [],
                 "notes": []}]
    edges = [(m["from"], m["to"], m["name"]) for m in src["migrations"] if m["name"] in src["added"]]
    edges += [(a, b, "AutoMigration(%d, %d)" % (a, b)) for a, b, _ in src["auto"]]
    for m in src["migrations"]:
        if m["name"] not in src["added"] and src["builder_found"]:
            findings.append({
                "kind": "migration_not_added", "severity": "error",
                "title": "%s (%d to %d) is defined but never passed to addMigrations" % (m["name"], m["from"], m["to"]),
                "explanation": ["%s in %s is not in any .addMigrations(...) call, so Room does not know it. Users "
                                "on version %d hit 'A migration from %d to ... was required but not found'%s." % (
                                    m["name"], m["file"], m["from"], m["from"],
                                    " or lose their data (fallbackToDestructiveMigration)" if src["destructive"]
                                    else "")],
                "sql": [], "notes": ["Add it: .addMigrations(%s)" % ", ".join(
                    sorted(set([x for x in src["added"] if not x.startswith("<")] + [m["name"]])))]})
    known = sorted(schemas) if schemas else []
    start_versions = [v for v in known if v < version] or sorted(set(e[0] for e in edges if e[0] < version))
    broken = []
    for v in start_versions:
        p = path_exists(edges, v, version)
        if p is None:
            broken.append(v)
    if broken:
        destructive = ", ".join(sorted(set(d[0] for d in src["destructive"])))
        findings.append({
            "kind": "no_path", "severity": "error",
            "title": "No migration path to version %d from %s" % (version, ", ".join(str(v) for v in broken)),
            "explanation": ["Users still on version %s crash on update%s. Registered steps: %s." % (
                " or ".join([", ".join(str(v) for v in broken[:-1]), str(broken[-1])]) if len(broken) > 1
                else str(broken[0]),
                " (or, with %s, lose all their data)" % destructive if destructive else "",
                ", ".join("%d->%d" % (a, b) for a, b, _ in sorted(edges)) or "none")],
            "sql": [], "notes": ["Write the missing step(s) %s; diff the schemas with --schemas DIR --from A --to B." %
                                 ", ".join("%d->%d" % gap for gap in gaps(edges, broken, version))]})
    if schemas is not None:
        missing = [v for v in range(min(known or [version]), version + 1) if v not in known]
        if version not in known:
            findings.append({"kind": "current_schema_missing", "severity": "warning",
                             "title": "No exported schema for the current version %d" % version,
                             "explanation": ["Build the app once with exportSchema = true and room.schemaLocation set, "
                                             "and commit %d.json; AutoMigration and MigrationTestHelper need it." %
                                             version], "sql": [], "notes": []})
            missing = [v for v in missing if v != version]
        if missing:
            findings.append({"kind": "schema_gap", "severity": "warning",
                             "title": "Exported schemas missing for version %s" % ", ".join(str(v) for v in missing),
                             "explanation": ["Without them those steps cannot use AutoMigration or be tested with "
                                             "MigrationTestHelper."], "sql": [], "notes": []})
    if src["export_schema"] == "false":
        findings.append({"kind": "export_off", "severity": "warning", "title": "exportSchema = false",
                         "explanation": ["Without exported schemas there is no record of old versions to write or "
                                         "test migrations against."], "sql": [],
                         "notes": ["Set exportSchema = true and room.schemaLocation, and commit the JSON files."]})
    if src["destructive"]:
        findings.append({"kind": "destructive_fallback", "severity": "info",
                         "title": "Destructive fallback is on (%s)" % ", ".join(sorted(set(d[0] for d in
                                                                                        src["destructive"]))),
                         "explanation": ["A missing migration does not crash: Room deletes the user's database "
                                         "instead. Make sure that is acceptable for this data."], "sql": [],
                         "notes": []})
    return findings


def gaps(edges, broken, version):
    out = []
    for v in broken:
        cur = v
        while cur < version:
            steps = [e for e in edges if e[0] == cur and cur < e[1] <= version]
            if not steps:
                out.append((cur, cur + 1))
                cur += 1
            else:
                cur = max(e[1] for e in steps)
    return sorted(set(out))


# ------------------------------------------------------------------ output

def verdict(res):
    errs = [f for f in res["findings"] if f["severity"] == "error"]
    if errs:
        f = errs[0]
        s = f["title"]
        if f["kind"] == "schema_mismatch" and f["explanation"]:
            s += ": " + f["explanation"][0]
        s = s.rstrip(".") + "."
        if len(errs) > 1:
            s += " Also: " + "; ".join(x["title"] for x in errs[1:3]) + "."
        return s
    if res.get("diff"):
        d = res["diff"]
        if d["identical"] and d["from"] == d["to"]:
            return "The two schema files describe the same database (version %d)." % d["from"]
        if d["identical"]:
            return "No schema changes between version %d and %d: an empty Migration(%d, %d) is enough." % (
                d["from"], d["to"], d["from"], d["to"])
        return "Version %d to %d needs %d SQL statement%s (%s)." % (
            d["from"], d["to"], len(d["sql"]), "" if len(d["sql"]) == 1 else "s",
            "AutoMigration can do it" if d["auto_migration_ok"] else "write a Migration")
    warns = [f for f in res["findings"] if f["severity"] == "warning"]
    if warns:
        return "No crash cause found; %d warning%s: %s." % (len(warns), "" if len(warns) == 1 else "s",
                                                            warns[0]["title"])
    return "Nothing wrong found."


def to_markdown(res):
    out = ["# Room migration report", "", "**Verdict:** %s" % res["verdict"], ""]
    fs = res["findings"]
    if fs:
        out += ["| # | Severity | Problem |", "|---|---|---|"]
        for i, f in enumerate(fs, 1):
            out.append("| %d | %s | %s |" % (i, f["severity"], f["title"].replace("|", "/")))
        out.append("")
        for i, f in enumerate(fs, 1):
            out += ["## %d. %s" % (i, f["title"]), ""]
            out += ["- %s" % x for x in f["explanation"]] + [""]
            if f["sql"]:
                out += ["SQL for the migration:", "", "```sql"] + [s + ";" for s in f["sql"]] + ["```", ""]
            if f["notes"]:
                out += ["Notes:", ""] + ["- %s" % n for n in f["notes"]] + [""]
    d = res.get("diff")
    if d:
        out += ["## Schema %d -> %d" % (d["from"], d["to"]), ""]
        if d["identical"]:
            out += ["The two schemas describe the same tables, indices and views.", ""]
        else:
            out += ["- %s" % c for c in d["changes"]] + [""]
            out += ["```kotlin", d["kotlin"], "```", ""]
            if d["notes"]:
                out += ["Notes:", ""] + ["- %s" % n for n in d["notes"]] + [""]
            if d["auto_migration_ok"]:
                out += ["Only additions: `@Database(..., autoMigrations = [AutoMigration(from = %d, to = %d)])` "
                        "does the same without hand-written SQL." % (d["from"], d["to"]), ""]
    if res.get("source"):
        s = res["source"]
        out += ["## Sources", "", "@Database %s version %s; migrations: %s; auto migrations: %s." % (
            s["db_class"] or "?", s["db_version"], ", ".join("%s (%d->%d)%s" % (
                m["name"], m["from"], m["to"], "" if m["name"] in s["added"] else " not added")
                for m in s["migrations"]) or "none",
            ", ".join("%d->%d" % (a, b) for a, b, _ in s["auto"]) or "none"), ""]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Explain Room migration crashes and write migration SQL.")
    ap.add_argument("inputs", nargs="*", help="crash log / logcat, or exported schema JSON files")
    ap.add_argument("--schemas", help="exported schema folder with 1.json, 2.json, ...")
    ap.add_argument("--from", dest="frm", type=int, help="schema version to migrate from")
    ap.add_argument("--to", type=int, help="schema version to migrate to")
    ap.add_argument("--source", help="app source folder to scan for @Database and Migration objects")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if not args.inputs and not args.schemas and not args.source:
        ap.print_usage()
        print("Give a crash log, exported schemas (--schemas DIR or two N.json files) or --source DIR.")
        return 2
    res = {"findings": [], "diff": None, "source": None}
    try:
        schemas = load_schema_dir(args.schemas) if args.schemas else None
        texts, schema_files = [], []
        for p in args.inputs:
            if os.path.isdir(p):
                schemas = load_schema_dir(p)
                continue
            try:
                with open(p, encoding="utf-8", errors="replace") as fh:
                    content = fh.read()
            except (IOError, OSError) as e:
                raise InputError("Cannot read %s: %s" % (p, e))
            if content.lstrip().startswith("{"):
                schema_files.append((p, load_schema(p)))
            else:
                texts.append((p, content))
        if len(schema_files) == 1 and schemas is None:
            raise InputError("One schema file is not enough to diff: pass two (3.json 4.json) or --schemas DIR.")
        if len(schema_files) >= 2:
            (pa, a), (pb, b) = schema_files[:2]
            res["diff"] = diff_schemas(a, b, a.get("version", 0), b.get("version", 0))
        elif schemas is not None and (args.frm is not None or args.to is not None or not texts):
            frm = args.frm if args.frm is not None else (sorted(schemas)[-2] if len(schemas) > 1 else None)
            to = args.to if args.to is not None else max(schemas)
            if frm is None:
                raise InputError("Only one schema version in the folder; nothing to diff.")
            for v in (frm, to):
                if v not in schemas:
                    raise InputError("No %d.json in the schema folder (have %s)." % (
                        v, ", ".join(str(x) for x in sorted(schemas))))
            res["diff"] = diff_schemas(schemas[frm], schemas[to], frm, to)
        for p, t in texts:
            found = analyse_crash(t, schemas)
            if not found and not res["diff"] and not args.source:
                raise InputError("%s has no Room migration error (looked for \"Migration didn't properly handle\", "
                                 "\"A migration from X to Y was required\", \"Room cannot verify the data "
                                 "integrity\" and SQLite errors)." % os.path.basename(p))
            res["findings"] += found
        if args.source:
            if not os.path.isdir(args.source):
                raise InputError("--source %s is not a folder." % args.source)
            src = scan_source(args.source)
            res["findings"] += analyse_source(src, schemas)
            res["source"] = src
    except InputError as e:
        print(str(e))
        return 2
    res["findings"].sort(key=lambda f: SEV[f["severity"]])
    res["verdict"] = verdict(res)
    if args.json:
        print(json.dumps(res, indent=2, default=list))
    else:
        print(to_markdown(res))
    if any(f["severity"] == "error" for f in res["findings"]):
        return 1
    if res["diff"] and not res["diff"]["identical"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
