import gzip
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import certbot_doctor  # noqa: E402


def fx(*names):
    return [os.path.join(FIX, n) for n in names]


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = certbot_doctor.main(args)
    return code, out.getvalue(), err.getvalue()


def run_json(args):
    code, out, err = run(args + ["--json"])
    return code, json.loads(out) if out.strip() else None, err


FULL = ["renew_output.txt", "certificates.txt", "renewal/tokosinar.example.com.conf",
        "renewal/api.tokosinar.example.com.conf", "renewal/uji-coba.tokosinar.example.com.conf", "nginx_T.txt"]


class FullServerTest(unittest.TestCase):
    def setUp(self):
        self.code, self.res, _ = run_json(fx(*FULL))
        self.by_cause = {}
        for f in self.res["findings"]:
            self.by_cause.setdefault(f["cause"], []).append(f)

    def test_statuses(self):
        rows = {r["name"]: r for r in self.res["certificates"]}
        self.assertEqual(self.code, 1)
        self.assertEqual(sorted(self.res["failed"]), ["api.tokosinar.example.com", "tokosinar.example.com"])
        self.assertEqual(rows["gudang.tokosinar.example.com"]["status"], "not_due")
        self.assertEqual(rows["kasir.tokosinar.example.com"]["status"], "renewed")
        self.assertEqual(rows["api.tokosinar.example.com"]["days_left"], 4)
        self.assertTrue(rows["uji-coba.tokosinar.example.com"]["test_cert"])

    def test_404_traced_to_webroot_mismatch(self):
        f = self.by_cause["http_404"][0]
        self.assertEqual(f["certificate"], "tokosinar.example.com")
        ev = " ".join(f["evidence"])
        self.assertIn("return 301", ev)
        self.assertIn("/index.php", ev)
        self.assertIn("certbot writes the challenge files under `/var/www/html`", ev)
        self.assertIn("/var/www/tokosinar/public", ev)
        self.assertIn("-w /var/www/tokosinar/public", f["fixes"][0])
        self.assertIn("expires in 8 days", f["title"])

    def test_most_urgent_failure_first(self):
        first = self.res["findings"][0]
        self.assertEqual(first["cause"], "conn_timeout")
        self.assertIn("expires in 4 days", first["title"])
        self.assertIn("ufw allow 80/tcp", first["fixes"][0])
        self.assertTrue(self.res["verdict"].startswith("Let's Encrypt could not connect to port 80"))

    def test_config_warnings(self):
        self.assertIn("promo.tokosinar.example.com", self.by_cause["expired"][0]["title"])
        self.assertIn("acme-staging", " ".join(self.by_cause["test_cert"][0]["evidence"]))
        self.assertIn("nginx listens on port 80", " ".join(self.by_cause["standalone_risk"][0]["evidence"]))
        reload = self.by_cause["no_reload"][0]
        self.assertEqual(reload["severity"], "info")
        self.assertIn("tokosinar.example.com", reload["title"])

    def test_markdown(self):
        code, md, _ = run(fx(*FULL))
        self.assertEqual(code, 1)
        self.assertIn("# Certbot failure report", md)
        self.assertIn("| api.tokosinar.example.com | api.tokosinar.example.com | standalone | failed |", md)
        self.assertIn("**Verdict:**", md)


class CauseTest(unittest.TestCase):
    def test_403_dotfile_ipv6_and_cloudflare(self):
        code, res, _ = run_json(fx("certonly_403.txt", "nginx_T.txt"))
        causes = {f["cause"]: f for f in res["findings"]}
        self.assertEqual(code, 1)
        f403 = causes["http_403"]
        ev = " ".join(f403["evidence"])
        self.assertIn("IPv6", ev)
        self.assertIn("deny all", ev)
        self.assertIn("root /var/www/klinikmedika", f403["fixes"][0])
        cdn = causes["cdn_proxy"]
        self.assertEqual(cdn["domains"], ["booking.klinikmedika.example.org"])
        self.assertIn("--dns-cloudflare", cdn["fixes"][0])
        self.assertIn("proxy_pass http://127.0.0.1:3000", " ".join(cdn["fixes"]))

    def test_expect_ip(self):
        _, res, _ = run_json(fx("certonly_403.txt") + ["--expect-ip", "2001:db8:5::99"])
        ev = " ".join(f["evidence"][i] for f in res["findings"] for i in range(len(f["evidence"])))
        self.assertIn("connected to 2001:db8:5::12, not to this server", ev)
        # a Cloudflare address is never reported as a wrong DNS record
        _, res, _ = run_json(fx("certonly_403.txt") + ["--expect-ip", "203.0.113.50"])
        cdn = [f for f in res["findings"] if f["cause"] == "cdn_proxy"][0]
        self.assertNotIn("not to this server", " ".join(cdn["evidence"]))
        code, _, err = run(fx("certonly_403.txt") + ["--expect-ip", "not-an-ip"])
        self.assertEqual(code, 2)

    def test_rate_limit(self):
        code, res, _ = run_json(fx("rate_limit.txt"))
        f = res["findings"][0]
        self.assertEqual(code, 1)
        self.assertEqual(f["cause"], "rate_limit")
        self.assertIn("2026-12-14 08:41:09 UTC", " ".join(f["evidence"]))
        self.assertIn("exactly the same names", f["fixes"][0])
        self.assertEqual(res["failed"], ["promo.tokosinar.example.com"])

    def test_standalone_port_80(self):
        code, res, _ = run_json(fx("standalone_port80.txt"))
        f = res["findings"][0]
        self.assertEqual(f["cause"], "port80_in_use")
        self.assertEqual(f["certificate"], "warungmakmur.example.net")
        self.assertIn("--nginx --cert-name warungmakmur.example.net", f["fixes"][0])
        self.assertIn("pre_hook", f["fixes"][1])

    def test_nginx_plugin_broken(self):
        code, res, _ = run_json(fx("nginx_plugin_broken.txt"))
        f = res["findings"][0]
        self.assertEqual(f["cause"], "nginx_test_failed")
        emerg = [e for e in f["evidence"] if e.startswith("nginx: [emerg]")]
        self.assertEqual(len(emerg), 1)
        self.assertIn("promo.tokosinar.example.com", " ".join(f["evidence"]))
        # with the certificate list it can say the certificate is gone
        _, res, _ = run_json(fx("nginx_plugin_broken.txt", "certificates.txt"))
        f = [x for x in res["findings"] if x["cause"] == "nginx_test_failed"][0]
        self.assertIn("is expired", " ".join(f["evidence"]))

    def test_dns01_from_debug_log(self):
        code, res, _ = run_json(fx("letsencrypt.log"))
        f = res["findings"][0]
        self.assertEqual(code, 1)
        self.assertEqual(f["cause"], "dns01_txt")
        self.assertEqual(res["certbot_version"], "3.0.1")
        self.assertEqual(res["install"], "snap")
        ev = " ".join(f["evidence"])
        self.assertIn("only 10 seconds", ev)
        self.assertIn("wildcard", ev)
        self.assertIn("--dns-cloudflare-propagation-seconds", f["fixes"][0])
        self.assertEqual(len(res["findings"]), 1)

    def test_classify(self):
        c = certbot_doctor.classify
        self.assertEqual(c("urn:ietf:params:acme:error:dns", "DNS problem: NXDOMAIN looking up A for x.example.com")[0],
                         "dns_missing")
        self.assertEqual(c("dns", "DNS problem: SERVFAIL looking up CAA for example.com - the domain's nameservers "
                                  "may be malfunctioning")[0], "dns_broken")
        self.assertEqual(c("caa", "CAA record for example.com prevents issuance")[0], "caa")
        self.assertEqual(c("connection", "192.0.2.1: Fetching http://example.com/.well-known/acme-challenge/x: "
                                         "Connection refused")[0], "conn_refused")
        self.assertEqual(c("unauthorized", "192.0.2.1: The key authorization file from the server did not match "
                                           "this challenge")[0], "wrong_content")
        self.assertEqual(c("rejectedIdentifier", "Cannot issue for \"shop.local\": Domain name does not end with a "
                                                 "valid public suffix (TLD)")[0], "rejected_identifier")
        self.assertEqual(c("unauthorized", "172.67.10.4: Invalid response from http://a.example.com/x: 521")[0],
                         "cdn_proxy")


class InputTest(unittest.TestCase):
    def test_all_good_exits_zero(self):
        code, md, _ = run(fx("all_good.txt"))
        self.assertEqual(code, 0)
        self.assertIn("No problems found in 2 certificates", md)
        self.assertIn("dry run", md)

    def test_not_certbot_exits_two(self):
        code, out, err = run(fx("not_certbot.txt"))
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("No certbot output recognised", err)
        code, _, err = run([os.path.join(FIX, "missing.txt")])
        self.assertEqual(code, 2)
        self.assertIn("Cannot read", err)

    def test_gzip_and_stdin(self):
        tmp = tempfile.mkdtemp()
        try:
            gz = os.path.join(tmp, "letsencrypt.log.1.gz")
            with open(os.path.join(FIX, "letsencrypt.log"), "rb") as src, gzip.open(gz, "wb") as dst:
                shutil.copyfileobj(src, dst)
            code, res, _ = run_json([gz])
            self.assertEqual(res["findings"][0]["cause"], "dns01_txt")
        finally:
            shutil.rmtree(tmp)
        with open(os.path.join(FIX, "rate_limit.txt"), "rb") as fh:
            data = fh.read()

        class FakeStdin(object):
            buffer = io.BytesIO(data)
        old = sys.stdin
        sys.stdin = FakeStdin()
        try:
            code, res, _ = run_json(["-"])
        finally:
            sys.stdin = old
        self.assertEqual(res["findings"][0]["cause"], "rate_limit")
        self.assertEqual(res["files"][0]["file"], "-")


if __name__ == "__main__":
    unittest.main()
