import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "nginx_doctor.py")
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import nginx_doctor  # noqa: E402


def run(*args):
    argv = [a if a.startswith("-") or os.path.isabs(a) else os.path.join(FIX, a) for a in args]
    p = subprocess.run([sys.executable, SCRIPT] + argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True)
    return p.returncode, p.stdout


def report(*args):
    code, out = run(*(list(args) + ["--json"]))
    return code, json.loads(out)


def find(res, kind):
    return [f for f in res["findings"] if f["kind"] == kind]


class ShopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code, cls.res = report("error_shop.log", "access_shop.log", "--config", "nginx_T.txt")

    def test_counts_and_exit_code(self):
        self.assertEqual(self.code, 1)
        self.assertEqual(self.res["summary"]["lines"], 153)
        self.assertEqual(self.res["access"]["requests"], 730)
        self.assertEqual(self.res["access"]["by_status"]["504"], 37)

    def test_read_timeout_is_top_and_tied_to_default_timeout(self):
        top = self.res["findings"][0]
        self.assertEqual(top["kind"], "read_timeout")
        self.assertEqual(top["count"], 37)
        self.assertEqual(top["paths"][0][0], "GET /api/reports/sales")
        self.assertIn("proxy_read_timeout is not set (default 60s)", top["why"])
        self.assertIn("ending at 60.0 s", top["why"])
        self.assertIn("location /api/reports/ { proxy_read_timeout 300s; }", top["fix"][1])
        self.assertTrue(self.res["verdict"].startswith("Backend too slow"))

    def test_refused_burst_reads_as_deploy(self):
        f = find(self.res, "refused")[0]
        self.assertEqual(f["count"], 26)
        self.assertTrue(f["pattern"].startswith("a burst of 26 in 1 minute"))
        self.assertIn("restart or deploy", f["why"])
        live = find(self.res, "no_live_upstreams")[0]
        self.assertIn("Upstream api_backend has 1 server", live["why"])

    def test_php_fpm_findings_use_fastcgi_directives(self):
        backlog = find(self.res, "socket_backlog")[0]
        self.assertEqual(backlog["upstream"], "unix:/run/php/php8.2-fpm.sock")
        self.assertIn("pm.max_children", backlog["fix"][0])
        self.assertEqual(backlog["paths"][0][0], "GET /blog/:id-slug")
        big = find(self.res, "too_big_header")[0]
        self.assertIn("fastcgi_buffer_size", big["title"])
        self.assertIn("fastcgi_buffer_size 32k", big["fix"][0])

    def test_upload_limit_suggests_size_above_largest(self):
        f = find(self.res, "body_too_large")[0]
        self.assertEqual(f["status"], "413")
        self.assertIn("8.7 MB", f["why"])
        self.assertIn("2m (/etc/nginx/nginx.conf:12)", f["why"])
        self.assertIn("client_max_body_size 14m;", f["fix"][0])

    def test_config_keepalive_not_used(self):
        f = find(self.res, "keepalive_unused")[0]
        self.assertEqual(f["severity"], "warning")
        self.assertIn("sites-enabled/toko-sinar:3", f["why"])

    def test_noise_is_info_and_499_uses_client_timeout(self):
        for kind in ("static_404", "client_closed", "tls_noise"):
            self.assertEqual(find(self.res, kind)[0]["severity"], "info", kind)
        self.assertIn("median of 30.0 s", find(self.res, "client_closed")[0]["why"])
        limit = find(self.res, "limit_req")[0]
        self.assertEqual(limit["clients"][0][0], "198.51.100.23")


class OtherLogTests(unittest.TestCase):
    def test_docker_ipv6_localhost_and_startup_dns(self):
        code, res = report("error_docker.log")
        self.assertEqual(code, 1)
        refused = find(res, "refused")[0]
        self.assertEqual(refused["upstream"], "http://[::1]:8080")
        self.assertIn("listening on IPv4 only", refused["why"])
        self.assertIn('"kasir-api:8080"', find(res, "host_not_found")[0]["why"])
        self.assertEqual(res["access"]["requests"], 18)

    def test_selinux_is_not_blamed_on_backend(self):
        code, res = report("error_selinux.log")
        self.assertEqual(res["findings"][0]["kind"], "selinux_connect")
        self.assertEqual(res["findings"][0]["fix"][0], "setsebool -P httpd_can_network_connect 1")
        self.assertEqual(find(res, "file_forbidden")[0]["status"], "403")

    def test_config_test_typo(self):
        code, res = report("nginx_test.txt")
        self.assertEqual(code, 1)
        self.assertIn('unknown directive "proxy_pas"', res["verdict"])
        self.assertIn("typo for proxy_pass", find(res, "unknown_directive")[0]["fix"][0])

    def test_quiet_log_exits_zero(self):
        code, out = run("error_quiet.log")
        self.assertEqual(code, 0)
        self.assertIn("Nothing in these logs breaks requests.", out)

    def test_access_log_alone(self):
        code, res = report("access_json.log")
        self.assertEqual(code, 1)
        self.assertEqual(res["access"]["by_status"]["502"], 12)
        self.assertTrue(res["verdict"].startswith("Only an access log was given: 12 of 200"))

    def test_gzip_and_unknown_input(self):
        tmp = tempfile.mkdtemp()
        try:
            gz = os.path.join(tmp, "error.log.1.gz")
            with open(os.path.join(FIX, "error_selinux.log"), "rb") as src, gzip.open(gz, "wb") as dst:
                shutil.copyfileobj(src, dst)
            code, res = report(gz)
            self.assertEqual(res["summary"]["lines"], 9)
        finally:
            shutil.rmtree(tmp)
        code, out = run("not_nginx.txt")
        self.assertEqual(code, 2)
        self.assertIn("Not recognised", out)
        self.assertNotIn("Traceback", out)


class UnitTests(unittest.TestCase):
    def test_path_normalisation(self):
        n = nginx_doctor.norm_path
        self.assertEqual(n("GET /api/orders/48213?x=1 HTTP/1.1"), "GET /api/orders/:id")
        self.assertEqual(n("GET /u/3f2b8c1e-9a4d-4c3e-8f21-0d9e6b7a5c44/avatar HTTP/2.0"), "GET /u/:uuid/avatar")
        self.assertEqual(n("GET /blog/12-diskon-lebaran HTTP/1.1"), "GET /blog/:id-slug")
        self.assertEqual(n("GET /reset/a8F3kQ9zLm2Xp7Rt4Vb6Nc HTTP/1.1"), "GET /reset/:token")
        self.assertEqual(n("GET /kategori/sembako HTTP/1.1"), "GET /kategori/sembako")

    def test_upstream_and_prefix(self):
        ctx = {"upstream": "fastcgi://unix:/run/php/php8.3-fpm.sock:"}
        self.assertEqual(nginx_doctor.scheme_prefix(nginx_doctor.upstream_of(ctx, "x")), "fastcgi")
        self.assertEqual(nginx_doctor.upstream_of({"upstream": "http://10.0.0.5:8080/a/b?c=1"}, "x"),
                         "http://10.0.0.5:8080")
        self.assertEqual(nginx_doctor.num("0.004, 0.120 : 1.000"), 1.124)
        self.assertIsNone(nginx_doctor.num("-"))


if __name__ == "__main__":
    unittest.main()
