import os
import subprocess
import sys
import unittest
import json

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "deadlocks.py")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import deadlocks as dl  # noqa: E402


def load(*names):
    out = []
    for n in names:
        with open(os.path.join(HERE, "fixtures", n), encoding="utf-8") as f:
            out.append((n, f.read()))
    return dl.analyze(out)


class InnoDBTest(unittest.TestCase):
    def test_rows_in_opposite_order_with_decoded_keys(self):
        r = load("mysql8_row_order.txt")
        self.assertEqual(r["deadlocks"], 1)
        g = r["groups"][0]
        self.assertEqual(g["pattern"], "row_order")
        ex = g["example"]
        self.assertEqual(ex["victim"], 2)
        t1, t2 = ex["transactions"]
        self.assertEqual(t1["holds"], ["X record lock on tokomaju.stock_levels, index PRIMARY (1001)"])
        self.assertEqual(t1["waits"], "X record lock on tokomaju.stock_levels, index PRIMARY (1002)")
        self.assertEqual(t2["waits"], "X record lock on tokomaju.stock_levels, index PRIMARY (1001)")
        self.assertEqual(t1["user"], "tokomaju_app")
        self.assertTrue(any("Sort the keys" in n for n in g["notes"]))

    def test_mysql57_gap_lock_insert_without_holds_of_trx1(self):
        g = load("mysql57_gap_insert.txt")["groups"][0]
        self.assertEqual(g["pattern"], "gap_insert")
        t1, t2 = g["example"]["transactions"]
        self.assertIsNone(t1["holds"])
        self.assertIn("insert-intention lock", t1["waits"])
        self.assertIn("'MBR-0050', 25", t2["holds"][0])
        self.assertTrue(any("5.7" in n for n in g["notes"]))

    def test_error_log_prefixes_grouping_and_multiline_sql(self):
        r = load("mysql8_error.log")
        self.assertEqual(r["deadlocks"], 3)
        self.assertEqual([(g["pattern"], g["count"]) for g in r["groups"]], [("sec_vs_pk", 2), ("dup_key", 1)])
        g = r["groups"][0]
        self.assertEqual(g["first_seen"], "2026-12-01 03:12:44")
        self.assertEqual(g["last_seen"], "2026-12-01 06:31:02")
        sql = g["example"]["transactions"][0]["sql"]
        self.assertTrue(sql.startswith("UPDATE orders") and "warehouse_id = 3" in sql)
        self.assertIn("index idx_status ('PAID', 15)", g["example"]["transactions"][1]["waits"])

    def test_shared_lock_upgrade_is_named(self):
        g = load("mysql8_fk_upgrade.txt")["groups"][0]
        self.assertEqual(g["pattern"], "s_upgrade")
        self.assertIn("S record lock", g["example"]["transactions"][0]["holds"][0])
        self.assertIn("(5521)", g["example"]["transactions"][0]["holds"][0])

    def test_insert_waiting_on_parent_row_is_a_foreign_key_wait(self):
        with open(os.path.join(HERE, "fixtures", "mysql8_row_order.txt"), encoding="utf-8") as f:
            text = f.read()
        text = text.replace("trx id 48213 lock_mode X locks rec but not gap waiting",
                            "trx id 48213 lock mode S locks rec but not gap waiting")
        text = text.replace("UPDATE stock_levels SET qty = qty - 2 WHERE product_id = 1002",
                            "INSERT INTO stock_moves (product_id, qty_milli) VALUES (1002, -2000)")
        g = dl.analyze([("x", text)])["groups"][0]
        self.assertEqual(g["pattern"], "fk_wait")

    def test_field_decoding(self):
        self.assertEqual(dl.decode_field(4, "80000002", ""), "2")
        self.assertEqual(dl.decode_field(8, "8000000000000005", ""), "5")
        self.assertEqual(dl.decode_field(4, "7fffffff", ""), "2147483647")
        self.assertEqual(dl.decode_field(8, "4d42522d30303530", "MBR-0050"), "'MBR-0050'")
        self.assertEqual(dl.decode_field(8, "0000000000000030", "       0"), "48")
        self.assertEqual(dl.decode_field(0, None, ""), "NULL")

    def test_normalize_sql_ignores_literals(self):
        a = dl.normalize_sql("UPDATE t SET a = 'x' WHERE id IN (1, 2, 3)")
        b = dl.normalize_sql("update t  set a = 'yy' where id in (7)")
        self.assertEqual(a, b)


class PostgresTest(unittest.TestCase):
    def test_same_statement_groups_and_fk(self):
        r = load("pg_server.log")
        self.assertEqual([(g["pattern"], g["count"]) for g in r["groups"]], [("pg_same_stmt", 2), ("pg_fk", 1)])
        fk = r["groups"][1]["example"]
        self.assertEqual(fk["victim_pid"], 48390)
        self.assertIn("FOR KEY SHARE", fk["context"])
        self.assertTrue(fk["queries"]["48388"].endswith("FOR UPDATE"))

    def test_migration_relation_locks(self):
        g = load("pg_migration.log")["groups"][0]
        self.assertEqual(g["pattern"], "pg_ddl")
        self.assertTrue(any("16498::regclass" in n for n in g["notes"]))

    def test_jdbc_exception_text_without_queries(self):
        text = ("org.postgresql.util.PSQLException: ERROR: deadlock detected\n"
                "  Detail: Process 812 waits for ShareLock on transaction 5531; blocked by process 815.\n"
                "Process 815 waits for ShareLock on transaction 5529; blocked by process 812.\n"
                "  Hint: See server log for query details.\n"
                "  Where: while updating tuple (0,14) in relation \"accounts\"\n"
                "\tat org.postgresql.core.v3.QueryExecutorImpl.receiveErrorResponse(QueryExecutorImpl.java:2713)\n")
        r = dl.analyze([("app.log", text)])
        self.assertEqual(r["deadlocks"], 1)
        g = r["groups"][0]
        self.assertEqual(g["pattern"], "pg_row_order")
        self.assertEqual(g["example"]["victim_pid"], 812)
        self.assertTrue(any("log_error_verbosity" in n for n in g["notes"]))
        self.assertTrue(any('"accounts"' in n for n in g["notes"]))


class CliTest(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT] + list(args), capture_output=True, text=True)

    def test_exit_codes_and_json(self):
        p = self.run_cli(os.path.join(HERE, "fixtures", "mysql8_row_order.txt"), "--json")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(json.loads(p.stdout)["deadlocks"], 1)
        p = self.run_cli(os.path.join(HERE, "fixtures", "not_a_deadlock.log"))
        self.assertEqual(p.returncode, 2)
        self.assertIn("No deadlock found", p.stdout)

    def test_markdown_mixed_engines(self):
        p = self.run_cli(os.path.join(HERE, "fixtures", "mysql8_error.log"), os.path.join(HERE, "fixtures", "pg_migration.log"))
        self.assertIn("4 deadlocks, 3 patterns.", p.stdout)
        self.assertIn("## 1. Secondary index and primary key locked in opposite order (MySQL/InnoDB, 2×)", p.stdout)


if __name__ == "__main__":
    unittest.main()
