import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import pg_conn_doctor as doc  # noqa: E402

FIX = os.path.join(HERE, "fixtures")


def fx(*parts):
    return os.path.join(FIX, *parts)


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = doc.main(args)
    return code, out.getvalue(), err.getvalue()


def run_json(args):
    code, out, err = run(args + ["--json"])
    return code, json.loads(out)


def ids(res):
    return [e["id"] for e in res["errors"]], [f["id"] for f in res["findings"]]


class TempDir(object):
    def __enter__(self):
        self.path = tempfile.mkdtemp()
        return self

    def write(self, name, text):
        p = os.path.join(self.path, name)
        with open(p, "w") as fh:
            fh.write(text)
        return p

    def __exit__(self, *a):
        shutil.rmtree(self.path)


class HbaSetTest(unittest.TestCase):
    def setUp(self):
        self.code, self.res = run_json([fx("hba", "pg_hba.conf"), fx("hba", "postgresql.log"),
                                        fx("hba", "postgresql.conf")])
        self.errors, self.finds = ids(self.res)

    def test_causes_from_server_log(self):
        self.assertEqual(self.code, 1)
        by = dict((e["id"], e) for e in self.res["errors"])
        self.assertEqual(by["hba-no-entry"]["count"], 4)
        # The DETAIL line turns the two password failures into the SCRAM-secret cause.
        self.assertEqual(by["auth-scram-secret"]["count"], 2)
        self.assertNotIn("auth-password", by)
        self.assertEqual(list(by["db-missing"]["databases"]), ["sinarjaya_prod"])
        self.assertIn("auth-peer", by)
        self.assertTrue(any("line 19" in d for d in by["auth-scram-secret"]["details"]))

    def test_hba_simulation_and_findings(self):
        rows = dict((r["connection"].split(",")[0], r) for r in self.res["hba_check"])
        self.assertEqual(rows["TCP from 172.18.0.5"]["verdict"], "refused: no line matches")
        self.assertEqual(rows["TCP from ::1"]["verdict"], "refused: no line matches")
        self.assertEqual(rows["TCP from 10.20.0.31"]["first_match"], 19)
        self.assertNotIn("note", rows["TCP from 10.20.0.31"])  # agrees with the server's own report
        for fid in ("hba-docker", "hba-ipv6-localhost", "password-encryption-md5"):
            self.assertIn(fid, self.finds)
        docker = [f for f in self.res["findings"] if f["id"] == "hba-docker"][0]
        self.assertIn("172.18.0.0/16", docker["fixes"][0])

    def test_server_line_differs_from_given_file(self):
        with open(fx("hba", "postgresql.log")) as fh:
            log = fh.read().replace("line 19:", "line 40:")
        with TempDir() as t:
            p = t.write("postgresql.log", log)
            code, res = run_json([fx("hba", "pg_hba.conf"), p])
        row = [r for r in res["hba_check"] if r["connection"].startswith("TCP from 10.20.0.31")][0]
        self.assertIn("server reported line 40", row["note"])


class EvaluateTest(unittest.TestCase):
    def hba(self, text):
        return doc.parse_hba(text)[0]

    def test_ipv4_line_never_matches_ipv6_and_netmask_form(self):
        hba = self.hba("host all all 127.0.0.1/32 scram-sha-256\nhost shop app 10.1.0.0 255.255.0.0 md5\n")
        line, _ = doc.evaluate(hba, doc.Attempt("host", "app", "shop", "::1", False))
        self.assertIsNone(line)
        line, _ = doc.evaluate(hba, doc.Attempt("host", "app", "shop", "10.1.200.9", False))
        self.assertEqual((line.num, line.method), (2, "md5"))
        line, _ = doc.evaluate(hba, doc.Attempt("host", "app", "shop", "::ffff:127.0.0.1", False))
        self.assertEqual(line.num, 1)

    def test_replication_keyword_and_all(self):
        hba = self.hba("host all all 10.0.0.0/8 scram-sha-256\nhost replication rep 10.0.0.5/32 scram-sha-256\n")
        line, _ = doc.evaluate(hba, doc.Attempt("host", "rep", "replication", "10.0.0.5", None, True))
        self.assertEqual(line.num, 2)
        line, _ = doc.evaluate(hba, doc.Attempt("host", "rep", "replication", "10.0.0.6", None, True))
        self.assertIsNone(line)

    def test_ssl_types_and_group_membership(self):
        hba = self.hba("hostssl shop app 0.0.0.0/0 scram-sha-256\nhost shop +kasir 10.0.0.0/8 md5\n")
        line, maybes = doc.evaluate(hba, doc.Attempt("host", "budi", "shop", "10.0.0.9", False))
        self.assertIsNone(line)
        self.assertEqual([m.num for m in maybes], [2])
        line, _ = doc.evaluate(hba, doc.Attempt("host", "app", "shop", "10.0.0.9", True))
        self.assertEqual(line.num, 1)
        with TempDir() as t:
            p = t.write("pg_hba.conf", "hostssl shop app 10.0.0.0/8 scram-sha-256\n")
            code, res = run_json([p, "--attempt", "host=10.0.0.9 user=app db=shop ssl=off"])
        self.assertEqual(code, 1)
        self.assertIn("hba-ssl-only", ids(res)[1])


class RejectAndTrustTest(unittest.TestCase):
    def test_reject_line_hides_later_lines(self):
        code, res = run_json([fx("reject", "pg_hba.conf"), "--attempt",
                              "host=10.20.0.21 user=app_kasir db=sinarjaya ssl=off"])
        self.assertEqual(code, 1)
        self.assertEqual(res["hba_check"][0]["verdict"], "refused by reject line 5")
        shadow = [f for f in res["findings"] if f["id"] == "hba-shadowed"][0]
        self.assertIn("Lines 7, 8", shadow["explanation"])

    def test_trust_from_anywhere_is_an_error(self):
        with TempDir() as t:
            p = t.write("pg_hba.conf", "local all postgres peer\nhost all all 0.0.0.0/0 trust\n")
            code, res = run_json([p])
        self.assertEqual(code, 1)
        self.assertIn("hba-trust-open", ids(res)[1])


class PoolTest(unittest.TestCase):
    def test_pool_exhaustion_and_activity(self):
        code, res = run_json([fx("pool", "kasir-api.log"), fx("pool", "pg_stat_activity.csv"),
                              fx("pool", "postgresql.conf")])
        errors, finds = ids(res)
        self.assertEqual(code, 1)
        self.assertEqual(errors[:2], ["pool-exhausted", "too-many-clients"])
        pool = [e for e in res["errors"] if e["id"] == "pool-exhausted"][0]
        self.assertIn("pool of 20, all in use", pool["details"])
        a = res["activity"]
        self.assertEqual((a["connections"], a["usable_slots"]), (94, 97))
        self.assertEqual(a["by_state"]["idle in transaction"], 3)
        for fid in ("near-max", "idle-pools", "idle-in-tx-open"):
            self.assertIn(fid, finds)
        self.assertEqual(a["idle_in_transaction"][0]["age"], "2h 6m")

    def test_psql_table_format(self):
        table = (" pid  | usename  | application_name | client_addr |        state        | xact_age\n"
                 "------+----------+------------------+-------------+---------------------+----------\n"
                 " 4101 | app      | web              | 10.0.0.4    | idle in transaction | 00:42:10\n"
                 " 4102 | app      | web              | 10.0.0.4    | active              | 00:00:01\n"
                 "(2 rows)\n")
        with TempDir() as t:
            p = t.write("activity.txt", table)
            code, res = run_json([p, "--max-connections", "100"])
        self.assertEqual(res["activity"]["connections"], 2)
        self.assertIn("idle-in-tx-open", ids(res)[1])
        self.assertEqual(res["activity"]["idle_in_transaction"][0]["age"], "42m 10s")


class BouncerTest(unittest.TestCase):
    def test_pgbouncer_log_and_ini(self):
        code, res = run_json([fx("pgbouncer", "pgbouncer.ini"), fx("pgbouncer", "pgbouncer.log"),
                              fx("pgbouncer", "kasir-api.log"), "--max-connections", "100"])
        errors, finds = ids(res)
        self.assertEqual(code, 1)
        for cid in ("pgbouncer-max-client", "pgbouncer-wait", "pgbouncer-server-login", "pgbouncer-prepared"):
            self.assertIn(cid, errors)
        # PgBouncer's own login failure is not counted as a client password failure.
        self.assertNotIn("auth-password", errors)
        self.assertIn("bouncer-prepared-config", finds)
        self.assertIn("bouncer-pool-size", finds)
        maxc = [e for e in res["errors"] if e["id"] == "pgbouncer-max-client"][0]
        self.assertIn("max_client_conn = 200", maxc["details"])


class ClientAndExposureTest(unittest.TestCase):
    def test_refused_because_listen_localhost(self):
        code, res = run_json([fx("client", "errors.txt"), fx("client", "postgresql.conf")])
        errors, finds = ids(res)
        self.assertEqual(code, 1)
        self.assertIn("refused", errors)
        self.assertIn("client-old-scram", errors)
        listen = [f for f in res["findings"] if f["id"] == "listen-localhost"][0]
        self.assertEqual(listen["severity"], "error")
        self.assertIn("db-utama.sinarjaya.lan (10.20.0.5) port 5432", listen["explanation"])

    def test_show_all_output_and_port_mismatch(self):
        show = (" listen_addresses | * | Sets the host name or IP address(es) to listen to.\n"
                " port             | 5433 | Sets the TCP port the server listens on.\n"
                " max_connections  | 100 | Sets the maximum number of concurrent connections.\n")
        with TempDir() as t:
            c = t.write("show_all.txt", show)
            e = t.write("err.txt", 'psql: error: connection to server at "10.20.0.5", port 5432 failed: '
                                   'Connection refused\n')
            code, res = run_json([c, e])
        self.assertIn("port-mismatch", ids(res)[1])
        self.assertNotIn("listen-localhost", ids(res)[1])

    def test_driver_messages(self):
        text = ("django.db.utils.OperationalError: connection to server at \"db\" (172.18.0.2), port 5432 failed: "
                "FATAL:  password authentication failed for user \"toko\"\n"
                "Error: P1001: Can't reach database server at `db-utama`:`5432`\n"
                "sqlalchemy.exc.TimeoutError: QueuePool limit of size 5 overflow 10 reached, connection timed out, "
                "timeout 30.00\n"
                "psql: error: connection to server on socket \"/var/run/postgresql/.s.PGSQL.5432\" failed: No such "
                "file or directory\n"
                "FATAL:  permission denied for database \"gudang\"\n"
                "psql: error: could not translate host name \"db-utma\" to address: Name or service not known\n")
        with TempDir() as t:
            p = t.write("client.txt", text)
            code, res = run_json([p])
        errors = ids(res)[0]
        for cid in ("auth-password", "unreachable", "pool-exhausted", "socket-missing", "no-connect-privilege",
                    "dns"):
            self.assertIn(cid, errors)
        self.assertNotIn("timeout", errors)  # the QueuePool line is a pool problem, not a network timeout

    def test_password_guessing_from_internet(self):
        code, res = run_json([fx("exposed", "postgresql.log")])
        errors, finds = ids(res)
        self.assertEqual(code, 1)
        self.assertIn("exposed", finds)
        by = dict((e["id"], e) for e in res["errors"])
        self.assertEqual(by["auth-password"]["count"], 5)
        self.assertEqual(by["role-missing"]["count"], 3)
        self.assertEqual(sorted(by["role-missing"]["users"]), ["admin", "root"])


class CleanAndBadInputTest(unittest.TestCase):
    def test_clean_set_exits_zero(self):
        code, out, err = run([fx("clean", "pg_hba.conf"), fx("clean", "postgresql.conf"), fx("clean", "postgresql.log")])
        self.assertEqual(code, 0, out)
        self.assertIn("No connection problem found", out)

    def test_unrecognised_file_exits_two(self):
        code, out, err = run([fx("not-postgres.txt")])
        self.assertEqual(code, 2)
        self.assertIn("not recognised", err)
        self.assertEqual(out, "")

    def test_bad_attempt_spec_exits_two(self):
        code, out, err = run([fx("clean", "pg_hba.conf"), "--attempt", "db=shop"])
        self.assertEqual(code, 2)
        self.assertIn("--attempt needs", err)

    def test_markdown_sections(self):
        code, out, err = run([fx("hba", "pg_hba.conf"), fx("hba", "postgresql.log")])
        for heading in ("**Verdict:**", "## Errors by cause", "## pg_hba.conf check", "## Causes and fixes"):
            self.assertIn(heading, out)


if __name__ == "__main__":
    unittest.main()
