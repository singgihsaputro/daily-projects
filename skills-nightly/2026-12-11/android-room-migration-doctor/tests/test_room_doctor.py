import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "room_doctor.py")
FIX = os.path.join(HERE, "fixtures")
SCHEMAS = os.path.join(FIX, "schemas", "com.tokosinar.kasir.data.KasirDatabase")
SRC = os.path.join(FIX, "src")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import room_doctor  # noqa: E402


def run(*args):
    argv = [os.path.join(FIX, a) if os.path.exists(os.path.join(FIX, a)) else a for a in args]
    p = subprocess.run([sys.executable, SCRIPT] + argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True)
    return p.returncode, p.stdout


def report(*args):
    code, out = run(*(list(args) + ["--json"]))
    return code, json.loads(out)


def kinds(res):
    return [f["kind"] for f in res["findings"]]


class CrashTests(unittest.TestCase):
    def test_old_format_logcat_not_null_mismatch(self):
        code, res = report("crash_old_format.txt", "--schemas", SCHEMAS)
        self.assertEqual(code, 1)
        f = res["findings"][0]
        self.assertEqual(f["kind"], "schema_mismatch")
        self.assertEqual(f["table"], "products")
        self.assertEqual([d["what"] for d in f["differences"]], ["not_null"])
        self.assertEqual(f["differences"][0]["column"], "discount_percent")
        sql = "\n".join(f["sql"])
        self.assertIn("COALESCE(`discount_percent`, 0)", sql)
        # exact createSql from the schema version whose columns match the crash (3.json, not 4.json)
        self.assertIn("`id` INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL", sql)
        self.assertNotIn("category", sql)
        self.assertIn("CREATE UNIQUE INDEX IF NOT EXISTS `index_products_barcode`", sql)
        self.assertTrue(any("rolled back" in n for n in f["notes"]))

    def test_quoted_default_is_not_reported(self):
        # unit has defaultValue ''pcs'' in both Expected and Found: no difference
        code, res = report("crash_old_format.txt")
        whats = [(d["what"], d.get("column")) for d in res["findings"][0]["differences"]]
        self.assertNotIn(("default", "unit"), whats)

    def test_new_format_rename_detected(self):
        code, res = report("crash_new_format.txt")
        self.assertEqual(code, 1)
        f = res["findings"][0]
        self.assertEqual(f["table"], "customers")
        self.assertIn("renamed", f["explanation"][0])
        self.assertIn("SELECT `id`, `name`, `phone`, `loyalty_points` FROM `customers`", "\n".join(f["sql"]))
        self.assertIn("ALTER TABLE `_new_customers` RENAME TO `customers`", f["sql"])
        self.assertTrue(any("RENAME COLUMN `phone` TO `phone_number`" in n for n in f["notes"]))

    def test_missing_table_uses_exact_create_sql(self):
        code, res = report("crash_missing_table.txt", "--schemas", SCHEMAS)
        f = res["findings"][0]
        self.assertIn("does not exist", f["explanation"][0])
        self.assertTrue(f["sql"][0].startswith("CREATE TABLE IF NOT EXISTS `sales` (`id` INTEGER PRIMARY KEY "
                                               "AUTOINCREMENT"))
        self.assertIn("ON DELETE SET NULL", f["sql"][0])
        self.assertEqual(f["sql"][1], "CREATE INDEX IF NOT EXISTS `index_sales_customer_id` ON `sales` "
                                      "(`customer_id`)")

    def test_missing_migration_with_source_scan(self):
        code, res = report("crash_missing_migration.txt", "--schemas", SCHEMAS, "--source", SRC)
        self.assertEqual(code, 1)
        k = kinds(res)
        self.assertIn("missing_migration", k)
        self.assertIn("migration_not_added", k)
        self.assertIn("no_path", k)
        na = [f for f in res["findings"] if f["kind"] == "migration_not_added"][0]
        self.assertIn("MIGRATION_3_4", na["title"])
        self.assertIn(".addMigrations(MIGRATION_2_3, MIGRATION_3_4)", na["notes"][0])
        np = [f for f in res["findings"] if f["kind"] == "no_path"][0]
        self.assertIn("3->4", np["notes"][0])

    def test_source_scan_clean_when_registered(self):
        tmp = tempfile.mkdtemp()
        try:
            dst = os.path.join(tmp, "src")
            shutil.copytree(SRC, dst)
            mod = os.path.join(dst, "main", "java", "com", "tokosinar", "kasir", "data", "DatabaseModule.kt")
            with open(mod) as fh:
                text = fh.read()
            with open(mod, "w") as fh:
                fh.write(text.replace(".addMigrations(MIGRATION_2_3)", ".addMigrations(MIGRATION_2_3, MIGRATION_3_4)"))
            code, res = report("--schemas", SCHEMAS, "--source", dst, "--from", "4", "--to", "4")
            self.assertEqual([f for f in res["findings"] if f["severity"] == "error"], [])
            self.assertEqual(code, 0)
        finally:
            shutil.rmtree(tmp)

    def test_identity_hash_and_duplicate_column(self):
        code, res = report("crash_identity_hash.txt")
        self.assertEqual(kinds(res), ["identity_hash"])
        self.assertIn("e4a1b7c2d9f04e6b8a3c5d7f9e1b2c4d", res["findings"][0]["explanation"][0])
        code, res = report("crash_duplicate_column.txt")
        self.assertEqual(kinds(res), ["duplicate_column"])
        self.assertIn("discount_percent", res["findings"][0]["title"])


class DiffTests(unittest.TestCase):
    def test_diff_3_to_4(self):
        code, res = report("--schemas", SCHEMAS, "--from", "3", "--to", "4")
        self.assertEqual(code, 1)
        d = res["diff"]
        self.assertFalse(d["auto_migration_ok"])
        self.assertIn("ALTER TABLE `products` ADD COLUMN `category` TEXT", d["sql"])
        self.assertIn("ALTER TABLE `sales` ADD COLUMN `payment_method` TEXT NOT NULL DEFAULT 'tunai'", d["sql"])
        self.assertIn("DROP TABLE IF EXISTS `temp_cart`", d["sql"])
        self.assertIn("val MIGRATION_3_4 = object : Migration(3, 4) {", d["kotlin"])
        self.assertTrue(any("renamed to phone_number" in c for c in d["changes"]))

    def test_diff_1_to_2_is_auto_migration(self):
        code, res = report(os.path.join(SCHEMAS, "1.json"), os.path.join(SCHEMAS, "2.json"))
        d = res["diff"]
        self.assertTrue(d["auto_migration_ok"])
        self.assertIn("ALTER TABLE `products` ADD COLUMN `unit` TEXT NOT NULL DEFAULT 'pcs'", d["sql"])
        self.assertIn("CREATE UNIQUE INDEX IF NOT EXISTS `index_products_barcode` ON `products` (`barcode`)", d["sql"])

    def test_not_null_without_default_blocks_auto_migration(self):
        code, res = report(os.path.join(SCHEMAS, "2.json"), os.path.join(SCHEMAS, "3.json"))
        d = res["diff"]
        self.assertFalse(d["auto_migration_ok"])
        self.assertIn("ALTER TABLE `products` ADD COLUMN `discount_percent` INTEGER NOT NULL DEFAULT 0", d["sql"])

    def test_identical_schemas_exit_zero(self):
        code, out = run(os.path.join(SCHEMAS, "4.json"), os.path.join(SCHEMAS, "4.json"))
        self.assertEqual(code, 0)
        self.assertIn("describe the same database", out)


class InputTests(unittest.TestCase):
    def test_not_room_crash_exit_2(self):
        code, out = run("not_room.txt")
        self.assertEqual(code, 2)
        self.assertIn("has no Room migration error", out)
        self.assertNotIn("Traceback", out)

    def test_bad_schema_json_exit_2(self):
        tmp = tempfile.mkdtemp()
        try:
            p = os.path.join(tmp, "3.json")
            with open(p, "w") as fh:
                fh.write('{"formatVersion": 1, "something": []}')
            code, out = run(p, os.path.join(SCHEMAS, "4.json"))
            self.assertEqual(code, 2)
            self.assertIn("not an exported Room schema", out)
        finally:
            shutil.rmtree(tmp)

    def test_affinity_rules_match_room(self):
        self.assertEqual(room_doctor.affinity_of("INT"), "INTEGER")
        self.assertEqual(room_doctor.affinity_of("VARCHAR(20)"), "TEXT")
        self.assertEqual(room_doctor.affinity_of("DOUBLE"), "REAL")
        self.assertEqual(room_doctor.affinity_of("BOOLEAN"), "UNDEFINED")
        self.assertEqual(room_doctor.norm_default("(0)"), "0")
        self.assertIsNone(room_doctor.norm_default("undefined"))


if __name__ == "__main__":
    unittest.main()
