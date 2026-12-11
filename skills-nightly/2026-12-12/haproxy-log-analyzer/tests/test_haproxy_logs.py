import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "haproxy_logs.py")
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import haproxy_logs  # noqa: E402


def run(*args):
    argv = [os.path.join(FIX, a) if os.path.exists(os.path.join(FIX, a)) else a for a in args]
    p = subprocess.run([sys.executable, SCRIPT] + argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True)
    return p.returncode, p.stdout, p.stderr


def report(*args):
    code, out, err = run(*(list(args) + ["--json"]))
    return code, json.loads(out)


def find(res, code, backend=None):
    return [f for f in res["findings"] if f["code"] == code and (backend is None or f["backend"] == backend)]


class ShopIncident(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code, cls.res = report("haproxy.log.gz", "haproxy.cfg", "show_stat.csv")

    def test_reads_gzip_log_config_and_stats(self):
        self.assertEqual(self.code, 1)
        types = [f["type"] for f in self.res["files"]]
        self.assertEqual(types, ["log", "haproxy.cfg", "show stat"])
        self.assertEqual(self.res["requests"], 1838)
        self.assertEqual(self.res["5xx"], 154)

    def test_slow_export_is_the_main_504_cause(self):
        f = self.res["findings"][0]
        self.assertEqual(f["code"], "server_timeout")
        self.assertEqual((f["backend"], f["server"], f["count"]), ("be_api", "api2", 58))
        self.assertTrue(any("timeout server is 30.0 s" in e for e in f["evidence"]))
        self.assertTrue(any("GET /api/laporan/export (58)" in e for e in f["evidence"]))
        self.assertIn("504", self.res["verdict"])

    def test_all_servers_down_and_queue_timeouts(self):
        nos = find(self.res, "no_server", "be_web")[0]
        self.assertEqual(nos["count"], 41)
        self.assertTrue(any("has no server available" in e for e in nos["evidence"]))
        down = find(self.res, "server_down", "be_web")[0]
        self.assertEqual(down["severity"], "error")
        self.assertIn("web1, web2", down["title"])
        self.assertTrue(any("Layer7 wrong status" in h for h in down["fix"]))
        q = find(self.res, "queue_timeout", "be_api")[0]
        self.assertEqual(q["count"], 17)
        self.assertTrue(any("timeout queue is 10.0 s" in e for e in q["evidence"]))
        self.assertEqual(find(self.res, "queueing", "be_api")[0]["severity"], "warning")

    def test_refused_connections_before_the_check_and_missing_redispatch(self):
        f = find(self.res, "connect_refused", "be_api")[0]
        self.assertEqual((f["server"], f["count"]), ("api3", 12))
        self.assertTrue(any("14 s before the health check marked api3 DOWN" in e for e in f["evidence"]))
        self.assertTrue(any("no `option redispatch`" in x for x in f["fix"]))
        nocheck = find(self.res, "no_health_check", "be_static")[0]
        self.assertEqual(nocheck["severity"], "error")
        self.assertTrue(any("7 requests" in e for e in nocheck["evidence"]))

    def test_keepalive_race_scanner_and_other_signals(self):
        sh = find(self.res, "server_closed_headers", "be_web")[0]
        self.assertEqual(sh["count"], 9)
        self.assertIn("keep-alive race", sh["fix"][0])
        self.assertEqual(len(sh["fix"]), 1)
        denied = find(self.res, "proxy_denied")[0]
        self.assertTrue(any("198.51.100.77 (31)" in e for e in denied["evidence"]))
        self.assertEqual(find(self.res, "client_timeout_request")[0]["severity"], "info")
        self.assertEqual(find(self.res, "syn_retransmit")[0]["count"], 6)
        self.assertEqual(find(self.res, "app_5xx", "be_api")[0]["count"], 10)
        self.assertEqual(find(self.res, "tls_handshake")[0]["count"], 11)
        self.assertEqual(len(find(self.res, "reload")), 1)
        stats = find(self.res, "stats")[0]
        self.assertTrue(any(line.startswith("be_api/api3: status DOWN") for line in stats["evidence"]))

    def test_without_config_no_config_advice(self):
        code, res = report("haproxy.log.gz")
        self.assertFalse(find(res, "no_health_check"))
        f = find(res, "connect_refused", "be_api")[0]
        self.assertFalse(any("haproxy.cfg" in x for x in f["fix"]))


class OtherInputs(unittest.TestCase):
    def test_tcp_mode_from_kubectl_logs(self):
        code, res = report("kubectl_tcp.log")
        self.assertEqual(code, 1)
        f = res["findings"][0]
        self.assertEqual((f["code"], f["server"], f["count"]), ("connect_timeout", "db2", 9))
        self.assertFalse(f["title"].startswith("503"))
        self.assertTrue(find(res, "server_down", "be_mysql"))
        self.assertFalse(find(res, "queueing"))
        self.assertEqual(find(res, "retries")[0]["count"], 9)

    def test_quiet_log_exits_zero(self):
        code, out, err = run("quiet.log")
        self.assertEqual(code, 0)
        self.assertIn("No HAProxy-side problems", out)
        self.assertIn("## Termination states", out)

    def test_unrecognised_or_missing_input_exits_2(self):
        for f in ("not_haproxy.txt", "missing.log"):
            code, out, err = run(f)
            self.assertEqual(code, 2)
            self.assertEqual(out, "")
            self.assertTrue(err.strip())

    def test_default_log_format_asks_for_httplog(self):
        code, out, err = run("default_format.log")
        self.assertEqual(code, 2)
        self.assertIn("Found 3 HAProxy lines in the default format", err)
        self.assertIn("option httplog", err)

    def test_termination_state_decoding(self):
        c = haproxy_logs.code_cause
        self.assertEqual(c("sH--", 504, "api2"), "server_timeout")
        self.assertEqual(c("SC--", 503, "<NOSRV>"), "no_server")
        self.assertEqual(c("sQ--", 503, "<NOSRV>"), "queue_timeout")
        self.assertEqual(c("SC--", 503, "api3"), "connect_refused")
        self.assertEqual(c("PH--", 502, "web1"), "proxy_bad_response")
        self.assertEqual(c("cR--", 408, "<NOSRV>"), "client_timeout_request")
        self.assertEqual(c("----", 500, "api1"), "app_5xx")
        self.assertIsNone(c("----", 200, "api1"))
        self.assertEqual(haproxy_logs.explain_ts("sH--"), "server timeout while waiting for the response headers")


if __name__ == "__main__":
    unittest.main()
