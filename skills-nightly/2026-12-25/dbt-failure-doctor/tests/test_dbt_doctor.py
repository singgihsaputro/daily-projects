"""Fixtures are real output of dbt 1.12 and 1.5 on Postgres 16 and DuckDB, for a made-up bakery project (rotimanis).

manifest.json is cut down to the fields the script reads. MESSAGES holds error texts of warehouses that need an account.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")
SCRIPT = os.path.join(HERE, "..", "scripts", "dbt_doctor.py")


def run(*args, **kw):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    p = subprocess.run([sys.executable, SCRIPT] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, **kw)
    return p.returncode, p.stdout.decode("utf-8"), p.stderr.decode("utf-8")


def fx(*parts):
    return os.path.join(FIX, *parts)


def causes(name, *opts):
    code, out, err = run(fx(name), "--json", *opts)
    assert not err, err
    return code, json.loads(out)


# adapter, message, words expected in the title
MESSAGES = [
    ("snowflake", "000904 (42000): SQL compilation error: error line 3 at position 4\ninvalid identifier 'O.ORDERED_DATE'", "Column `ORDERED_DATE` does not exist"),
    ("snowflake", "002003 (02000): SQL compilation error:\nObject 'ANALYTICS.PROD.ORDERS' does not exist or not authorized.", "Table `ANALYTICS.PROD.ORDERS` does not exist"),
    ("snowflake", "100090 (42P18): Duplicate row detected during DML action", "more than once"),
    ("snowflake", "100038 (22018): Numeric value 'n/a' is not recognized", "\"n/a\" cannot be cast to numeric"),
    ("snowflake", "250001 (08001): Failed to connect to DB. Incorrect username or password was specified.", "rejected the login"),
    ("bigquery", "Unrecognized name: ordered_date; Did you mean order_date? at [12:5]", "Column `ordered_date` does not exist"),
    ("bigquery", "Not found: Table toko-roti:analytics.orders was not found in location US", "Table `toko-roti:analytics.orders` does not exist"),
    ("bigquery", "UPDATE/MERGE must match at most one source row for each target row", "more than once"),
    ("bigquery", "Syntax error: Unexpected keyword FROM at [14:1]", "SQL syntax error"),
    ("bigquery", "Resources exceeded during query execution: The query could not be executed in the allotted memory.", "memory or disk"),
    ("databricks", "[UNRESOLVED_COLUMN.WITH_SUGGESTION] A column, variable, or function parameter with name `o`.`ordered_date` cannot be resolved. "
                   "Did you mean one of the following? [`o`.`order_date`].", "Column `ordered_date` does not exist"),
    ("databricks", "[TABLE_OR_VIEW_NOT_FOUND] The table or view `analytics`.`orders` cannot be found.", "Table `analytics.orders` does not exist"),
    ("databricks", "[DELTA_MULTIPLE_SOURCE_ROW_MATCHING_TARGET_ROW_IN_MERGE] Cannot perform Merge as multiple source rows matched and attempted to modify "
                   "the same target row", "more than once"),
    ("redshift", "Found multiple matches to update the same tuple", "more than once"),
    ("redshift", "column \"ordered_date\" does not exist in o", "Column `ordered_date` does not exist"),
    ("postgres", "cannot drop view analytics.stg_orders because other objects depend on it", "Other views depend"),
    ("postgres", "relation \"dim_customers\" already exists", "Two runs built the same table"),
    ("duckdb", "IO Error: Could not set lock on file \"/data/warung.duckdb\": Conflicting lock is held in python (PID 4121)", "has the DuckDB file open"),
]


class RealRuns(unittest.TestCase):
    def test_missing_column_points_to_the_source_line(self):
        for name in ("run-new-pg", "run-old-pg"):
            code, data = causes(name)
            self.assertEqual(code, 1)
            c = data["causes"][0]
            self.assertEqual(c["title"], "Column `ordered_date` does not exist in `stg_orders`")
            self.assertEqual(c["where"], "models/marts/dim_customers.sql:5")
            self.assertIn("order_date", c["fix"][0])
            self.assertEqual(c["blocks"], ["rpt_loyal"])

    def test_build_stopped_by_tests(self):
        code, out, _ = run(fx("build-new-pg"))
        self.assertEqual(code, 1)
        self.assertIn("3 failed tests from 3 causes, 5 models skipped", out)
        self.assertIn("1 value of `order_id` appears more than once in `stg_orders`", out)
        self.assertIn("has a `customer_id` that does not exist in `stg_customers`", out)
        self.assertIn("dbt show -s unique_stg_orders_order_id", out)
        self.assertIn("all wait for 1, 2 and 3", out)
        self.assertIn("`owner_dashboard`", out)

    def test_no_dbt_retry_after_a_failed_test(self):
        _, data = causes("build-new-pg")
        text = "\n".join(data["after_fix"])
        self.assertIn("dbt build -s stg_orders+ --target pg", text)
        self.assertIn("Do not use `dbt retry`", text)
        _, data = causes("run-new-pg")
        self.assertIn("`dbt retry` is enough when", "\n".join(data["after_fix"]))
        _, data = causes("run-old-pg")
        self.assertNotIn("dbt retry", "\n".join(data["after_fix"]))

    def test_new_column_in_an_incremental_filter(self):
        for name, line in (("addcol-new-pg", 7), ("addcol-new-duck", 7), ("inc-new-pg", 4)):
            code, data = causes(name)
            c = data["causes"][0]
            self.assertEqual(c["title"], "The existing incremental table has no column `order_date`", name)
            self.assertEqual(c["where"], "models/marts/inc_orders.sql:%d" % line)
            self.assertIn("--full-refresh", " ".join(c["fix"]))
        self.assertIn("misleading", causes("inc-new-pg")[1]["causes"][0]["why"])

    def test_parent_not_rebuilt(self):
        _, data = causes("stale-new-pg")
        self.assertIn("`stg_customers` in the warehouse is older than its code", data["causes"][0]["title"])
        self.assertIn("dbt run -s stg_customers dim_customers", data["causes"][0]["fix"][0])

    def test_parent_never_built(self):
        _, data = causes("contract-new-duck")
        self.assertEqual(data["causes"][0]["title"], "`raw_customers` has not been built in this target")
        self.assertIn("dbt seed -s raw_customers", data["causes"][0]["fix"][0])
        self.assertIn("dbt build -s raw_customers+", data["after_fix"][0])  # `dbt run` would not load a seed

    def test_duplicate_merge_key(self):
        _, data = causes("merge-new-pg")
        self.assertIn("same `order_id` more than once", data["causes"][0]["title"])

    def test_cast_and_loop_line(self):
        for name in ("cast-new-pg", "cast-new-duck"):
            _, data = causes(name)
            self.assertIn("\"n/a\" cannot be cast", data["causes"][0]["title"])
            self.assertEqual(data["causes"][0]["where"], "models/marts/fct_sales.sql:13")

    def test_seed_contract_unit_test_and_hidden_ref(self):
        _, data = causes("seederr-new-duck")
        self.assertEqual(data["causes"][0]["where"], "seeds/raw_orders.csv:6")
        _, data = causes("contract-new-pg")
        self.assertEqual(len(data["causes"][0]["fix"]), 4)
        _, data = causes("unit-new-pg")
        self.assertIn("Unit test `refunded_is_not_paid`", data["causes"][0]["title"])
        _, data = causes("execref-new-pg")
        self.assertIn("hidden inside an `if`", data["causes"][0]["title"])
        _, data = causes("slow-new-pg")
        self.assertIn("longer than the time limit", data["causes"][0]["title"])

    def test_same_missing_grant_is_one_cause(self):
        _, data = causes("grant-new-pg")
        self.assertEqual(sorted(len(c["nodes"]) for c in data["causes"]), [1, 2])

    def test_sql_errors(self):
        for name, number in (("sql-new-pg", 6), ("sql-new-duck", 5)):
            _, data = causes(name)
            self.assertEqual(len(data["causes"]), number)
            self.assertFalse([c for c in data["causes"] if "does not know" in c["title"]])

    def test_nothing_failed(self):
        for name in ("ok-new-pg", "ok-old-pg"):
            code, out, _ = run(fx(name))
            self.assertEqual(code, 0)
            self.assertIn("nothing failed", out)
        code, out, _ = run(fx("warn-new-pg"))
        self.assertEqual(code, 0)
        self.assertIn("| `unique_stg_orders_order_id` |", out)

    def test_empty_selection_is_a_problem(self):
        for path in (fx("none-new-pg"), fx("none-new-pg", "run.log")):
            code, out, _ = run(path)
            self.assertEqual(code, 1)
            self.assertIn("ran nothing", out)
            self.assertIn("stg_payments", out)

    def test_old_run_results_are_ignored(self):
        code, out, _ = run(fx("later-new-pg"))
        self.assertEqual(code, 1)
        self.assertIn("run_results.json is from an earlier run and was ignored", out)
        self.assertIn("No model, seed or snapshot is named `stg_customer`", out)
        self.assertNotIn("ordered_date", out)


class Logs(unittest.TestCase):
    def test_log_and_artifacts_agree(self):
        for name in ("run-new-pg", "run-old-pg", "build-new-pg", "unit-new-pg", "sql-new-pg"):
            _, a = causes(name)
            _, out, _ = run(fx(name, "run.log"), "--json", "--project", fx(name))
            b = json.loads(out)
            self.assertEqual(sorted(c["title"] for c in a["causes"]), sorted(c["title"] for c in b["causes"]))
            self.assertEqual(sorted(c["where"] for c in a["causes"]), sorted(c["where"] for c in b["causes"]))
            self.assertEqual({n for n in a["skipped"]}, {n for n in b["skipped"]})

    def test_fatal_errors(self):
        want = {"conn-new-pg": "refused the connection", "pw-new-pg": "rejected the login", "host-new-pg": "host name was not found",
                "db-new-pg": "`nodb` does not exist", "perm-new-pg": "no right on database `postgres`", "deps-new-pg": "packages are not installed",
                "cycle-old-pg": "in a circle", "jinja-new-pg": "Jinja code is not complete", "envv-new-pg": "`OUTLET_REGION` is not set",
                "prof-new-pg": "`rotimanis` is not in profiles.yml", "exec-new-pg": "still reading the project", "dup-new-pg": "Two files have the name"}
        for name, words in want.items():
            code, out, _ = run(fx("logs", name + ".log"))
            self.assertEqual(code, 1, name)
            self.assertIn("stopped before it built anything", out)
            self.assertIn(words, out)

    def test_json_log(self):
        code, out, _ = run(fx("logs", "run-json-new-pg.log"))
        self.assertEqual(code, 1)
        self.assertIn("Column `ordered_date` does not exist", out)

    def test_closest_ref_from_files(self):
        _, out, _ = run(fx("ref-new-pg", "run.log"), "--project", fx("ref-new-pg"))
        self.assertIn("Change it to `{{ ref('stg_orders') }}`", out)
        self.assertIn("models/marts/fct_sales.sql:5", out)
        _, out, _ = run(fx("yaml-new-pg", "run.log"), "--project", fx("yaml-new-pg"))
        self.assertIn("`models/staging/schema.yml:7`", out)

    def test_freshness(self):
        _, out, _ = run(fx("logs", "fresh-new-pg.log"))
        self.assertIn("Source `pos.raw_orders` is stale", out)
        self.assertIn("Source table `fresh_new.raw_shifts` is missing", out)

    def test_ci_timestamps_and_cut_log(self):
        with open(fx("run-new-pg", "run.log"), encoding="utf-8") as fh:
            text = fh.read()
        ci = "".join("2026-12-24T19:26:00.1234567Z " + l + "\n" for l in text.splitlines())
        code, out, _ = run("-", input=ci.encode("utf-8"))
        self.assertEqual(code, 1)
        self.assertIn("Column `ordered_date` does not exist", out)
        code, out, _ = run("-", input=text[:text.index("Finished running")].encode("utf-8"))
        self.assertEqual(code, 1)
        self.assertIn("stops before dbt's summary", out)


class Inputs(unittest.TestCase):
    def test_other_warehouses(self):
        for adapter, message, words in MESSAGES:
            with tempfile.TemporaryDirectory() as tmp:
                node = {"name": "fct", "resource_type": "model", "original_file_path": "models/fct.sql", "raw_code": "select ordered_date\nfrom x",
                        "config": {"materialized": "incremental", "unique_key": "id"}}
                res = {"metadata": {"dbt_schema_version": "https://schemas.getdbt.com/dbt/run-results/v6.json", "dbt_version": "1.10.0"},
                       "args": {"which": "run"}, "results": [{"unique_id": "model.t.fct", "status": "error", "message":
                                                            "Database Error in model fct (models/fct.sql)\n  " + message.replace("\n", "\n  ")}]}
                for fname, data in (("run_results.json", res), ("manifest.json", {"metadata": {"adapter_type": adapter}, "nodes": {"model.t.fct": node}})):
                    with open(os.path.join(tmp, fname), "w") as fh:
                        json.dump(data, fh)
                code, out, err = run(tmp, "--json")
                self.assertEqual((code, err), (1, ""))
                self.assertIn(words, json.loads(out)["causes"][0]["title"])

    def test_bad_input_has_a_clear_message(self):
        cases = [(["-"], b"hello world\n", "No dbt output found"), (["-"], b"dbt-fusion 2.0.19\nerror: dbt0227: no column\n", "dbt v2"),
                 (["/no/such/file"], b"", "Cannot read"), ([fx("ref-new-pg")], b"", "No run_results.json")]
        for args, data, words in cases:
            code, out, err = run(*args, input=data)
            self.assertEqual((code, out), (2, ""))
            self.assertIn(words, err)
            self.assertNotIn("Traceback", err)

    def test_secrets_are_masked(self):
        log = "Running with dbt=1.9.0\nEncountered an error:\nDatabase Error\n  could not connect to server postgres://toko:rahasia99@db/x\n"
        _, out, _ = run("-", input=log.encode())
        self.assertNotIn("rahasia99", out)


if __name__ == "__main__":
    unittest.main()
